"""OllamaClient against a local stand-in for the Ollama HTTP API."""

import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import helpers  # noqa: F401  (sets sys.path)
from quotation_service.errors import ModelInvalidOutput, ModelTimeout, ModelUnavailable
from quotation_service.ollama_client import OllamaClient
from quotation_service.schema import model_schema

CAPTURED = {}


def ndjson(*chunks):
    return b"".join(json.dumps(c).encode() + b"\n" for c in chunks)


class Handler(BaseHTTPRequestHandler):
    behaviour = "ok"

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/api/tags":
            body = json.dumps({"models": [{"name": "qwen2.5:3b-instruct"}, {"name": "tiny:latest"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        CAPTURED["payload"] = json.loads(self.rfile.read(length))
        mode = type(self).behaviour
        if mode in {"404", "500"}:
            self.send_response(int(mode))
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if mode == "slow_headers":
            time.sleep(1.5)
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()

        def send(data):
            self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
            self.wfile.flush()

        try:
            if mode in {"ok", "slow_headers"}:
                send(ndjson({"message": {"content": '{"quotation_'}, "done": False}))
                send(ndjson({"message": {"content": 'ref": "A-1"}'}, "done": True, "done_reason": "stop"}))
            elif mode == "prose":
                send(ndjson({"message": {"content": "Sorry, I cannot do that."}, "done": True, "done_reason": "stop"}))
            elif mode == "fenced":
                send(ndjson({"message": {"content": 'Here: {"a": 1} done'}, "done": True, "done_reason": "stop"}))
            elif mode == "length":
                send(ndjson({"message": {"content": '{"quotation_ref": "A'}, "done": True, "done_reason": "length"}))
            elif mode == "error_chunk":
                send(ndjson({"error": "boom"}))
            elif mode == "stall":
                send(ndjson({"message": {"content": "{"}, "done": False}))
                time.sleep(2)
            elif mode == "garbage_line":
                send(b"not json\n")
            send(b"")
        except (BrokenPipeError, ConnectionResetError):
            pass


class OllamaClientTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.client = OllamaClient(f"http://127.0.0.1:{cls.server.server_address[1]}")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def call(self, behaviour, timeout_s=5.0):
        Handler.behaviour = behaviour
        return self.client.chat_json(
            model="m", messages=[{"role": "user", "content": "x"}], schema=model_schema(),
            options={"temperature": 0}, keep_alive="5m", timeout_s=timeout_s)

    def test_streamed_json_is_assembled_and_request_is_constrained(self):
        self.assertEqual(self.call("ok"), {"quotation_ref": "A-1"})
        payload = CAPTURED["payload"]
        self.assertEqual(payload["model"], "m")
        self.assertTrue(payload["stream"])
        self.assertEqual(payload["format"]["type"], "object", "structured output schema is sent")
        self.assertEqual(payload["options"], {"temperature": 0})
        self.assertEqual(payload["keep_alive"], "5m")

    def test_json_wrapped_in_prose_is_recovered(self):
        self.assertEqual(self.call("fenced"), {"a": 1})

    def test_non_json_answer_is_invalid_output(self):
        for behaviour in ("prose", "length", "garbage_line"):
            with self.assertRaises(ModelInvalidOutput, msg=behaviour):
                self.call(behaviour)

    def test_http_errors_mean_model_unavailable(self):
        for behaviour in ("404", "500", "error_chunk"):
            with self.assertRaises(ModelUnavailable, msg=behaviour):
                self.call(behaviour)

    def test_timeouts_before_and_during_generation(self):
        with self.assertRaises(ModelTimeout):
            self.call("slow_headers", timeout_s=0.5)
        with self.assertRaises(ModelTimeout):
            self.call("stall", timeout_s=0.5)

    def test_server_down(self):
        dead = OllamaClient("http://127.0.0.1:9")
        with self.assertRaises(ModelUnavailable):
            dead.chat_json(model="m", messages=[], schema={}, options={}, keep_alive="1m", timeout_s=2)
        self.assertEqual(dead.health("m"), {"reachable": False, "model_available": False})

    def test_health_matches_model_names_loosely(self):
        self.assertEqual(self.client.health("qwen2.5:3b-instruct"), {"reachable": True, "model_available": True})
        self.assertTrue(self.client.health("tiny")["model_available"], ":latest is implied")
        self.assertFalse(self.client.health("other:1b")["model_available"])


if __name__ == "__main__":
    unittest.main()
