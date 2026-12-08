# docAI — quotation extraction service for AppNote

A small, separately hosted service that reads a vendor quotation (searchable PDF text first,
OCR for scans and photos), asks a **local Ollama model** to copy the printed values into a fixed
schema, then checks every value against the document text before returning it.

AppNote never loads or runs a model. It calls this service over HTTP with a URL and an API key.
The service, Ollama and AppNote are installed, started, stopped and updated independently.

``` flowcart
AppNote  --HTTPS/HTTP + API key-->  quotation_service (this repo)  --localhost-->  Ollama  (CPU)
                                       |  PDF text -> OCR (Tesseract) -> model -> verify -> JSON
```

What it guarantees, and what it does not:

- Values are copied from the document, never invented. A value the model returns that is not found
  in the document text is discarded, and a warning says so.
- The service never changes a printed figure or fills in a missing one. It checks
  quantity × rate and, where no separate adjustments are listed, compares the line
  sum with the printed basic total; inconsistencies produce warnings only.
- Every value is **unverified**. A person reviews and confirms each quotation in AppNote.
- **No accuracy claim is made.** Accuracy depends on your model and your quotations; measure it
  (see "Evaluating before you rely on it").
- Each response includes the model and prompt revision. AppNote stores this provenance with its
  correction examples so recurring issues can be tied to the version that produced the reading.

API contract: [docs/API.md](docs/API.md). Wiring into AppNote: [appnote-integration/APPLY.md](appnote-integration/APPLY.md).

## Requirements

- Linux (Ubuntu 22.04/24.04 tested here for the Python side) or Windows. CPU only; no GPU assumed.
- Python 3.10+
- [Ollama](https://ollama.com) on the same machine
- Tesseract OCR (for scans and photos; not needed for PDFs that already contain text)
- RAM: see "Sizing". As a starting point, 8 GB free for a ~3B model, 16 GB for ~7B.

For a scanned PDF or image, DocAI runs Tesseract to read the page into text, then
sends that text to the configured Ollama model to extract and structure the
quotation fields. Searchable PDFs use their existing text layer and go straight
to the same model. DocAI auto-detects the standard Windows Tesseract install
path even when it is missing from `PATH`; set `QUOTATION_SERVICE_TESSERACT_CMD`
in `.env` only for a nonstandard install.

## Install (Linux)

```bash
# 1. System packages
sudo apt update && sudo apt install -y python3-venv tesseract-ocr
#    Hindi scans too:  sudo apt install -y tesseract-ocr-hin

# 2. Ollama (official installer; sets up an "ollama" systemd service)
curl -fsSL https://ollama.com/install.sh | sh

# 3. Lock Ollama to this machine and one-at-a-time use (see deploy/ollama-override.conf)
sudo systemctl edit ollama      # paste the [Service] block from deploy/ollama-override.conf
sudo systemctl restart ollama

# 4. Pull a model (see "Choosing a model"). If the tag is not found, run `ollama list` / browse
#    the Ollama library for a current small instruct model and set QUOTATION_SERVICE_MODEL.
ollama pull qwen2.5:3b-instruct

# 5. The service
sudo useradd --system --home /opt/docai --shell /usr/sbin/nologin docai
sudo mkdir -p /opt/docai /etc/docai
sudo cp -r quotation_service requirements.txt /opt/docai/
sudo python3 -m venv /opt/docai/.venv
sudo /opt/docai/.venv/bin/pip install -r /opt/docai/requirements.txt
sudo chown -R docai:docai /opt/docai

# 6. Configuration and API key
sudo cp .env.example /etc/docai/quotation-service.env
sudo python3 -c "import secrets; print(secrets.token_urlsafe(32))"     # use as an API key
sudoedit /etc/docai/quotation-service.env                                # set QUOTATION_SERVICE_API_KEYS
sudo chown root:docai /etc/docai/quotation-service.env && sudo chmod 640 /etc/docai/quotation-service.env

# 7. Run it as a service
sudo cp deploy/quotation-service.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now quotation-service
curl http://127.0.0.1:8700/v1/health
```

### Windows

Install Python, [Ollama for Windows](https://ollama.com/download) and Tesseract (for example the
UB Mannheim build; make sure `tesseract.exe` is on `PATH`). Then, in this folder:

```powershell
py -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
Copy-Item .env.example .env          # edit it: set QUOTATION_SERVICE_API_KEYS
ollama pull qwen2.5:3b-instruct
.\.venv\Scripts\python -m quotation_service
```

To run it in the background, use a service wrapper (NSSM, or Task Scheduler "at startup") that runs
`.\.venv\Scripts\python -m quotation_service` with this folder as the working directory.
The service reads `.env` in its working directory (or the file named by `QUOTATION_SERVICE_ENV_FILE`).
Windows is supported by the code but the systemd steps above are the ones documented in detail.

## Start, stop, update

| Task | Command |
| --- | --- |
| Start / stop / restart the service | `sudo systemctl start\|stop\|restart quotation-service` |
| Status and logs | `systemctl status quotation-service` · `journalctl -u quotation-service -f` |
| Start / stop / restart Ollama | `sudo systemctl start\|stop\|restart ollama` |
| Health | `curl http://127.0.0.1:8700/v1/health` |
| Update the service | copy the new `quotation_service/`, `pip install -r requirements.txt`, `systemctl restart quotation-service` |
| Update Ollama | re-run the installer (`curl -fsSL https://ollama.com/install.sh \| sh`), then `systemctl restart ollama` |
| Change or update the model | `ollama pull <tag>`; set `QUOTATION_SERVICE_MODEL`; `systemctl restart quotation-service` |
| Rotate an API key | add the new key beside the old in `QUOTATION_SERVICE_API_KEYS`, restart, switch AppNote, then remove the old |

None of these touch AppNote. Stopping the service makes AppNote fall back to its built-in reader or manual entry.

## Network exposure — read this

- **Ollama has no authentication.** Keep `OLLAMA_HOST=127.0.0.1:11434`. Never port-forward it, never
  bind it to a public address, never put it behind the same public reverse proxy as the service.
- The service listens on `127.0.0.1` by default. If AppNote is on another machine, bind a **private**
  address (`QUOTATION_SERVICE_HOST`), allow only AppNote's host in the firewall, and put TLS in front
  (a reverse proxy such as nginx or Caddy with an internal certificate) so the API key and documents
  are not sent in clear text across the network. A VPN or private subnet is equally good.
- The API key protects the service; it does not replace the network rules above.
- The service logs request ids, status codes, sizes and timings only. It never logs document text,
  extracted values, filenames, prompts or keys.
- Invoice/quotation text is untrusted input. The prompt tells the model to ignore instructions inside
  it, output is forced into a schema, and every value is checked against the text, but treat the output
  as data to review, never as instructions.

## Choosing a model

The default `qwen2.5:3b-instruct` is a **starting point**, chosen because it is small enough for CPU
and follows instructions and JSON schemas reasonably. It has not been evaluated on your quotations here.
Options, from fastest to most capable: a ~1.5B model (fast, weaker), the ~3B default, a ~7B model
(noticeably slower on CPU, usually better on messy tables). Use an instruct-tuned, 4-bit (`q4_K_M`)
quantization, and avoid "thinking" models. Change it with `QUOTATION_SERVICE_MODEL`; no code changes needed.

## Sizing (what to decide, what to measure)

Unknown and needed from you before sizing properly: the host's **RAM and CPU core count**, the
**number of quotations per day / per hour at peak**, typical **pages per quotation**, and the share of
**scans vs PDFs with text** (scans cost OCR time on top).

Rules of thumb (estimates — measure on the real machine):

- A 4-bit ~3B model needs roughly 2–3 GB for its weights plus working memory that grows with
  `QUOTATION_SERVICE_NUM_CTX`; ~7B needs roughly 5–6 GB plus the same. Leave headroom for the OS,
  OCR and AppNote if it shares the machine.
- Time per document is dominated by the model and grows with text length and the number of line items.
  On CPU expect tens of seconds to a few minutes. Every response reports `timing_ms`; use it.
- Concurrency of 1 is deliberate. Two simultaneous CPU generations are each roughly half as fast and
  need twice the memory. If queueing becomes the problem, add a second host rather than raising concurrency.
- Knobs, in order of effect: smaller model; lower `NUM_CTX` / `MAX_TEXT_CHARS`; lower `NUM_PREDICT`;
  `NUM_THREAD` set to physical cores; keep the model warm (`KEEP_ALIVE`).

## Evaluating before you rely on it

Take 20–30 real quotations (including awkward ones: scans, multi-page, two GST styles), run them
through, and compare each field with the original by eye. Track, per field, how often it is right,
missing, or wrong. Only then decide whether the model is good enough, and which fields still need
close review. Until you have done this, treat extraction as a convenience that saves typing, not as
evidence of correctness.

## Tests

```bash
pip install flask requests pdfplumber pypdfium2 pytesseract pillow reportlab
python -m unittest discover -s tests          # run from this folder; needs Tesseract for the OCR tests
```

The suite covers the API contract, authentication, limits, parsing and grounding, model/OCR failure
handling, concurrency and logging. It uses a fake model and a local stand-in for Ollama; it does
**not** run a real model, so it says nothing about extraction accuracy.

## Known limitations

- One document per request; AppNote sends the first PDF (or image) of a quotation.
- Only the first `MAX_PAGES` pages and `MAX_TEXT_CHARS` characters are read; truncation is reported.
- Rate cells such as "Not quoted" or optional/alternate lines are not recognized as such.
- Line items are matched to figures by proximity in the text; heavily scrambled scans can mislead it.
  Small numbers (e.g. a quantity of 1) are weak evidence even when found on the right row.
- Handwriting and photos at an angle read poorly with OCR.
