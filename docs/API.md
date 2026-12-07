# Quotation extraction API — v1

Base URL: wherever the service listens, for example `http://127.0.0.1:8700`.
All paths are prefixed `/v1`. The response `schema_version` is `quotation-extraction.v1`.

**Everything returned is unverified.** The service copies text from the document, checks
that each value really appears in the document, and parses it. It never calculates
quoted figures and never fills in a missing one. A person reviews every value.

## Authentication

`POST` endpoints need `Authorization: Bearer <api key>`. Keys are set with
`QUOTATION_SERVICE_API_KEYS`. A missing or wrong key gives `401 unauthorized` before any
work is done. `GET /v1/health` needs no key.

## `GET /v1/health`

Liveness and readiness in one call. No secrets are returned.

```json
{
  "status": "ok",
  "api_version": "v1",
  "service_version": "1.0.0",
  "ollama": { "reachable": true, "model": "qwen2.5:3b-instruct", "model_available": true,
               "prompt_version": "quotation-copy-2026-12-07.2" },
  "ocr": { "enabled": true, "available": true },
  "vision_fallback": false
}
```

| HTTP | `status` | Meaning |
| --- | --- | --- |
| 200 | `ok` | Model server reachable, model installed, OCR available (or disabled). |
| 200 | `degraded` | Text extraction works, but OCR is enabled and not installed: scans will fail. |
| 503 | `unavailable` | Ollama is unreachable or the configured model is not installed. |

The result is cached for 5 seconds.

## `POST /v1/quotations/extract`

`multipart/form-data`:

| Field | Required | Notes |
| --- | --- | --- |
| `file` | yes | One PDF or image (PNG, JPEG, TIFF, BMP, WebP). Identified by content, not by name or declared type. Default limit 15 MB. |
| `mode` | no | `auto` (default): PDF text, then OCR. `text`: PDF text layer only. `ocr`: force OCR. |
| `buyer_hint` | no | The buyer's name (≤ 200 chars), so the buyer is not mistaken for the vendor. |

### Response `200`

Every extracted value is an object `{ "value", "printed", "evidence" }`:

- `printed` — the text copied from the document, exactly as the model returned it (`null` if absent).
- `value` — that text parsed into a typed value (number, ISO date, normalized GSTIN, …) or `null`.
- `evidence` — `{ "page": 1, "snippet": "the line it was found on" }`, or `null`. `snippet` can be `null`
  when a value wraps across lines. Values that cannot be found in the document are discarded, so a
  non-null `value` always has evidence unless `document.text_source` is `"vision"`.

Absent values are `null`. **Nothing is calculated**: a total that is not printed stays `null`.
The one conversion done is reading a printed duration into whole days (`"2-3 weeks"` → `21`, the
upper bound; weeks = 7 days, months = 30 days; `"ready stock"` → `0`); `printed` always shows the source text.

```json
{
  "request_id": "6c1f…",
  "api_version": "v1",
  "schema_version": "quotation-extraction.v1",
  "verification": "unverified",
  "notice": "Every value is machine-extracted and unverified. …",
  "document": {
    "page_count": 2, "pages_processed": 2,
    "text_source": "pdf_text",
    "ocr_confidence": null,
    "text_truncated": false
  },
  "model": { "provider": "ollama", "name": "qwen2.5:3b-instruct", "vision": false,
              "prompt_version": "quotation-copy-2026-12-07.2" },
  "quotation": {
    "vendor":   { "name": F, "city": F, "gstin": F, "pan": F },
    "buyer":    { "name": F },
    "reference": F,
    "date": F,                       // value: "2026-07-30"
    "validity_days": F,              // value: 30,   printed: "30 days from the date of quotation"
    "delivery": { "days": F, "text": F, "basis": F },
    "payment":  { "advance_percent": F, "credit_days": F, "retention_percent": F,
                  "retention_release_days": F, "terms_text": F },
    "tax":      { "gst_rate": F, "cgst_rate": F, "sgst_rate": F, "igst_rate": F, "gst_amount": F,
                  "gst_treatment": F },
    "commercials": { "currency": F, "discount_amount": F, "freight_amount": F,
                     "other_charges": F, "quoted_basic": F, "quoted_total": F },
    "warranty_text": F,
    "line_items": [
      { "line_no": 1, "description": F, "specification": F, "part_no": F, "hsn_sac": F,
        "quantity": F, "unit": F, "rate": F, "amount": F, "gst_rate": F }
    ]
  },
  "warnings": [
    { "code": "ungrounded_value", "path": "quotation.reference", "message": "…" }
  ],
  "timing_ms": { "text": 120, "model": 41800, "total": 41950 }
}
```

`F` is the `{ value, printed, evidence }` object above. `line_no` is the position in the
extracted list, not necessarily a printed serial number. Discounts are returned as positive
magnitudes. Dates are read day-first (Indian convention); month-first is used only where
day-first is impossible. A combined GST rate is **not** computed from CGST and SGST: both
halves are returned and the caller combines them.

`vendor.city` is read only from the supplier address. `tax.gst_treatment.value` is `included`,
`exclusive`, or `unknown`. It uses explicit tax wording where present and otherwise may infer
from reconciled printed basic, GST and total figures; inferred classifications have evidence but
no `printed` text and produce a `gst_treatment_inferred` warning. AppNote treats an unknown
printed total as inclusive until a reviewer marks it exclusive, preventing GST from being added twice.

`document.text_source` is `pdf_text`, `ocr` or `vision` (the optional image-reading fallback;
values then carry no evidence and a warning says so).

### Warning codes

`ungrounded_value`, `invalid_format`, `negative_amount`, `value_too_long`, `unparsed_period`,
`gstin_checksum_failed`, `vendor_is_buyer`, `line_dropped`, `duplicate_line_dropped`,
`too_many_lines`, `text_truncated`, `pages_skipped`, `image_reading_unverified`,
`line_arithmetic_mismatch`, `line_total_mismatch`.
New codes may be added within v1; clients must ignore codes they do not know.

## Errors

Every failure is JSON: `{ "error": { "code", "message", "request_id" } }`, with the
`X-Request-ID` header repeating the id. Messages never contain document text.

| HTTP | `code` | Meaning | Retry? |
| --- | --- | --- | --- |
| 400 | `invalid_request` | No `file`, empty file, bad `mode`, `buyer_hint` too long, or `mode=text` for an image. | No |
| 401 | `unauthorized` | Missing or wrong API key. | No |
| 404 / 405 | `not_found` / `method_not_allowed` | Unknown path or method. | No |
| 413 | `file_too_large` | Over `QUOTATION_SERVICE_MAX_UPLOAD_MB`. | No |
| 415 | `unsupported_media_type` | Not a PDF or supported image. | No |
| 422 | `invalid_document` | Corrupt, encrypted or undecodable file. | No |
| 422 | `no_readable_text` | No usable text, even after OCR (or `mode=text` on a scan). | No |
| 429 | `busy` | All processing slots are in use (`Retry-After: 15`). | Yes, later |
| 500 | `internal_error` | Unexpected failure; details are not exposed. | Maybe |
| 502 | `model_invalid_output` | The model returned invalid or cut-off JSON. | Maybe |
| 503 | `model_unavailable` | Ollama is down or the model is not installed. | Yes, later |
| 503 | `ocr_unavailable` | OCR is needed but disabled or not installed. | After fixing |
| 504 | `model_timeout` | The model did not finish within its limit. | Maybe |
| 504 | `ocr_timeout` | OCR of a page took too long. | Maybe |
| 504 | `request_timeout` | The whole request ran past `QUOTATION_SERVICE_REQUEST_TIMEOUT_S`. | Maybe |

## Timeouts and concurrency

- Model time per document: `QUOTATION_SERVICE_OLLAMA_TIMEOUT_S` (default 240 s), capped by the
  whole-request limit `QUOTATION_SERVICE_REQUEST_TIMEOUT_S` (default 300 s). On timeout the
  connection to Ollama is closed, so the generation is abandoned rather than finished for nobody.
- When a user explicitly asks AppNote to read again with AI, AppNote retries `429 busy` using
  `Retry-After`; its default total wait budget is 660 s, enough for one maximum-length queued job
  followed by this request. Automatic escalation keeps a shorter single attempt and may fall back.
- docAI's FIFO queue waits up to `QUOTATION_SERVICE_QUEUE_WAIT_S` (default 300 s) for a free slot.
  The service worker timeout includes both the queue wait and extraction time. Clients must expect
  CPU extraction to take tens of seconds to minutes.
- `QUOTATION_SERVICE_MAX_CONCURRENCY` (default 1) documents are processed at once. Requests beyond
  the configured queue wait receive `429 busy` and a `Retry-After` header.

## Versioning

`/v1` and `schema_version: quotation-extraction.v1` are stable: fields are not removed or
retyped. Additions (new fields, new warning codes) can appear within v1. Breaking changes will be
published under `/v2`, served alongside `/v1` during a transition.
