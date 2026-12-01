"""Parsing, normalization and grounding. No network, no model."""

import unittest
from decimal import Decimal

from helpers import blank_item
from quotation_service.normalize import build_quotation
from quotation_service.parsing import (
    TextIndex, gstin_check_char, parse_amount, parse_currency, parse_date, parse_gstin, parse_hsn,
    parse_pan, parse_percent, parse_period, parse_quantity,
)

DOC = [
    "Rainbow Marine Engineering Services\nGSTIN: 27CLLPV6143B1ZW\nRef: Q-114  Date: 30-07-2026\n"
    "1 | Widget Alpha | 8409 | 2 | Nos | 20,000.00 | 40,000.00\n"
    "2 | Widget Beta | 8484 | 1 | Nos | 3,200.00 | 3,200.00\n"
    "Total 43,200.00\nGST @ 18% 7,776.00\nGrand Total Rs. 50,976.00\n"
    "Delivery: 10 working days\nValidity: 15 days\nPayment: 100% advance"
]


class Primitives(unittest.TestCase):
    def test_amounts(self):
        self.assertEqual(parse_amount("1,68,315.20"), Decimal("168315.20"))
        self.assertEqual(parse_amount("Rs. 70,000/-"), Decimal("70000"))
        self.assertEqual(parse_amount("₹ 4,87,700"), Decimal("487700"))
        self.assertEqual(parse_amount("(1,200)"), Decimal("-1200"))
        for bad in ("abc", "", None, "12.34.56", "1 234", "null", "N/A"):
            self.assertIsNone(parse_amount(bad), bad)

    def test_quantity_and_percent(self):
        self.assertEqual(parse_quantity("2 Nos"), Decimal("2"))
        self.assertEqual(parse_percent("18%"), Decimal("18"))
        self.assertEqual(parse_percent("50% advance"), Decimal("50"))
        self.assertIsNone(parse_percent("50% advance, 50% on delivery"), "two figures must not be collapsed")
        self.assertIsNone(parse_percent("180%"))

    def test_periods(self):
        self.assertEqual(parse_period("30 days"), 30)
        self.assertEqual(parse_period("Within 2-3 weeks from PO"), 21, "upper bound of a range")
        self.assertEqual(parse_period("10 working days"), 10)
        self.assertEqual(parse_period("2 months"), 60)
        self.assertEqual(parse_period("Net 45"), 45)
        self.assertEqual(parse_period("Ex-stock"), 0)
        self.assertEqual(parse_period("Ready stock, immediate delivery"), 0)
        self.assertIsNone(parse_period("As per site requirement"))
        self.assertIsNone(parse_period("Subject to prior sale"))
        self.assertIsNone(parse_period(None))

    def test_dates_are_day_first(self):
        self.assertEqual(parse_date("30-07-2026"), "2026-07-30")
        self.assertEqual(parse_date("05/08/2026"), "2026-08-05")
        self.assertEqual(parse_date("30-Jul-26"), "2026-07-30")
        self.assertEqual(parse_date("July 30, 2026"), "2026-07-30")
        self.assertEqual(parse_date("12/25/2026"), "2026-12-25", "month-first only when day-first is impossible")
        self.assertIsNone(parse_date("31-02-2026"))

    def test_gstin_pan_hsn(self):
        self.assertEqual(parse_gstin("27CLLPV6143B1ZW"), ("27CLLPV6143B1ZW", None))
        self.assertEqual(parse_gstin("GSTIN: 27 CLLPV6143B1ZW"), ("27CLLPV6143B1ZW", None))
        self.assertEqual(parse_gstin("27CLLPV6143B1ZX"), ("27CLLPV6143B1ZX", "checksum_failed"))
        self.assertEqual(parse_gstin("not a gstin"), (None, "invalid_format"))
        self.assertEqual(gstin_check_char("27CLLPV6143B1Z"), "W")
        self.assertEqual(parse_pan("PAN: CLLPV6143B"), "CLLPV6143B")
        self.assertIsNone(parse_pan("CLLPV6143"))
        self.assertEqual(parse_hsn("8409"), "8409")
        self.assertIsNone(parse_hsn("84A9"))

    def test_currency(self):
        self.assertEqual(parse_currency("Rs."), "INR")
        self.assertEqual(parse_currency("₹"), "INR")
        self.assertIsNone(parse_currency("dollars?!"))


class Evidence(unittest.TestCase):
    def setUp(self):
        self.index = TextIndex(DOC)

    def test_text_evidence_gives_page_and_line(self):
        ev = self.index.find_text("Q-114")
        self.assertEqual(ev["page"], 1)
        self.assertIn("Ref:", ev["snippet"])
        self.assertIsNone(self.index.find_text("Q-999"))

    def test_number_evidence_prefers_the_row_it_belongs_to(self):
        ev = self.index.find_number(Decimal("3200"), near="widgetbeta")
        self.assertIn("Widget Beta", ev["snippet"])

    def test_date_and_currency_evidence(self):
        self.assertIn("30-07-2026", self.index.find_date("2026-07-30")["snippet"])
        self.assertIsNone(self.index.find_date("2026-07-31"))
        self.assertIn("Rs.", self.index.find_currency("INR")["snippet"])
        self.assertIsNone(self.index.find_currency("USD"))


class Grounding(unittest.TestCase):
    def build(self, **fields):
        return build_quotation({"line_items": [], **fields}, TextIndex(DOC))

    def test_present_values_are_kept_with_evidence(self):
        q, warnings = self.build(quotation_ref="Q-114", quotation_date="30-07-2026",
                                 quoted_total="50,976.00", currency="Rs.", gst_rate="18%")
        self.assertEqual(q["reference"]["value"], "Q-114")
        self.assertEqual(q["date"]["value"], "2026-07-30")
        self.assertEqual(q["date"]["printed"], "30-07-2026")
        self.assertEqual(q["commercials"]["quoted_total"]["value"], 50976.0)
        self.assertEqual(q["commercials"]["currency"]["value"], "INR")
        self.assertEqual(q["tax"]["gst_rate"]["value"], 18.0)
        self.assertIsNotNone(q["commercials"]["quoted_total"]["evidence"])
        self.assertEqual(warnings, [])

    def test_durations_keep_their_printed_text(self):
        q, warnings = self.build(validity="15 days", delivery_text="10 working days",
                                 advance_percent="100%")
        self.assertEqual(q["validity_days"]["value"], 15)
        self.assertEqual(q["validity_days"]["printed"], "15 days")
        self.assertEqual(q["delivery"]["days"]["value"], 10)
        self.assertEqual(q["delivery"]["text"]["value"], "10 working days")
        self.assertEqual(q["payment"]["advance_percent"]["value"], 100.0)
        self.assertEqual(warnings, [])

    def test_unparseable_duration_keeps_text_and_warns(self):
        index = TextIndex(["Validity: subject to prior sale"])
        q, warnings = build_quotation({"validity": "subject to prior sale", "line_items": []}, index)
        self.assertIsNone(q["validity_days"]["value"])
        self.assertEqual(q["validity_days"]["printed"], "subject to prior sale")
        self.assertEqual([w["code"] for w in warnings], ["unparsed_period"])

    def test_invented_values_are_discarded_not_kept(self):
        q, warnings = self.build(
            quotation_ref="Q-999", quoted_total="99,999.00", quotation_date="01-01-2026",
            vendor_name="Acme Pvt Ltd", validity="90 days", warranty_text="5 years warranty",
        )
        for value in (q["reference"], q["commercials"]["quoted_total"], q["date"], q["vendor"]["name"],
                      q["validity_days"], q["warranty_text"]):
            self.assertIsNone(value["value"])
            self.assertIsNone(value["evidence"])
        self.assertEqual({w["code"] for w in warnings}, {"ungrounded_value"})
        self.assertEqual(len(warnings), 6)

    def test_missing_values_stay_null_and_nothing_is_computed(self):
        q, _ = self.build(quotation_ref="Q-114")
        self.assertTrue(all(v["value"] is None for v in q["commercials"].values()))
        self.assertIsNone(q["tax"]["gst_amount"]["value"])      # 7,776 is printed but was not asked for

    def test_null_like_strings_become_null(self):
        q, warnings = self.build(quotation_ref="null", warranty_text="N/A", validity="-")
        self.assertIsNone(q["reference"]["value"])
        self.assertIsNone(q["warranty_text"]["value"])
        self.assertEqual(warnings, [])

    def test_bad_formats_are_dropped_with_a_warning(self):
        q, warnings = self.build(vendor_gstin="27CLLPV6143", quotation_date="31-02-2026")
        self.assertIsNone(q["vendor"]["gstin"]["value"])
        self.assertIsNone(q["date"]["value"])
        self.assertEqual([w["code"] for w in warnings], ["invalid_format", "invalid_format"])

    def test_checksum_failure_keeps_value_but_warns(self):
        index = TextIndex(["GSTIN 27CLLPV6143B1ZX"])
        q, warnings = build_quotation({"vendor_gstin": "27CLLPV6143B1ZX", "line_items": []}, index)
        self.assertEqual(q["vendor"]["gstin"]["value"], "27CLLPV6143B1ZX")
        self.assertEqual(warnings[0]["code"], "gstin_checksum_failed")

    def test_two_gst_rates_are_not_merged(self):
        index = TextIndex(["CGST 9%  SGST 9%"])
        q, warnings = build_quotation({"gst_rate": "9% + 9%", "cgst_rate": "9%", "sgst_rate": "9%",
                                       "line_items": []}, index)
        self.assertIsNone(q["tax"]["gst_rate"]["value"])
        self.assertEqual(q["tax"]["cgst_rate"]["value"], 9.0)
        self.assertEqual(q["tax"]["sgst_rate"]["value"], 9.0)

    def test_line_items_are_checked_row_by_row(self):
        items = [
            blank_item(desc="Widget Alpha", hsn="8409", qty="2", unit="Nos", rate="20,000.00", amt="40,000.00"),
            blank_item(desc="Widget Gamma", rate="1.00"),                      # not in document
            blank_item(desc="Widget Beta", qty="7", rate="3,200.00"),          # qty 7 is not printed
            blank_item(desc=None, rate="5.00"),
        ]
        q, warnings = self.build(line_items=items)
        lines = q["line_items"]
        self.assertEqual([l["description"]["value"] for l in lines], ["Widget Alpha", "Widget Beta"])
        self.assertEqual([l["line_no"] for l in lines], [1, 2])
        self.assertEqual(lines[0]["amount"]["value"], 40000.0)
        self.assertIsNone(lines[1]["quantity"]["value"])
        self.assertEqual(lines[1]["rate"]["value"], 3200.0)
        codes = [w["code"] for w in warnings]
        self.assertIn("line_dropped", codes)
        self.assertIn("ungrounded_value", codes)

    def test_repeated_identical_lines_are_dropped(self):
        item = blank_item(desc="Widget Alpha", qty="2", rate="20,000.00")
        q, warnings = self.build(line_items=[dict(item), dict(item), dict(item)])
        self.assertEqual(len(q["line_items"]), 1)
        self.assertEqual([w["code"] for w in warnings], ["duplicate_line_dropped"] * 2)

    def test_vendor_equal_to_buyer_hint_is_discarded(self):
        index = TextIndex(["Dharti Dredging & Infrastructure Limited\nQuotation Q-1"])
        q, warnings = build_quotation(
            {"vendor_name": "Dharti Dredging & Infrastructure Limited", "line_items": []},
            index, buyer_hint="Dharti Dredging")
        self.assertIsNone(q["vendor"]["name"]["value"])
        self.assertEqual(warnings[0]["code"], "vendor_is_buyer")

    def test_without_text_nothing_can_be_verified(self):
        q, _ = build_quotation({"quotation_ref": "X-1", "line_items": []}, None)
        self.assertEqual(q["reference"]["value"], "X-1")
        self.assertIsNone(q["reference"]["evidence"])

    def test_non_dict_model_output_is_survivable(self):
        q, _ = build_quotation(["nonsense"], TextIndex(DOC))
        self.assertEqual(q["line_items"], [])
        self.assertIsNone(q["reference"]["value"])


if __name__ == "__main__":
    unittest.main()
