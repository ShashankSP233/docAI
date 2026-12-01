"""Shared test helpers: a generated quotation PDF, a fake model client, settings."""

from __future__ import annotations

import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from reportlab.lib.pagesizes import A4  # noqa: E402
from reportlab.pdfgen import canvas  # noqa: E402

from quotation_service.config import Settings  # noqa: E402
from quotation_service.errors import ApiError  # noqa: E402

API_KEY = "test-key-0123456789-abcdefghij"

# Distinctive strings that must never appear in logs.
SECRET_MARKER = "Rainbow Marine Engineering Services"

HEADER_LINES = [
    (40, 800, "Rainbow Marine Engineering Services"),
    (40, 785, "GSTIN: 27CLLPV6143B1ZW"),
    (40, 765, "QUOTATION"),
    (40, 745, "Ref: RMES/Q/26-27/114"),
    (330, 745, "Date: 30-07-2026"),
    (40, 725, "To: Dharti Dredging & Infrastructure Limited"),
    (40, 710, "Kind Attn: Purchase Department"),
]
TABLE_ROWS = [
    ("Sr", "Description", "HSN", "Qty", "Unit", "Rate", "Amount"),
    ("1", "Hoist Turbo Charger Repair Service Kit", "8409", "2", "Nos", "20,000.00", "40,000.00"),
    ("2", "Pump Gasket Set", "8484", "2", "Nos", "3,200.00", "6,400.00"),
]
COLUMNS = (40, 70, 290, 330, 370, 430, 500)
TOTAL_LINES = [
    "Total Basic Value 46,400.00",
    "Freight 1,500.00",
    "GST @ 18% 8,352.00",
    "Grand Total Rs. 56,252.00",
]
TERMS_LINES = [
    "Terms and Conditions:",
    "Delivery: Within 2-3 weeks from the date of PO",
    "Delivery basis: FOR site",
    "Payment: 50% advance with PO, balance within 30 days from invoice",
    "Validity: 30 days from the date of quotation",
    "Warranty: 12 months from date of supply",
]


def make_quotation_pdf() -> bytes:
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    pdf.setFont("Helvetica", 10)
    for x, y, text in HEADER_LINES:
        pdf.drawString(x, y, text)
    y = 670
    for row in TABLE_ROWS:
        for x, cell in zip(COLUMNS, row):
            pdf.drawString(x, y, cell)
        y -= 18
    y -= 10
    for line in TOTAL_LINES:
        pdf.drawString(330, y, line)
        y -= 16
    y -= 14
    for line in TERMS_LINES:
        pdf.drawString(40, y, line)
        y -= 16
    pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def render_png(pdf_bytes: bytes, scale: float = 2.5) -> bytes:
    import pypdfium2 as pdfium

    document = pdfium.PdfDocument(pdf_bytes)
    image = document[0].render(scale=scale).to_pil().convert("RGB")
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def blank_item(**kw) -> dict:
    item = {k: None for k in ("desc", "spec", "part", "hsn", "qty", "unit", "rate", "amt", "gst_pct")}
    item.update(kw)
    return item


def good_model_output() -> dict:
    """What a well-behaved model returns for make_quotation_pdf(): values copied as printed."""
    out = {key: None for key in (
        "vendor_name", "vendor_gstin", "vendor_pan", "buyer_name", "quotation_ref", "quotation_date",
        "validity", "delivery_text", "delivery_basis", "payment_terms_text", "advance_percent",
        "credit_period", "retention_percent", "retention_release_period", "warranty_text",
        "gst_rate", "cgst_rate", "sgst_rate", "igst_rate", "gst_amount", "currency",
        "discount_amount", "freight_amount", "other_charges", "quoted_basic", "quoted_total")}
    out.update({
        "vendor_name": "Rainbow Marine Engineering Services",
        "vendor_gstin": "27CLLPV6143B1ZW",
        "buyer_name": "Dharti Dredging & Infrastructure Limited",
        "quotation_ref": "RMES/Q/26-27/114",
        "quotation_date": "30-07-2026",
        "validity": "30 days from the date of quotation",
        "delivery_text": "Within 2-3 weeks from the date of PO",
        "delivery_basis": "FOR site",
        "payment_terms_text": "50% advance with PO, balance within 30 days from invoice",
        "advance_percent": "50%",
        "credit_period": "30 days from invoice",
        "warranty_text": "12 months from date of supply",
        "gst_rate": "18%", "gst_amount": "8,352.00", "currency": "Rs.",
        "freight_amount": "1,500.00", "quoted_basic": "46,400.00", "quoted_total": "56,252.00",
        "line_items": [
            blank_item(desc="Hoist Turbo Charger Repair Service Kit", hsn="8409", qty="2",
                       unit="Nos", rate="20,000.00", amt="40,000.00"),
            blank_item(desc="Pump Gasket Set", hsn="8484", qty="2", unit="Nos",
                       rate="3,200.00", amt="6,400.00"),
        ],
    })
    return out


class FakeClient:
    """Stands in for OllamaClient. Records what it was asked, returns or raises."""

    def __init__(self, output=None, error=None, health=None):
        self.output = output if output is not None else good_model_output()
        self.error = error
        self.calls: list[dict] = []
        self._health = health or {"reachable": True, "model_available": True}

    def chat_json(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.output

    def health(self, model, timeout=3.0):
        return self._health


def make_settings(**overrides) -> Settings:
    base = dict(api_keys=(API_KEY,), max_upload_bytes=2 * 1024 * 1024, queue_wait_s=0.2,
                request_timeout_s=60.0, ocr_timeout_s=30.0)
    base.update(overrides)
    return Settings(**base)
