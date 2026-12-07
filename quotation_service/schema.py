"""The structure the model is asked to fill in for a vendor quotation.

All values are nullable strings copied exactly as printed. The model is never
asked to convert, calculate or reformat anything: parsing and validation happen
in normalize.py, where every value is checked against the document text.
"""

from __future__ import annotations

MAX_LINE_ITEMS = 60

HEADER_KEYS = (
    "vendor_name", "vendor_city", "vendor_gstin", "vendor_pan", "buyer_name",
    "quotation_ref", "quotation_date", "validity",
    "delivery_text", "delivery_basis",
    "payment_terms_text", "advance_percent", "credit_period",
    "retention_percent", "retention_release_period",
    "warranty_text",
    "gst_rate", "cgst_rate", "sgst_rate", "igst_rate", "gst_amount",
    "currency", "discount_amount", "freight_amount", "other_charges",
    "quoted_basic", "quoted_total", "gst_treatment",
)

# Short keys keep the model's output (and CPU time) down on long quotations.
ITEM_KEYS = ("desc", "spec", "part", "hsn", "qty", "unit", "rate", "amt", "gst_pct")

_NULLABLE_STRING = {"anyOf": [{"type": "string"}, {"type": "null"}]}


def model_schema(max_line_items: int = MAX_LINE_ITEMS) -> dict:
    item = {
        "type": "object",
        "properties": {key: _NULLABLE_STRING for key in ITEM_KEYS},
        "required": list(ITEM_KEYS),
        "additionalProperties": False,
    }
    properties = {key: _NULLABLE_STRING for key in HEADER_KEYS}
    properties["line_items"] = {"type": "array", "items": item, "maxItems": max_line_items}
    return {
        "type": "object",
        "properties": properties,
        "required": [*HEADER_KEYS, "line_items"],
        "additionalProperties": False,
    }
