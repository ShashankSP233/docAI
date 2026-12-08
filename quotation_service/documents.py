"""Getting text out of an uploaded document.

Order of preference:
  1. the PDF's own text layer (exact, fast);
  2. OCR (Tesseract) for scans and images.
Image-based model reading is a separate, optional fallback handled by the pipeline.
"""

from __future__ import annotations

import base64
import io
import os
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from statistics import median

from .config import Settings
from .errors import (
    InvalidDocument, InvalidRequest, NoReadableText, OcrTimeout, OcrUnavailable,
    RequestTimeout,
)

_IMAGE_SIGNATURES = (
    b"\x89PNG\r\n\x1a\n",
    b"\xff\xd8\xff",
    b"II*\x00",
    b"MM\x00*",
    b"BM",
)


def sniff_kind(data: bytes) -> str | None:
    """Identifies the file by its content, never by its name or declared type."""
    if b"%PDF-" in data[:1024]:
        return "pdf"
    if any(data.startswith(sig) for sig in _IMAGE_SIGNATURES):
        return "image"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image"
    return None


@dataclass
class Acquired:
    pages: list[str]
    source: str                 # "pdf_text" | "ocr"
    page_count: int             # pages in the document
    pages_processed: int
    ocr_confidence: int | None


def check_deadline(deadline: float) -> None:
    if time.monotonic() > deadline:
        raise RequestTimeout("The request ran past its time limit.")


# ---------------------------------------------------------------------------
# PDF text layer
# ---------------------------------------------------------------------------

def _table_columns(rows: list[list[dict]]) -> dict[str, float] | None:
    """Find the x positions of common quotation table headings."""
    for row in rows:
        found = {}
        for word in row:
            token = re.sub(r"[^a-z]", "", word["text"].lower())
            if token in {"hsn", "hsnsac", "sac", "hsncode", "saccode"}:
                found.setdefault("hsn", word["x0"])
            elif token in {"make", "qty", "rate", "value", "total"}:
                found.setdefault(token, word["x0"])
        if all(key in found for key in ("hsn", "make", "qty", "rate", "value", "total")):
            return {"kind": "standard", "hsn": found["hsn"], "make": found["make"], "qty": found["qty"],
                    "rate": found["rate"], "value": found["value"], "total": found["total"]}
    return None


def _numbered_table_columns(rows: list[list[dict]]) -> dict[str, float] | None:
    """Find SN/Sl tables, including split headers and rows without a unit column."""
    aliases = {
        "sn": {"sn", "sno", "srno", "serial", "serialno"},
        "description": {"description", "descriptionofgoods", "productdescription", "particulars"},
        "hsn": {"hsn", "hsnsac", "sac", "hsncode", "saccode"},
        "qty": {"qty", "quantity"},
        "uom": {"uom", "unit"},
        "rate": {"rate", "unitprice", "price"},
        "amount": {"amount", "amt", "value"},
    }
    for start in range(len(rows)):
        header_words = [word for row in rows[start:start + 3] for word in row]
        tokens = [(re.sub(r"[^a-z]", "", word["text"].lower()), word["x0"]) for word in header_words]
        found = {}
        for index, (token, x) in enumerate(tokens):
            for key, values in aliases.items():
                if token in values:
                    found.setdefault(key, x)
            if token in {"sl", "sr"} and any(next_token == "no" for next_token, _ in tokens[index + 1:index + 3]):
                found.setdefault("sn", x)
        if all(key in found for key in ("sn", "description", "qty", "rate", "amount")):
            return {
                "kind": "numbered", "sn": found["sn"],
                # Some vendors center the heading far to the right of the first
                # description word; the data column begins just after SN.
                "description": found["sn"] + 15,
                "hsn": found.get("hsn"), "qty": found["qty"], "uom": found.get("uom"),
                "rate": found["rate"], "amount": found["amount"],
            }
    return None


def _annotated_numbered_rows(rows: list[list[dict]], columns: dict[str, float]) -> tuple[dict[int, str], set[int]]:
    """Groups wrapped numbered item descriptions and labels their printed quantity/rate cells."""
    starts = []
    for index, row in enumerate(rows):
        serial = next((w for w in row if columns["sn"] - 10 <= w["x0"] <= columns["sn"] + 35
                       and re.fullmatch(r"\d{1,2}[.)]?", w["text"])), None)
        if serial is None:
            continue
        qty_end = (columns["uom"] - 8) if columns.get("uom") is not None else (columns["rate"] - 10)
        qty = next((w for w in row if columns["qty"] - 18 <= w["x0"] < qty_end
                    and re.search(r"\d", w["text"])), None)
        if qty is not None:
            starts.append((index, serial))

    result = {}
    consumed = set()
    for start_no, (start, serial) in enumerate(starts):
        end = starts[start_no + 1][0] if start_no + 1 < len(starts) else len(rows)
        group = rows[start:end]
        kept = []
        for row_index, row in enumerate(group):
            words = sorted(row, key=lambda w: w["x0"])
            flat = " ".join(w["text"] for w in words).lower()
            if "terms" in flat and "conditions" in flat or any(w["text"].lower() == "page" for w in words):
                break
            if row_index > 0 and re.search(r"\b(?:sub\s*total|grand\s*total|taxable\s*value|cgst|sgst|igst|gst|round(?:ing)?\s*off|total\s*(?:amount|value))\b", flat):
                break
            kept.append(words)
        if not kept:
            continue

        desc_parts = []
        spec_parts = []
        qty = unit = rate = None
        for line_index, row in enumerate(kept):
            description_end = columns.get("hsn") or (columns["qty"] - 10)
            main = [w["text"] for w in row if columns["description"] <= w["x0"] < description_end]
            if line_index == 0:
                desc_parts = main
                qty_end = (columns["uom"] - 8) if columns.get("uom") is not None else (columns["rate"] - 10)
                qty_word = next((w for w in row if columns["qty"] - 18 <= w["x0"] < qty_end
                                 and re.search(r"\d", w["text"])), None)
                qty = qty_word["text"] if qty_word else None
                if columns.get("uom") is not None:
                    unit = next((w["text"] for w in row if columns["uom"] - 12 <= w["x0"] < columns["rate"] - 10
                                 and not re.search(r"\d", w["text"])), None)
                elif qty_word:
                    unit = next((w["text"] for w in row if w["x0"] >= qty_word["x1"] - 1
                                 and w["x0"] < columns["rate"] - 10
                                 and not re.search(r"\d", w["text"])), None)
            else:
                spec_parts.extend(main)
            if rate is None:
                rate = next((w["text"] for w in row if columns["rate"] - 18 <= w["x0"]
                             and (columns.get("amount") is None or w["x0"] < columns["amount"] - 8)
                             and re.search(r"\d", w["text"])), None)
        amount = None
        if columns.get("amount") is not None:
            for row in kept[:1]:
                amount = next((w["text"] for w in row if columns["amount"] - 18 <= w["x0"]
                               and re.search(r"\d", w["text"])), None)

        description = " ".join(desc_parts).strip()
        if not description or not qty or not rate:
            continue
        spec = " ".join(spec_parts).strip() or "not printed"
        hsn_match = re.search(r"(?i)(?:HSN(?:\s*/\s*SAC)?|SAC)(?:\s*Code)?\s*:?\s*(\d{2,8})", spec)
        hsn_word = None
        if columns.get("hsn") is not None:
            hsn_word = next((w["text"] for w in kept[0]
                             if columns["hsn"] - 16 <= w["x0"] < columns["qty"] - 8
                             and re.fullmatch(r"\d{2,8}", w["text"])), None)
        hsn = hsn_word or (hsn_match.group(1) if hsn_match else "not printed")
        row_text = (
            f"TABLE SN ROW {serial['text'].rstrip('.)')}: description: {description}; HSN: {hsn}; "
            f"Make: not printed; Qty: {qty}; Unit: {unit or 'not printed'}; Rate: {rate}; "
            f"Value: {amount or 'not printed'}; Tax cells: not printed; Total: not printed; Spec: {spec}"
        )
        result[start] = row_text
        consumed.update(range(start, start + len(kept)))
    return result, consumed


def _annotated_table_row(row: list[dict], columns: dict[str, float]) -> str | None:
    """Writes a compact table row with values labelled by their printed columns."""
    row = sorted(row, key=lambda w: w["x0"])
    serial = next((w for w in row if w["x0"] < 80 and re.fullmatch(r"\d{1,3}[.)]?", w["text"])), None)
    if serial is None:
        return None

    hsn_make = (columns["hsn"] + columns["make"]) / 2
    make_qty = (columns["make"] + columns["qty"]) / 2
    qty_rate = (columns["qty"] + columns["rate"]) / 2
    rate_value = (columns["rate"] + columns["value"]) / 2
    value_total = (columns["value"] + columns["total"]) / 2

    description = [w["text"] for w in row if w["x0"] < columns["hsn"]]
    if description and description[0] == serial["text"]:
        description = description[1:]
    if not description:
        return None

    cells = {"hsn": [], "make": [], "qty": [], "rate": [], "value": [], "tax": [], "total": []}
    for word in row:
        x = word["x0"]
        token = word["text"]
        if x < columns["hsn"] or not re.search(r"\d", token):
            continue
        if x < hsn_make:
            cell = "hsn"
        elif x < make_qty:
            cell = "make"
        elif x < qty_rate:
            cell = "qty"
        elif x < rate_value:
            cell = "rate"
        elif x < value_total and not cells["value"]:
            cell = "value"
        elif x >= value_total and x >= columns["total"] - 25:
            cell = "total"
        else:
            cell = "tax"
        cells[cell].append(token)

    label = lambda key: " ".join(cells[key]) if cells[key] else "not printed"
    tax = ", ".join(cells["tax"]) if cells["tax"] else "not printed"
    return (
        f"TABLE ROW {serial['text'].rstrip('.)')}: description: {' '.join(description)}; "
        f"HSN: {label('hsn')}; Make: {label('make')}; Qty: {label('qty')}; Unit: not printed; "
        f"Rate: {label('rate')}; Value: {label('value')}; Tax cells: {tax}; Total: {label('total')}; Spec: not printed"
    )


def _annotated_summary_row(row: list[dict], columns: dict[str, float]) -> str | None:
    row = sorted(row, key=lambda w: w["x0"])
    if not row or row[0]["text"].lower().rstrip(":") != "total":
        return None
    if not (80 <= row[0]["x0"] < columns["hsn"]):
        return None
    rate_value = (columns["rate"] + columns["value"]) / 2
    value_total = (columns["value"] + columns["total"]) / 2
    basic = [w["text"] for w in row if rate_value <= w["x0"] < value_total and re.search(r"\d", w["text"])]
    grand = [w["text"] for w in row if w["x0"] >= columns["total"] - 25 and re.search(r"\d", w["text"])]
    if not basic or not grand:
        return None
    return f"TABLE SUMMARY: Basic: {basic[0]}; Grand Total: {grand[-1]}"


def _annotated_numbered_summary_row(row: list[dict], columns: dict[str, float]) -> str | None:
    """Preserve printed subtotal and payable rows in SN/Description/Amount layouts."""
    row = sorted(row, key=lambda w: w["x0"])
    if not row:
        return None
    label = " ".join(w["text"] for w in row if w["x0"] < columns["qty"] - 10).lower()
    value_x = columns.get("amount") or columns["rate"]
    values = [w["text"] for w in row if w["x0"] >= value_x - 18 and re.search(r"\d", w["text"])]
    if not values:
        return None
    if re.search(r"grand\s*total|net\s*(?:payable|amount)|amount\s*payable|invoice\s*total", label):
        return f"TABLE GRAND TOTAL: {values[-1]}"
    if re.search(r"taxable\s*(?:value|amount)|basic\s*(?:value|amount)|sub\s*-?total|\btotal\b", label):
        return f"TABLE BASIC: {values[-1]}"
    return None


def words_to_text(words: list[dict], y_tolerance: float = 3.0, column_gap: float = 14.0,
                  *, annotate_tables: bool = False, table_columns: dict | None = None) -> str:
    """Rebuilds visual rows from positioned words, marking wide gaps as column breaks.

    Tables are what the model must read. Plain text extraction flattens the
    columns together; keeping a ' | ' where the page had a wide gap preserves them.
    """
    if not words:
        return ""
    ordered = sorted(words, key=lambda w: (w["top"], w["x0"]))
    rows: list[list[dict]] = []
    anchor = None
    for word in ordered:
        if anchor is None or abs(word["top"] - anchor) > y_tolerance:
            rows.append([word])
            anchor = word["top"]
        else:
            rows[-1].append(word)

    columns = table_columns
    if annotate_tables and columns is None:
        columns = _table_columns(rows) or _numbered_table_columns(rows)
    if columns and columns.get("kind") == "numbered":
        numbered_rows, consumed_rows = _annotated_numbered_rows(rows, columns)
    else:
        numbered_rows, consumed_rows = {}, set()
    lines = []
    for row_index, row in enumerate(rows):
        row.sort(key=lambda w: w["x0"])
        if columns:
            if row_index in numbered_rows:
                lines.append(numbered_rows[row_index])
                continue
            if row_index in consumed_rows:
                continue
            summary = _annotated_summary_row(row, columns)
            if summary and columns.get("kind") == "standard":
                lines.append(summary)
                continue
            numbered_summary = _annotated_numbered_summary_row(row, columns) if columns.get("kind") == "numbered" else None
            if numbered_summary:
                lines.append(numbered_summary)
                continue
            annotated = _annotated_table_row(row, columns) if columns.get("kind") == "standard" else None
            if annotated:
                lines.append(annotated)
                continue
        parts = [row[0]["text"]]
        for previous, word in zip(row, row[1:]):
            gap = word["x0"] - previous["x1"]
            parts.append(" | " if gap > column_gap else " ")
            parts.append(word["text"])
        lines.append(re.sub(r"[ \t]+", " ", "".join(parts)).strip())
    return "\n".join(line for line in lines if line)


def pdf_page_texts(data: bytes, max_pages: int, deadline: float) -> tuple[list[str], int]:
    import pdfplumber

    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            total = len(pdf.pages)
            texts = []
            table_columns = None
            for page in pdf.pages[:max_pages]:
                check_deadline(deadline)
                words = page.extract_words(x_tolerance=1.5, y_tolerance=3, keep_blank_chars=False)
                if table_columns is None:
                    rows = []
                    anchor = None
                    for word in sorted(words, key=lambda w: (w["top"], w["x0"])):
                        if anchor is None or abs(word["top"] - anchor) > 3:
                            rows.append([word])
                            anchor = word["top"]
                        else:
                            rows[-1].append(word)
                    table_columns = _table_columns(rows) or _numbered_table_columns(rows)
                texts.append(words_to_text(words, annotate_tables=True, table_columns=table_columns))
            return texts, total
    except RequestTimeout:
        raise
    except Exception as exc:  # corrupt, encrypted, unsupported structure
        raise InvalidDocument(
            "The PDF could not be opened. It may be corrupt or password-protected."
        ) from exc


def _non_space_chars(pages: list[str]) -> int:
    return sum(len(re.sub(r"\s", "", page)) for page in pages)


def has_enough_text(pages: list[str], settings: Settings, *, per_page: bool) -> bool:
    if not pages:
        return False
    total = _non_space_chars(pages)
    if total < settings.min_text_chars:
        return False
    return (total / len(pages)) >= settings.min_chars_per_page if per_page else True


# ---------------------------------------------------------------------------
# Rendering and OCR
# ---------------------------------------------------------------------------

def render_pdf_pages(data: bytes, dpi: int, max_pages: int, deadline: float):
    import pypdfium2 as pdfium

    try:
        pdf = pdfium.PdfDocument(data)
    except Exception as exc:
        raise InvalidDocument(
            "The PDF could not be opened. It may be corrupt or password-protected."
        ) from exc
    try:
        total = len(pdf)
        images = []
        for index in range(min(total, max_pages)):
            check_deadline(deadline)
            page = pdf[index]
            try:
                images.append(page.render(scale=dpi / 72).to_pil())
            finally:
                page.close()
        return images, total
    except RequestTimeout:
        raise
    except Exception as exc:
        raise InvalidDocument("A page of the PDF could not be rendered.") from exc
    finally:
        pdf.close()


def load_image_frames(data: bytes, max_pages: int):
    from PIL import Image, ImageSequence

    try:
        image = Image.open(io.BytesIO(data))
        frames = []
        total = getattr(image, "n_frames", 1)
        for frame in ImageSequence.Iterator(image):
            frames.append(frame.convert("RGB"))
            if len(frames) >= max_pages:
                break
        return frames, total
    except Exception as exc:  # includes decompression-bomb errors
        raise InvalidDocument("The image could not be decoded.") from exc


def ocr_available(settings: Settings) -> bool:
    if not settings.ocr_enabled:
        return False
    try:
        import pytesseract

        _configure_tesseract(pytesseract)
        pytesseract.get_tesseract_version()
        return True
    except Exception:
        return False


def _configure_tesseract(pytesseract) -> None:
    """Find the OCR engine even when the service was not started by our script."""
    configured = os.environ.get("QUOTATION_SERVICE_TESSERACT_CMD", "").strip()
    if configured:
        pytesseract.pytesseract.tesseract_cmd = configured
        return

    executable = shutil.which("tesseract")
    if executable:
        pytesseract.pytesseract.tesseract_cmd = executable
        return

    # The Windows installer does not always add its install folder to PATH.
    for candidate in (
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tesseract-OCR" / "tesseract.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Tesseract-OCR" / "tesseract.exe",
    ):
        if candidate.is_file():
            pytesseract.pytesseract.tesseract_cmd = str(candidate)
            return


def _prepare(image):
    from PIL import ImageOps

    image = image.convert("L")
    if image.width < 1000:
        image = image.resize((image.width * 2, image.height * 2))
    image.thumbnail((3200, 3200))
    return ImageOps.autocontrast(image)


def ocr_image(image, settings: Settings) -> tuple[str, float | None]:
    """Reads one page. Returns (text, mean word confidence 0-100 or None)."""
    import pytesseract
    from pytesseract import Output

    config = f"--psm {settings.ocr_psm} -c preserve_interword_spaces=1"
    try:
        data = pytesseract.image_to_data(
            _prepare(image), lang=settings.ocr_lang, config=config,
            output_type=Output.DICT, timeout=settings.ocr_timeout_s,
        )
    except pytesseract.TesseractNotFoundError as exc:
        raise OcrUnavailable("OCR is not installed on the service host.") from exc
    except RuntimeError as exc:
        if "timeout" in str(exc).lower():
            raise OcrTimeout("OCR of a page took too long.") from exc
        raise OcrUnavailable("OCR failed on this page.") from exc
    except Exception as exc:
        raise OcrUnavailable("OCR failed on this page.") from exc

    lines: dict[tuple[int, int, int], list[dict]] = {}
    confidences: list[float] = []
    for index, text in enumerate(data["text"]):
        text = (text or "").strip()
        if not text:
            continue
        key = (data["block_num"][index], data["par_num"][index], data["line_num"][index])
        word = {
            "text": text, "left": data["left"][index], "width": data["width"][index],
            "height": data["height"][index],
        }
        lines.setdefault(key, []).append(word)
        try:
            conf = float(data["conf"][index])
        except (TypeError, ValueError):
            conf = -1
        if conf >= 0:
            confidences.append(conf)

    out_lines = []
    for words in lines.values():
        words.sort(key=lambda w: w["left"])
        height = median(w["height"] for w in words) or 10
        parts = [words[0]["text"]]
        for previous, word in zip(words, words[1:]):
            gap = word["left"] - (previous["left"] + previous["width"])
            parts.append(" | " if gap > 2.5 * height else " ")
            parts.append(word["text"])
        out_lines.append("".join(parts).strip())

    confidence = round(sum(confidences) / len(confidences)) if confidences else None
    return "\n".join(out_lines), confidence


def acquire(data: bytes, kind: str, mode: str, settings: Settings, deadline: float) -> Acquired:
    """Returns page texts for a PDF or image, or raises a precise ApiError."""
    if kind == "pdf":
        total = 0
        if mode in {"auto", "text"}:
            pages, total = pdf_page_texts(data, settings.max_pages, deadline)
            if has_enough_text(pages, settings, per_page=True):
                return Acquired(pages, "pdf_text", total, len(pages), None)
            if mode == "text":
                raise NoReadableText(
                    "The PDF has no usable text layer (it looks like a scan). "
                    "Retry with mode 'auto' or 'ocr'."
                )
        images, total = _render_for_ocr(data, settings, deadline)
        return _run_ocr(images, total, settings, deadline)

    if mode == "text":
        raise InvalidRequest("An image has no text layer. Use mode 'auto' or 'ocr'.")
    images, total = load_image_frames(data, settings.max_pages)
    return _run_ocr(images, total, settings, deadline)


def _render_for_ocr(data, settings, deadline):
    if not ocr_available(settings):
        raise OcrUnavailable("OCR is disabled or not installed, and this document has no text layer.")
    return render_pdf_pages(data, settings.ocr_dpi, settings.max_pages, deadline)


def _run_ocr(images, total, settings, deadline) -> Acquired:
    if not ocr_available(settings):
        raise OcrUnavailable("OCR is disabled or not installed on the service host.")
    pages, confidences = [], []
    for image in images:
        check_deadline(deadline)
        text, confidence = ocr_image(image, settings)
        pages.append(text)
        if confidence is not None:
            confidences.append(confidence)
    if not has_enough_text(pages, settings, per_page=False):
        raise NoReadableText("No readable text was found in the document, even with OCR.")
    mean = round(sum(confidences) / len(confidences)) if confidences else None
    return Acquired(pages, "ocr", total, len(pages), mean)


def page_images_b64(data: bytes, kind: str, max_pages: int, dpi: int = 130) -> list[str]:
    """PNG pages as base64, for the optional image-reading fallback."""
    if kind == "pdf":
        images, _ = render_pdf_pages(data, dpi, max_pages, time.monotonic() + 120)
    else:
        images, _ = load_image_frames(data, max_pages)
    encoded = []
    for image in images:
        image = image.convert("RGB")
        image.thumbnail((1800, 1800))
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        encoded.append(base64.b64encode(buffer.getvalue()).decode("ascii"))
    return encoded
