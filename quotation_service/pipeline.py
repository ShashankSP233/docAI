"""The extraction pipeline: text -> model -> validated quotation."""

from __future__ import annotations

import math
import re
import time

from . import API_VERSION, SCHEMA_VERSION
from . import documents
from .config import Settings
from .errors import NoReadableText, OcrUnavailable
from .normalize import build_quotation
from .parsing import TextIndex
from .prompts import PROMPT_VERSION, build_text_messages, build_vision_messages
from .schema import model_schema

NOTICE = (
    "Every value is machine-extracted and unverified. 'printed' is the text copied from the document; "
    "'value' is that text parsed into a typed value (durations are read into days); 'evidence' is where "
    "it was found. The service does not replace or fill in quoted figures; it checks arithmetic for "
    "inconsistencies and adds warnings. Have a person review before relying on any value."
)


def _prepare_text(pages: list[str], limit: int) -> tuple[str, list[str], bool]:
    """Joins pages with markers, stopping at the character limit on a line boundary."""
    used, kept_pages, truncated = 0, [], False
    chunks = []
    for number, text in enumerate(pages, 1):
        marker = f"=== PAGE {number} ==="
        kept_lines = []
        for line in text.splitlines():
            cost = len(line) + 1
            if used + cost > limit:
                truncated = True
                break
            kept_lines.append(line)
            used += cost
        kept_pages.append("\n".join(kept_lines))
        chunks.append(f"{marker}\n" + "\n".join(kept_lines))
        if truncated:
            kept_pages.extend([""] * (len(pages) - number))
            break
    return "\n\n".join(chunks), kept_pages, truncated


def _number_value(group: dict, key: str) -> float | None:
    field = group.get(key) if isinstance(group, dict) else None
    value = field.get("value") if isinstance(field, dict) else None
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    return None


def _arithmetic_warnings(quotation: dict) -> list[dict]:
    """Flag inconsistencies without changing or filling any extracted values."""
    warnings = []
    items = quotation.get("line_items", [])
    if not isinstance(items, list):
        return warnings

    amounts = []
    for index, item in enumerate(items):
        quantity = _number_value(item, "quantity")
        rate = _number_value(item, "rate")
        amount = _number_value(item, "amount")
        if amount is not None:
            amounts.append(amount)
        if quantity is None or rate is None or amount is None:
            continue
        expected = quantity * rate
        if abs(amount - expected) > max(1.0, abs(amount) * 0.005):
            warnings.append({
                "code": "line_arithmetic_mismatch",
                "path": f"quotation.line_items[{index}].amount",
                "message": (
                    f"Line {index + 1} quantity × rate is {expected:.2f}, but the extracted line amount is "
                    f"{amount:.2f}. Check the table columns against the quotation."
                ),
            })

    commercials = quotation.get("commercials", {})
    basic = _number_value(commercials, "quoted_basic")
    descriptions = " ".join(
        str((item.get("description") or {}).get("value") or "").lower()
        for item in items if isinstance(item, dict)
    )
    expected_basic = sum(amounts)
    discount = _number_value(commercials, "discount_amount") or 0
    freight = _number_value(commercials, "freight_amount") or 0
    other = _number_value(commercials, "other_charges") or 0
    if discount and not re.search(r"discount|rebate", descriptions):
        expected_basic -= discount
    if freight and not re.search(r"freight|forwarding", descriptions):
        expected_basic += freight
    if other and not re.search(r"packing|handling|insurance|other charge", descriptions):
        expected_basic += other

    if items and len(amounts) == len(items) and basic is not None:
        if abs(expected_basic - basic) > max(2.0, abs(basic) * 0.005):
            warnings.append({
                "code": "line_total_mismatch",
                "path": "quotation.commercials.quoted_basic",
                "message": (
                    f"Extracted line amounts and separate adjustments give {expected_basic:.2f}, while the "
                    f"printed basic total is {basic:.2f}. A line or adjustment may be missing or misread."
                ),
            })
    return warnings


def _overlay_positioned_cells(model_out: dict, text: str) -> dict:
    """Use PDF-position-labelled cells for table numbers; keep the model's other fields."""
    if not isinstance(model_out, dict):
        return model_out
    row_pattern = re.compile(
        r"^TABLE (?:ROW|SN ROW) (\d+): description: (.*?); HSN: (.*?); Make: .*?; "
        r"Qty: (.*?); Unit: (.*?); Rate: (.*?); Value: (.*?); "
        r"Tax cells: .*?; Total: .*?; Spec: (.*)$"
    )
    rows = []
    for line in text.splitlines():
        match = row_pattern.match(line.strip())
        if not match:
            continue
        row_no, description, hsn, quantity, unit, rate, amount, spec = match.groups()
        def present(value):
            value = value.strip()
            return None if not value or value.lower() == "not printed" else value
        rows.append({
            "row_no": int(row_no), "desc": present(description), "hsn": present(hsn),
            "qty": present(quantity), "unit": present(unit), "rate": present(rate),
            "amt": present(amount), "spec": present(spec),
        })

    raw_items = model_out.get("line_items")
    model_items = raw_items if isinstance(raw_items, list) else []
    merged = []
    for index, row in enumerate(rows):
        item = dict(model_items[index]) if index < len(model_items) and isinstance(model_items[index], dict) else {}
        if row["desc"]:
            item["desc"] = row["desc"]
        for key in ("hsn", "qty", "unit", "rate", "spec"):
            if row[key] is not None:
                item[key] = row[key]
        # A positioned row with no Value cell means the document did not print
        # a line amount; never keep a model-calculated or tax-inclusive figure.
        item["amt"] = row["amt"]
        for key in ("spec", "part", "unit", "gst_pct"):
            item.setdefault(key, None)
        merged.append(item)
        if re.search(r"freight|forwarding", row["desc"] or "", re.I) and row["amt"]:
            model_out["freight_amount"] = row["amt"]

    # Preserve any extra model rows so the normalizer can discard and warn about them.
    merged.extend(item for item in model_items[len(rows):] if isinstance(item, dict))
    if rows:
        model_out["line_items"] = merged

    summary = re.search(r"^TABLE SUMMARY: Basic: (.*?); Grand Total: (.*?)\s*$", text, re.M)
    if summary:
        model_out["quoted_basic"] = summary.group(1)
        model_out["quoted_total"] = summary.group(2)
    else:
        basic = re.search(r"^TABLE BASIC: (.*?)\s*$", text, re.M)
        grand = re.search(r"^TABLE GRAND TOTAL: (.*?)\s*$", text, re.M)
        if basic:
            model_out["quoted_basic"] = basic.group(1)
        if grand:
            model_out["quoted_total"] = grand.group(1)

    # Prefer the clearly labelled printed tax summary over a model-picked
    # line-item tax cell or a rounded-off amount.
    for line in text.splitlines():
        if not re.search(r"\b(?:total\s+(?:tax|gst)|(?:tax|gst)\s+total)\b", line, re.I):
            continue
        amounts = re.findall(r"(?<![A-Za-z])(?:\d{1,3}(?:,\d{2,3})+|\d+)(?:\.\d{1,2})?", line)
        if amounts:
            model_out["gst_amount"] = amounts[-1]
            break
    return model_out


class Extractor:
    def __init__(self, settings: Settings, client):
        self.settings = settings
        self.client = client

    def _options(self) -> dict:
        options = {
            "temperature": 0,
            "seed": 0,
            "num_ctx": self.settings.num_ctx,
            "num_predict": self.settings.num_predict,
        }
        if self.settings.num_thread:
            options["num_thread"] = self.settings.num_thread
        return options

    def _vision_allowed(self) -> bool:
        return bool(self.settings.vision_fallback and self.settings.vision_model)

    def run(self, data: bytes, kind: str, *, mode: str = "auto", buyer_hint: str | None = None) -> dict:
        settings = self.settings
        started = time.monotonic()
        deadline = started + settings.request_timeout_s

        warnings: list[dict] = []
        acquired = None
        fallback_reason = None
        try:
            acquired = documents.acquire(data, kind, mode, settings, deadline)
        except (NoReadableText, OcrUnavailable) as exc:
            if not self._vision_allowed():
                raise
            fallback_reason = exc.code
        text_done = time.monotonic()

        remaining = max(1.0, deadline - time.monotonic())
        model_timeout = min(settings.ollama_timeout_s, remaining)

        if acquired is not None:
            text, kept_pages, truncated = _prepare_text(acquired.pages, settings.max_text_chars)
            positioned_rows = any(line.startswith(("TABLE ROW ", "TABLE SN ROW ")) for line in text.splitlines())
            numbered_rows = any(line.startswith("TABLE SN ROW ") for line in text.splitlines())
            model_text = "\n".join(line for line in text.splitlines() if not line.startswith("TABLE SN ROW ")) \
                if numbered_rows else text
            if truncated:
                warnings.append({
                    "code": "text_truncated", "path": "document",
                    "message": "The document text was longer than the configured limit; later lines were not read.",
                })
            if acquired.page_count > acquired.pages_processed:
                warnings.append({
                    "code": "pages_skipped", "path": "document",
                    "message": f"Only the first {acquired.pages_processed} of {acquired.page_count} pages were read.",
                })
            model_out = self.client.chat_json(
                model=settings.model,
                messages=build_text_messages(model_text, buyer_hint, line_items_prepared=numbered_rows),
                schema=model_schema(max_line_items=0 if numbered_rows else 60), options=self._options(),
                keep_alive=settings.keep_alive, timeout_s=model_timeout,
            )
            model_out = _overlay_positioned_cells(model_out, text)
            quotation, found = build_quotation(model_out, TextIndex(kept_pages), buyer_hint)
            document = {
                "page_count": acquired.page_count, "pages_processed": acquired.pages_processed,
                "text_source": acquired.source, "ocr_confidence": acquired.ocr_confidence,
                "text_truncated": truncated,
            }
            model_name, vision = settings.model, False
        else:
            images = documents.page_images_b64(data, kind, settings.vision_max_pages)
            model_out = self.client.chat_json(
                model=settings.vision_model, messages=build_vision_messages(images, buyer_hint),
                schema=model_schema(), options=self._options(),
                keep_alive=settings.keep_alive, timeout_s=model_timeout,
            )
            quotation, found = build_quotation(model_out, None, buyer_hint)
            found.append({
                "code": "image_reading_unverified", "path": "document",
                "message": "No text could be extracted, so the page image was read by a vision model. "
                           "Values could not be checked against document text and carry no evidence.",
            })
            document = {
                "page_count": len(images), "pages_processed": len(images),
                "text_source": "vision", "ocr_confidence": None, "text_truncated": False,
                "fallback_reason": fallback_reason,
            }
            model_name, vision = settings.vision_model, True

        warnings.extend(found)
        warnings.extend(_arithmetic_warnings(quotation))
        done = time.monotonic()
        return {
            "api_version": API_VERSION,
            "schema_version": SCHEMA_VERSION,
            "verification": "unverified",
            "notice": NOTICE,
            "document": document,
            "model": {"provider": "ollama", "name": model_name, "vision": vision,
                      "prompt_version": PROMPT_VERSION},
            "quotation": quotation,
            "warnings": warnings,
            "timing_ms": {
                "text": round((text_done - started) * 1000),
                "model": round((done - text_done) * 1000),
                "total": round((done - started) * 1000),
            },
        }
