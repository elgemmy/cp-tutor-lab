import json, sys, tempfile, threading, unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gmi_client import BudgetExceeded, GMIClient, GMIError, Ledger

PRICES = {"m": {"input_per_million": 1.0, "output_per_million": 2.0}}
OK = {"id": "r1", "model": "m-real", "choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}],
      "usage": {"prompt_tokens": 10, "completion_tokens": 5}}


class ClientTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "ledger.jsonl"
        self.calls = 0

    def client(self, replies, cap=1.0, **kw):
        replies = iter(replies)
        def transport(url, body, headers, timeout):
            self.calls += 1
            reply = next(replies)
            if isinstance(reply, Exception):
                raise reply
            status, data = reply
            return status, {"X-Request-Id": "q"}, data if isinstance(data, bytes) else json.dumps(data).encode()
        return GMIClient(ledger=Ledger(self.path, cap), prices=PRICES, api_key="sekrit",
                         transport=transport, sleep=lambda s: None, **kw)

    def ask(self, client, **kw):
        return client.chat(**{"model": "m", "messages": [{"role": "user", "content": "x"}],
                              "max_tokens": 100, "run_id": "t", **kw})

    def test_settles_to_reported_usage(self):
        client = self.client([(200, OK)])
        self.assertEqual(self.ask(client)["model_returned"], "m-real")
        self.assertAlmostEqual(client.ledger.spent(), 20 / 1e6)
        self.assertNotIn("sekrit", self.path.read_text())

    def test_cap_blocks_before_sending_and_survives_restart(self):
        with self.assertRaises(BudgetExceeded):
            self.ask(self.client([], cap=1e-9))
        self.assertEqual(self.calls, 0)
        self.ask(self.client([(200, {**OK, "usage": {"prompt_tokens": 900_000, "completion_tokens": 0}})]))
        with self.assertRaises(BudgetExceeded):
            self.ask(self.client([(200, OK)]), max_tokens=60_000)
        self.assertEqual(self.calls, 1)

    def test_timeout_keeps_worst_case_and_does_not_retry(self):
        client = self.client([TimeoutError("sekrit"), (200, OK)])
        with self.assertRaises(GMIError) as caught:
            self.ask(client)
        self.assertNotIn("sekrit", str(caught.exception))
        self.assertEqual(self.calls, 1)
        self.assertGreater(client.ledger.spent(), 200 / 1e6)

    def test_missing_or_bad_usage_keeps_worst_case(self):
        for usage in (None, {"prompt_tokens": -5, "completion_tokens": 1}, {"prompt_tokens": True, "completion_tokens": 1}):
            client = self.client([(200, {**OK, "usage": usage})])
            before = client.ledger.spent()
            self.assertFalse(self.ask(client)["usage_reported"])
            self.assertGreater(client.ledger.spent() - before, 200 / 1e6)

    def test_reasoning_only_in_total_is_billed_and_zero_usage_is_unknown(self):
        client = self.client([(200, {**OK, "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 95}})])
        self.assertAlmostEqual(self.ask(client)["cost_usd_estimate"], (10 + 2 * 85) / 1e6)
        client = self.client([(200, {**OK, "usage": {"prompt_tokens": 0, "completion_tokens": 0}})])
        self.assertFalse(self.ask(client)["usage_reported"])

    def test_retries_429_then_succeeds(self):
        client = self.client([(429, b"slow"), (200, OK)])
        self.assertEqual(self.ask(client)["text"], "hi")
        self.assertAlmostEqual(client.ledger.spent(), 20 / 1e6)

    def test_auth_error_not_retried_and_key_redacted(self):
        with self.assertRaises(GMIError) as caught:
            self.ask(self.client([(401, b"bad sekrit")]))
        self.assertNotIn("sekrit", str(caught.exception))
        self.assertEqual(self.calls, 1)
        with self.assertRaises(GMIError) as caught:
            self.ask(self.client([(401, b"x" * 297 + b"sekrit")]))
        self.assertNotIn("sek", str(caught.exception))

    def test_extra_cannot_break_cost_bound(self):
        for extra in ({"n": 2}, {"max_completion_tokens": 9}, {"tools": []}):
            with self.assertRaises(ValueError):
                self.ask(self.client([]), extra=extra)

    def test_optional_temperature_and_token_field(self):
        sent = []
        def transport(url, body, headers, timeout):
            sent.append(json.loads(body))
            return 200, {}, json.dumps(OK).encode()
        client = GMIClient(ledger=Ledger(self.path, 1), prices=PRICES, api_key="k", transport=transport)
        self.ask(client, temperature=None, token_field="max_completion_tokens")
        self.assertNotIn("temperature", sent[0])
        self.assertNotIn("max_tokens", sent[0])
        self.assertEqual(sent[0]["max_completion_tokens"], 100)

    def test_empty_reply_is_error_but_still_charged(self):
        client = self.client([(200, {**OK, "choices": [{"message": {"content": None}, "finish_reason": "length"}]})])
        with self.assertRaises(GMIError) as caught:
            self.ask(client)
        self.assertEqual(caught.exception.details["finish_reason"], "length")
        self.assertAlmostEqual(client.ledger.spent(), 20 / 1e6)

    def test_refuses_unpriced_http_corrupt_and_bad_cap(self):
        with self.assertRaises(GMIError):
            self.ask(self.client([]), model="unknown")
        with self.assertRaises(ValueError):
            self.client([], base_url="http://example.com/v1")
        for cap in (0, -1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                Ledger(self.path, cap)
        self.path.write_text("{broken\n")
        with self.assertRaises(GMIError):
            self.ask(self.client([(200, OK)]))
        self.assertEqual(self.calls, 0)

    def test_parallel_calls_never_pass_cap(self):
        body = {**OK, "usage": None}
        client = self.client([(200, body)] * 50, cap=0.005)
        def work():
            try:
                self.ask(client)
            except GMIError:
                pass
        threads = [threading.Thread(target=work) for _ in range(20)]
        [t.start() for t in threads]; [t.join() for t in threads]
        self.assertLessEqual(client.ledger.spent(), 0.005)
        self.assertTrue(0 < self.calls < 20)

    def test_real_http_and_no_redirect(self):
        seen = []
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"])); seen.append(self.path)
                if self.path.startswith("/r"):
                    self.send_response(302); self.send_header("Location", "/v1/other"); self.end_headers(); return
                raw = json.dumps(OK).encode()
                self.send_response(200); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
            def log_message(self, *a): pass
        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        root = f"http://127.0.0.1:{server.server_port}"
        make = lambda p: GMIClient(ledger=Ledger(self.path, 1), prices=PRICES, api_key="k", base_url=root + p)
        self.assertEqual(self.ask(make("/v1"))["text"], "hi")
        with self.assertRaises(GMIError):
            self.ask(make("/r"))
        self.assertEqual(seen, ["/v1/chat/completions", "/r/chat/completions"])


if __name__ == "__main__":
    unittest.main()
