"""API contract, authentication, limits and failure handling, with a fake model."""

import io
import json
import threading
import unittest

from helpers import (
    API_KEY, SECRET_MARKER, FakeClient, good_model_output, make_quotation_pdf, make_settings, render_png,
)
from quotation_service import documents
from quotation_service.app import create_app
from quotation_service.config import ConfigError, Settings
from quotation_service.errors import ERROR_CODES, ModelInvalidOutput, ModelTimeout, ModelUnavailable

AUTH = {"Authorization": f"Bearer {API_KEY}"}
URL = "/v1/quotations/extract"
OCR_OK = documents.ocr_available(make_settings())


def post(client, data, *, name="quote.pdf", headers=AUTH, **form):
    body = {"file": (io.BytesIO(data), name)} if data is not None else {}
    body.update(form)
    return client.post(URL, data=body, headers=headers, content_type="multipart/form-data")


def make(settings=None, fake=None):
    fake = fake or FakeClient()
    app = create_app(settings or make_settings(), client=fake)
    return app.test_client(), fake, app


def assert_error(test, response, status, code):
    test.assertEqual(response.status_code, status, response.get_data(as_text=True))
    body = response.get_json()
    test.assertEqual(set(body), {"error"})
    test.assertEqual(body["error"]["code"], code)
    test.assertTrue(body["error"]["message"])
    test.assertEqual(body["error"]["request_id"], response.headers["X-Request-ID"])
    test.assertIn(code, ERROR_CODES)


def is_field(v):
    return isinstance(v, dict) and set(v) == {"value", "printed", "evidence"}


class Contract(unittest.TestCase):
    def test_success_response_matches_the_v1_contract(self):
        client, fake, _ = make()
        response = post(client, make_quotation_pdf(), buyer_hint="Dharti Dredging")
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        body = response.get_json()

        self.assertEqual(body["api_version"], "v1")
        self.assertEqual(body["schema_version"], "quotation-extraction.v1")
        self.assertEqual(body["verification"], "unverified")
        self.assertEqual(body["request_id"], response.headers["X-Request-ID"])
        self.assertEqual(body["document"]["text_source"], "pdf_text")
        self.assertEqual(body["document"]["page_count"], 1)
        self.assertEqual(body["model"]["provider"], "ollama")
        self.assertEqual(set(body["timing_ms"]), {"text", "model", "total"})
        self.assertIsInstance(body["warnings"], list)

        q = body["quotation"]
        self.assertEqual(set(q), {"vendor", "buyer", "reference", "date", "validity_days", "delivery",
                                  "payment", "tax", "commercials", "warranty_text", "line_items"})
        self.assertEqual(set(q["vendor"]), {"name", "gstin", "pan"})
        self.assertEqual(set(q["delivery"]), {"days", "text", "basis"})
        self.assertEqual(set(q["payment"]), {"advance_percent", "credit_days", "retention_percent",
                                             "retention_release_days", "terms_text"})
        self.assertEqual(set(q["tax"]), {"gst_rate", "cgst_rate", "sgst_rate", "igst_rate", "gst_amount"})
        self.assertEqual(set(q["commercials"]), {"currency", "discount_amount", "freight_amount",
                                                 "other_charges", "quoted_basic", "quoted_total"})
        for value in (q["reference"], q["date"], q["validity_days"], q["warranty_text"],
                      *q["vendor"].values(), *q["buyer"].values(), *q["delivery"].values(),
                      *q["payment"].values(), *q["tax"].values(), *q["commercials"].values()):
            self.assertTrue(is_field(value), value)

        self.assertEqual(q["vendor"]["name"]["value"], "Rainbow Marine Engineering Services")
        self.assertEqual(q["vendor"]["gstin"]["value"], "27CLLPV6143B1ZW")
        self.assertEqual(q["reference"]["value"], "RMES/Q/26-27/114")
        self.assertEqual(q["date"]["value"], "2026-07-30")
        self.assertEqual(q["validity_days"]["value"], 30)
        self.assertEqual(q["delivery"]["days"]["value"], 21)
        self.assertEqual(q["delivery"]["days"]["printed"], "Within 2-3 weeks from the date of PO")
        self.assertEqual(q["delivery"]["basis"]["value"], "FOR site")
        self.assertEqual(q["payment"]["advance_percent"]["value"], 50.0)
        self.assertEqual(q["payment"]["credit_days"]["value"], 30)
        self.assertEqual(q["tax"]["gst_rate"]["value"], 18.0)
        self.assertEqual(q["commercials"]["quoted_total"]["value"], 56252.0)
        self.assertEqual(q["commercials"]["quoted_total"]["evidence"]["page"], 1)
        self.assertIn("56,252.00", q["commercials"]["quoted_total"]["evidence"]["snippet"])
        self.assertIsNone(q["commercials"]["discount_amount"]["value"], "absent stays null")

        self.assertEqual(len(q["line_items"]), 2)
        line = q["line_items"][0]
        self.assertEqual(line["line_no"], 1)
        for name in ("description", "specification", "part_no", "hsn_sac", "quantity", "unit",
                     "rate", "amount", "gst_rate"):
            self.assertTrue(is_field(line[name]), name)
        self.assertEqual(line["amount"]["value"], 40000.0)
        json.dumps(body)

        call = fake.calls[0]
        self.assertIn("RMES/Q/26-27/114", call["messages"][1]["content"])
        self.assertIn("Dharti Dredging", call["messages"][1]["content"])
        self.assertEqual(call["schema"]["type"], "object")
        self.assertEqual(call["options"]["temperature"], 0)

    def test_columns_survive_text_extraction(self):
        pages, _ = documents.pdf_page_texts(make_quotation_pdf(), 3, 1e12)
        row = next(line for line in pages[0].splitlines() if "Pump Gasket Set" in line)
        self.assertIn(" | ", row)
        self.assertIn("3,200.00", row)

    def test_model_garbage_cannot_reach_the_response(self):
        out = good_model_output()
        out["quotation_ref"] = "FAKE-0000"
        out["quoted_total"] = "1,00,000.00"
        client, _, _ = make(fake=FakeClient(output=out))
        q = post(client, make_quotation_pdf()).get_json()["quotation"]
        self.assertIsNone(q["reference"]["value"])
        self.assertIsNone(q["commercials"]["quoted_total"]["value"])

    def test_omitted_values_are_not_calculated(self):
        out = good_model_output()
        out["quoted_total"] = None
        out["gst_amount"] = None
        client, _, _ = make(fake=FakeClient(output=out))
        q = post(client, make_quotation_pdf()).get_json()["quotation"]
        self.assertIsNone(q["commercials"]["quoted_total"]["value"])
        self.assertIsNone(q["tax"]["gst_amount"]["value"])

    def test_text_truncation_is_reported(self):
        client, _, _ = make(make_settings(max_text_chars=120))
        body = post(client, make_quotation_pdf()).get_json()
        self.assertTrue(body["document"]["text_truncated"])
        self.assertIn("text_truncated", [w["code"] for w in body["warnings"]])


class Health(unittest.TestCase):
    def test_ok(self):
        client, _, _ = make()
        response = client.get("/v1/health")
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertIn(body["status"], {"ok", "degraded"})
        self.assertTrue(body["ollama"]["model_available"])
        self.assertEqual(body["api_version"], "v1")

    def test_model_missing_or_server_down_is_503(self):
        for health in ({"reachable": True, "model_available": False},
                       {"reachable": False, "model_available": False}):
            client, _, _ = make(fake=FakeClient(health=health))
            response = client.get("/v1/health")
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.get_json()["status"], "unavailable")

    def test_health_needs_no_key_and_leaks_no_secrets(self):
        client, _, _ = make()
        self.assertNotIn(API_KEY, client.get("/v1/health").get_data(as_text=True))


class Auth(unittest.TestCase):
    def test_missing_wrong_and_malformed_keys_are_401(self):
        client, fake, _ = make()
        pdf = make_quotation_pdf()
        for headers in ({}, {"Authorization": "Bearer wrong-key-wrong-key-wrong-key"},
                        {"Authorization": API_KEY}, {"Authorization": "Basic abc"}, {"Authorization": "Bearer "}):
            response = post(client, pdf, headers=headers)
            assert_error(self, response, 401, "unauthorized")
            self.assertIn("Bearer", response.headers["WWW-Authenticate"])
        self.assertEqual(fake.calls, [], "the model is never reached without a valid key")

    def test_any_configured_key_is_accepted(self):
        other = "second-key-0123456789-abcdefgh"
        client, _, _ = make(make_settings(api_keys=(API_KEY, other)))
        self.assertEqual(post(client, make_quotation_pdf(), headers={"Authorization": f"Bearer {other}"}).status_code, 200)

    def test_service_refuses_to_start_without_keys(self):
        with self.assertRaises(ConfigError):
            Settings.from_env({})
        with self.assertRaises(ConfigError):
            Settings.from_env({"QUOTATION_SERVICE_API_KEYS": "short"})
        self.assertTrue(Settings.from_env({"QUOTATION_SERVICE_ALLOW_NO_AUTH": "true"}).allow_no_auth)
        with self.assertRaises(ConfigError):
            create_app(Settings(api_keys=(), allow_no_auth=False), client=FakeClient())


class Validation(unittest.TestCase):
    def setUp(self):
        self.client, self.fake, _ = make()

    def test_missing_empty_and_unsupported_files(self):
        assert_error(self, post(self.client, None), 400, "invalid_request")
        assert_error(self, post(self.client, b""), 400, "invalid_request")
        assert_error(self, post(self.client, b"just some text, not a document", name="a.pdf"), 415, "unsupported_media_type")
        assert_error(self, post(self.client, b"PK\x03\x04 zip", name="a.pdf"), 415, "unsupported_media_type")

    def test_bad_options(self):
        assert_error(self, post(self.client, make_quotation_pdf(), mode="vision"), 400, "invalid_request")
        assert_error(self, post(self.client, make_quotation_pdf(), buyer_hint="x" * 201), 400, "invalid_request")

    def test_oversized_upload(self):
        big = b"%PDF-1.4\n" + b"0" * (3 * 1024 * 1024)
        assert_error(self, post(self.client, big), 413, "file_too_large")

    def test_corrupt_pdf(self):
        assert_error(self, post(self.client, b"%PDF-1.4\nthis is not really a pdf"), 422, "invalid_document")

    def test_unknown_route_and_method(self):
        assert_error(self, self.client.get("/v1/nothing"), 404, "not_found")
        assert_error(self, self.client.get(URL), 405, "method_not_allowed")
        self.assertEqual(self.fake.calls, [])


class ModelFailures(unittest.TestCase):
    def check(self, error, status, code):
        client, _, _ = make(fake=FakeClient(error=error))
        assert_error(self, post(client, make_quotation_pdf()), status, code)

    def test_timeout(self):
        self.check(ModelTimeout("slow"), 504, "model_timeout")

    def test_model_unavailable(self):
        self.check(ModelUnavailable("down"), 503, "model_unavailable")

    def test_invalid_output(self):
        self.check(ModelInvalidOutput("junk"), 502, "model_invalid_output")

    def test_unexpected_errors_do_not_leak_details(self):
        client, _, _ = make(fake=FakeClient(error=RuntimeError("secret quotation text 12345")))
        response = post(client, make_quotation_pdf())
        assert_error(self, response, 500, "internal_error")
        self.assertNotIn("secret", response.get_data(as_text=True))


class Concurrency(unittest.TestCase):
    def test_second_request_gets_429_while_the_slot_is_busy(self):
        started, release = threading.Event(), threading.Event()

        class Blocking(FakeClient):
            def chat_json(self, **kwargs):
                started.set()
                release.wait(10)
                return super().chat_json(**kwargs)

        client, _, app = make(make_settings(max_concurrency=1, queue_wait_s=0.1), Blocking())
        results = {}

        def first():
            results["first"] = post(app.test_client(), make_quotation_pdf()).status_code

        thread = threading.Thread(target=first)
        thread.start()
        self.assertTrue(started.wait(5))
        busy = post(client, make_quotation_pdf())
        assert_error(self, busy, 429, "busy")
        self.assertIn("Retry-After", busy.headers)
        release.set()
        thread.join(10)
        self.assertEqual(results["first"], 200)
        self.assertEqual(post(client, make_quotation_pdf()).status_code, 200, "the slot is released afterwards")


@unittest.skipUnless(OCR_OK, "Tesseract is not installed")
class Ocr(unittest.TestCase):
    def test_image_goes_through_ocr_and_is_still_grounded(self):
        client, fake, _ = make()
        response = post(client, render_png(make_quotation_pdf(), 3), name="scan.png")
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        body = response.get_json()
        self.assertEqual(body["document"]["text_source"], "ocr")
        self.assertIsInstance(body["document"]["ocr_confidence"], int)
        self.assertIn("Pump Gasket", fake.calls[0]["messages"][1]["content"])
        q = body["quotation"]
        # Whatever OCR misread is discarded rather than trusted: no value without evidence.
        for value in (q["reference"], q["commercials"]["quoted_total"], q["vendor"]["name"]):
            self.assertTrue(value["value"] is None or value["evidence"] is not None)

    def test_text_mode_refuses_images_and_blank_images_have_no_text(self):
        client, _, _ = make()
        assert_error(self, post(client, render_png(make_quotation_pdf()), mode="text"), 400, "invalid_request")
        from PIL import Image
        blank = io.BytesIO()
        Image.new("RGB", (800, 600), "white").save(blank, format="PNG")
        assert_error(self, post(client, blank.getvalue()), 422, "no_readable_text")

    def test_image_only_pdf_is_ocrd_and_text_mode_refuses_it(self):
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.utils import ImageReader
        from reportlab.pdfgen import canvas
        out = io.BytesIO()
        pdf = canvas.Canvas(out, pagesize=A4)
        pdf.drawImage(ImageReader(io.BytesIO(render_png(make_quotation_pdf(), 3))), 0, 0, *A4)
        pdf.save()
        client, _, _ = make()
        scanned = out.getvalue()
        assert_error(self, post(client, scanned, mode="text"), 422, "no_readable_text")
        self.assertEqual(post(client, scanned).get_json()["document"]["text_source"], "ocr")


class OcrDisabledAndVision(unittest.TestCase):
    def test_scan_with_ocr_disabled_reports_ocr_unavailable(self):
        client, fake, _ = make(make_settings(ocr_enabled=False))
        assert_error(self, post(client, render_png(make_quotation_pdf()), name="scan.png"), 503, "ocr_unavailable")
        self.assertEqual(fake.calls, [])

    def test_vision_fallback_is_off_by_default_and_flagged_when_used(self):
        image = render_png(make_quotation_pdf())
        off_client, _, _ = make(make_settings(ocr_enabled=False, vision_model="some-vlm"))
        assert_error(self, post(off_client, image, name="scan.png"), 503, "ocr_unavailable")

        client, fake, _ = make(make_settings(ocr_enabled=False, vision_fallback=True, vision_model="some-vlm"))
        body = post(client, image, name="scan.png").get_json()
        self.assertEqual(body["document"]["text_source"], "vision")
        self.assertEqual(body["document"]["fallback_reason"], "ocr_unavailable")
        self.assertTrue(body["model"]["vision"])
        self.assertIn("image_reading_unverified", [w["code"] for w in body["warnings"]])
        self.assertIsNone(body["quotation"]["reference"]["evidence"])
        self.assertEqual(fake.calls[0]["model"], "some-vlm")
        self.assertTrue(fake.calls[0]["messages"][1]["images"])


class Logging(unittest.TestCase):
    def test_logs_contain_no_document_content_or_keys(self):
        client, _, _ = make()
        with self.assertLogs("quotation_service", level="DEBUG") as captured:
            post(client, make_quotation_pdf(), name="Rainbow-secret-name.pdf")
            post(client, make_quotation_pdf(), headers={"Authorization": "Bearer nope-nope-nope-nope-nope-nope"})
            post(client, b"junk")
        text = "\n".join(captured.output)
        for forbidden in (SECRET_MARKER, "RMES/Q/26-27/114", "56,252.00", API_KEY,
                          "Rainbow-secret-name", "nope-nope", "27CLLPV6143B1ZW"):
            self.assertNotIn(forbidden, text)
        self.assertIn("request_id=", text)


if __name__ == "__main__":
    unittest.main()
