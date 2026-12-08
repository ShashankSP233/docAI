"""Turning the model's raw output into validated, normalized, evidenced values.

The model only ever copies text. This module:
  * parses each copied string into a typed value (amount, date, GSTIN, ...);
  * checks that the value really appears in the document text ("grounding"),
    and records where (page + the line it was found on) as evidence;
  * drops - never repairs, never guesses - anything that fails.

It performs no arithmetic on quoted figures. Recalculation is the caller's job
and is reported separately, so a printed value can never be confused with a
calculated one. The one conversion it does is reading a printed duration such
as "2-3 weeks" into days; the printed text is always returned beside it.
"""

from __future__ import annotations

import re
from decimal import Decimal

from .parsing import (
    TextIndex, clean, fold, parse_amount, parse_currency, parse_date, parse_gstin, parse_hsn,
    parse_pan, parse_percent, parse_period, parse_quantity,
)

_GSTIN_CANDIDATE = re.compile(r"\b[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]\b", re.I)
_BUYER_SECTION = re.compile(
    r"\b(?:details\s+of\s+buyer|buyer\s+details|billed\s+to|bill\s+to|"
    r"consignee|shipped\s+to|ship\s+to|customer\s+details|purchaser\s+details)\b", re.I,
)
_SELLER_LABEL = re.compile(r"\b(?:supplier|vendor|seller|sold\s+by|our\s+gstin)\b", re.I)


def _supplier_gstin(raw, index: TextIndex | None, warnings: list[dict]) -> str | None:
    """Choose a GSTIN from the supplier area; never mistake a buyer-block GSTIN for it."""
    model_value, _ = parse_gstin(raw)
    if index is None:
        return model_value

    candidates = []
    first_buyer = None
    for line_number, (page, line) in enumerate(index.lines):
        marker = _BUYER_SECTION.search(line)
        if marker and first_buyer is None:
            first_buyer = (line_number, marker.start())
        for match in _GSTIN_CANDIDATE.finditer(line):
            value, _ = parse_gstin(match.group())
            if value:
                candidates.append({
                    "value": value, "line_number": line_number, "page": page,
                    "line": line, "start": match.start(),
                })

    if not candidates:
        return model_value

    seller_candidates = []
    for candidate in candidates:
        line_number = candidate["line_number"]
        line = candidate["line"]
        context = " ".join(text for _, text in index.lines[max(0, line_number - 2):line_number + 1])
        is_before_buyer = first_buyer is not None and (
            line_number < first_buyer[0]
            or (line_number == first_buyer[0] and candidate["start"] < first_buyer[1])
        )
        if is_before_buyer or _SELLER_LABEL.search(context):
            seller_candidates.append(candidate)

    if seller_candidates:
        # Keep the model's choice only when it is in the supplier area; otherwise
        # use the earliest GSTIN before the buyer/consignee block.
        chosen = next((c for c in seller_candidates if c["value"] == model_value), seller_candidates[0])
        if model_value and chosen["value"] != model_value:
            warnings.append({
                "code": "gstin_party_corrected", "path": "quotation.vendor.gstin",
                "message": "The model selected a GSTIN from the buyer/consignee area. The supplier-side GSTIN from the quotation header was selected instead.",
            })
        return chosen["value"]

    # When the document has several GSTINs, or its only GSTIN is in the
    # buyer/consignee section, avoid assigning a buyer's GSTIN to the supplier.
    if len({c["value"] for c in candidates}) > 1 or first_buyer is not None:
        warnings.append({
            "code": "gstin_party_ambiguous", "path": "quotation.vendor.gstin",
            "message": "Multiple GSTINs appear in the quotation, but none could be assigned confidently to the supplier. The supplier GSTIN was left blank for review.",
        })
        return None

    return candidates[0]["value"]
from .schema import MAX_LINE_ITEMS


def field(value=None, printed=None, evidence=None) -> dict:
    return {"value": value, "printed": printed, "evidence": evidence}


class _Builder:
    def __init__(self, index: TextIndex | None, warnings: list[dict]):
        self.index = index
        self.warnings = warnings

    def warn(self, code: str, path: str, message: str) -> None:
        self.warnings.append({"code": code, "path": path, "message": message})

    def _grounded(self, path: str, evidence: dict | None) -> tuple[bool, dict | None]:
        if self.index is None:          # image-reading fallback: nothing to check against
            return True, None
        if evidence is None:
            self.warn("ungrounded_value", path,
                      "The model returned a value that does not appear in the document text. It was discarded.")
            return False, None
        return True, evidence

    def text(self, path: str, raw, max_len: int = 300) -> dict:
        printed = clean(raw)
        if printed is None:
            return field()
        if len(printed) > max_len:
            self.warn("value_too_long", path, "The value was unusually long and was discarded.")
            return field()
        ok, evidence = self._grounded(path, self.index.find_text(printed) if self.index else None)
        return field(printed, printed, evidence) if ok else field()

    def identifier(self, path: str, raw, kind: str) -> dict:
        printed = clean(raw)
        if printed is None:
            return field()
        issue = None
        if kind == "gstin":
            value, issue = parse_gstin(printed)
        elif kind == "pan":
            value = parse_pan(printed)
        else:
            value = parse_hsn(printed)
        if value is None:
            self.warn("invalid_format", path, f"The {kind.upper()} value is not in a valid format and was discarded.")
            return field()
        ok, evidence = self._grounded(path, self.index.find_text(value) if self.index else None)
        if not ok:
            return field()
        if issue == "checksum_failed":
            self.warn("gstin_checksum_failed", path,
                      "This GSTIN fails the check-digit test. It may be misread; verify it on the document.")
        return field(value, printed, evidence)

    def currency(self, path: str, raw) -> dict:
        printed = clean(raw)
        if printed is None:
            return field()
        code = parse_currency(printed)
        if code is None:
            self.warn("invalid_format", path, "The currency was not recognised and was discarded.")
            return field()
        ok, evidence = self._grounded(path, self.index.find_currency(code) if self.index else None)
        return field(code, printed, evidence) if ok else field()

    def date(self, path: str, raw) -> dict:
        printed = clean(raw)
        if printed is None:
            return field()
        iso = parse_date(printed)
        if iso is None:
            self.warn("invalid_format", path, "The date could not be read as a valid date and was discarded.")
            return field()
        ok, evidence = self._grounded(path, self.index.find_date(iso) if self.index else None)
        return field(iso, printed, evidence) if ok else field()

    def period(self, path: str, raw, *, warn_unparsed: bool = True) -> dict:
        """A printed duration. The printed text is kept even when no day count can be read from it."""
        printed = clean(raw)
        if printed is None:
            return field()
        if len(printed) > 300:
            self.warn("value_too_long", path, "The value was unusually long and was discarded.")
            return field()
        ok, evidence = self._grounded(path, self.index.find_text(printed) if self.index else None)
        if not ok:
            return field()
        days = parse_period(printed)
        if days is None and warn_unparsed:
            self.warn("unparsed_period", path, "No number of days could be read from this text. Enter it by hand if needed.")
        return field(days, printed, evidence)

    def number(self, path: str, raw, kind: str, near: str | None = None) -> dict:
        """kind: amount | discount | quantity | percent"""
        printed = clean(raw)
        if printed is None:
            return field()
        if kind == "quantity":
            value = parse_quantity(printed)
        elif kind == "percent":
            value = parse_percent(printed)
        else:
            value = parse_amount(printed)
        if value is None:
            self.warn("invalid_format", path, "The number could not be read and was discarded.")
            return field()
        if kind == "discount":
            value = abs(value)
        elif kind == "amount" and value < 0:
            self.warn("negative_amount", path, "A negative amount was discarded.")
            return field()
        evidence = None
        if self.index is not None:
            evidence = self.index.find_number(value, near=near, percent=(kind == "percent"))
        ok, evidence = self._grounded(path, evidence)
        return field(float(value), printed, evidence) if ok else field()


ITEM_FIELDS = (
    ("spec", "specification", "text"), ("part", "part_no", "text"), ("hsn", "hsn_sac", "hsn"),
    ("qty", "quantity", "quantity"), ("unit", "unit", "unit"), ("rate", "rate", "amount"),
    ("amt", "amount", "amount"), ("gst_pct", "gst_rate", "percent"),
)


def _build_item(b: _Builder, raw: dict, position: int) -> dict | None:
    path = f"quotation.line_items[{position}]"
    description = b.text(f"{path}.description", raw.get("desc"), max_len=400)
    if description["value"] is None:
        b.warn("line_dropped", path, "A line without a verifiable description was dropped.")
        return None
    near = fold(description["printed"])[:24]
    item = {"line_no": position + 1, "description": description}
    for short, name, kind in ITEM_FIELDS:
        value, field_path = raw.get(short), f"{path}.{name}"
        if kind == "hsn":
            item[name] = b.identifier(field_path, value, "hsn")
        elif kind == "text":
            item[name] = b.text(field_path, value, max_len=400 if name == "specification" else 200)
        elif kind == "unit":
            item[name] = b.text(field_path, value, max_len=20)
        else:
            item[name] = b.number(field_path, value, kind, near=near)
    return item


def _gst_treatment(b: _Builder, basic: dict, total: dict, rate: dict, amount: dict) -> dict:
    """Classify tax basis from explicit wording, then clear printed-figure reconciliation."""
    lines = b.index.lines if b.index else []
    explicit_included = re.compile(r"\b(?:gst|tax(?:es)?)\s*(?:is\s*)?(?:included|inclusive|incl\.?\s*(?:of\s*)?(?:gst|tax))\b|\binclusive\s+of\s+(?:gst|tax(?:es)?)\b", re.I)
    explicit_exclusive = re.compile(r"\b(?:gst|tax(?:es)?)\s*(?:is\s*)?(?:extra|excluded|exclusive|additional|over\s+and\s+above)\b|\b(?:plus|\+\s*)gst\b|\bgst\s+extra\b", re.I)
    for page, line in lines:
        if explicit_included.search(line):
            return field("included", line, {"page": page, "snippet": line[:160]})
        if explicit_exclusive.search(line):
            return field("exclusive", line, {"page": page, "snippet": line[:160]})

    basic_value, total_value = basic.get("value"), total.get("value")
    rate_value, tax_value = rate.get("value"), amount.get("value")
    if basic_value is not None and total_value is not None:
        expected_tax = (basic_value * rate_value / 100) if rate_value is not None else tax_value
        if expected_tax is not None:
            if abs(total_value - (basic_value + expected_tax)) <= max(2, total_value * 0.005):
                b.warn("gst_treatment_inferred", "quotation.tax.gst_treatment",
                       "The printed basic, GST and total reconcile as GST-inclusive; verify the tax basis on the quotation.")
                return field("included", None, total.get("evidence"))
            if abs(total_value - basic_value) <= max(1, total_value * 0.002):
                b.warn("gst_treatment_inferred", "quotation.tax.gst_treatment",
                       "The printed basic and total match before GST; verify the tax basis on the quotation.")
                return field("exclusive", None, total.get("evidence"))
    return field("unknown")


def build_quotation(model_output: dict, index: TextIndex | None, buyer_hint: str | None = None):
    """Returns (quotation, warnings). `index` is None when there is no text to check against."""
    warnings: list[dict] = []
    b = _Builder(index, warnings)
    raw = model_output if isinstance(model_output, dict) else {}
    supplier_gstin = _supplier_gstin(raw.get("vendor_gstin"), b.index, warnings)

    vendor = {
        "name": b.text("quotation.vendor.name", raw.get("vendor_name"), 200),
        "city": b.text("quotation.vendor.city", raw.get("vendor_city"), 100),
        "gstin": b.identifier("quotation.vendor.gstin", supplier_gstin, "gstin"),
        "pan": b.identifier("quotation.vendor.pan", raw.get("vendor_pan"), "pan"),
    }
    buyer = {"name": b.text("quotation.buyer.name", raw.get("buyer_name"), 200)}

    hint = fold(buyer_hint) if buyer_hint else ""
    if hint and vendor["name"]["value"] and hint in fold(vendor["name"]["value"]):
        b.warn("vendor_is_buyer", "quotation.vendor.name",
               "The vendor name matches the buyer. It was discarded; enter the vendor from the quotation.")
        vendor["name"] = field()

    delivery_text = b.text("quotation.delivery.text", raw.get("delivery_text"), 300)
    delivery_days = field()
    if delivery_text["value"] is not None:
        days = parse_period(delivery_text["printed"])
        delivery_days = field(days, delivery_text["printed"], delivery_text["evidence"])

    quotation = {
        "vendor": vendor,
        "buyer": buyer,
        "reference": b.text("quotation.reference", raw.get("quotation_ref"), 80),
        "date": b.date("quotation.date", raw.get("quotation_date")),
        "validity_days": b.period("quotation.validity_days", raw.get("validity")),
        "delivery": {
            "days": delivery_days,
            "text": delivery_text,
            "basis": b.text("quotation.delivery.basis", raw.get("delivery_basis"), 120),
        },
        "payment": {
            "advance_percent": b.number("quotation.payment.advance_percent", raw.get("advance_percent"), "percent"),
            "credit_days": b.period("quotation.payment.credit_days", raw.get("credit_period")),
            "retention_percent": b.number("quotation.payment.retention_percent", raw.get("retention_percent"), "percent"),
            "retention_release_days": b.period("quotation.payment.retention_release_days",
                                               raw.get("retention_release_period")),
            "terms_text": b.text("quotation.payment.terms_text", raw.get("payment_terms_text"), 500),
        },
        "tax": {
            "gst_rate": b.number("quotation.tax.gst_rate", raw.get("gst_rate"), "percent"),
            "cgst_rate": b.number("quotation.tax.cgst_rate", raw.get("cgst_rate"), "percent"),
            "sgst_rate": b.number("quotation.tax.sgst_rate", raw.get("sgst_rate"), "percent"),
            "igst_rate": b.number("quotation.tax.igst_rate", raw.get("igst_rate"), "percent"),
            "gst_amount": b.number("quotation.tax.gst_amount", raw.get("gst_amount"), "amount"),
        },
        "commercials": {
            "currency": b.currency("quotation.commercials.currency", raw.get("currency")),
            "discount_amount": b.number("quotation.commercials.discount_amount", raw.get("discount_amount"), "discount"),
            "freight_amount": b.number("quotation.commercials.freight_amount", raw.get("freight_amount"), "amount"),
            "other_charges": b.number("quotation.commercials.other_charges", raw.get("other_charges"), "amount"),
            "quoted_basic": b.number("quotation.commercials.quoted_basic", raw.get("quoted_basic"), "amount"),
            "quoted_total": b.number("quotation.commercials.quoted_total", raw.get("quoted_total"), "amount"),
        },
        "warranty_text": b.text("quotation.warranty_text", raw.get("warranty_text"), 500),
    }
    quotation["tax"]["gst_treatment"] = _gst_treatment(
        b, quotation["commercials"]["quoted_basic"], quotation["commercials"]["quoted_total"],
        quotation["tax"]["gst_rate"], quotation["tax"]["gst_amount"],
    )

    raw_items = raw.get("line_items")
    raw_items = raw_items if isinstance(raw_items, list) else []
    if len(raw_items) > MAX_LINE_ITEMS:
        b.warn("too_many_lines", "quotation.line_items", f"Only the first {MAX_LINE_ITEMS} lines were kept.")
        raw_items = raw_items[:MAX_LINE_ITEMS]

    items, seen = [], {}
    for position, raw_item in enumerate(raw_items):
        if not isinstance(raw_item, dict):
            continue
        item = _build_item(b, raw_item, len(items))
        if item is None:
            continue
        signature = tuple(item[name]["value"] for name in
                          ["description", *[n for _, n, _ in ITEM_FIELDS]])
        allowed = max(1, index.count_lines(fold(item["description"]["printed"]))) if index else 1
        seen[signature] = seen.get(signature, 0) + 1
        if seen[signature] > allowed:
            b.warn("duplicate_line_dropped", f"quotation.line_items[{len(items)}]",
                   "An identical repeated line was dropped; the document shows it fewer times.")
            continue
        item["line_no"] = len(items) + 1
        items.append(item)
    quotation["line_items"] = items
    return quotation, warnings
