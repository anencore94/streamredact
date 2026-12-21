"""Synthetic payment controls through the installed MCP interceptor handlers."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import sys
from threading import Thread
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "examples/mcp"))
from finance import Approval, PaymentGate, research_request_hooks  # noqa: E402

APPROVED = Approval("op_abcdefgh", "payee_demo", "GBP", 1234, "v1")
CARD = "4111 1111 1111 1111"


def request(**changes):
    call = APPROVED.call()
    call["params"]["arguments"].update(changes)
    return json.dumps(call).encode()


def receipt(text="Card " + CARD):
    return {"content": [{"type": "text", "text": text}],
            "structuredContent": {**APPROVED.call()["params"]["arguments"], "status": "accepted"}}


class ResearchTests(unittest.TestCase):
    def test_research_egress_labels_and_customer_identifiers(self):
        service = research_request_hooks()
        for note in ("GB00 TEST 1234 5678 9012 34", "gb00test12345678901234",
                     "999-00-0000", "000230-3000000", "client-order-flow", {"classification": "MNPI"},
                     r'{"tag":"WALL-\u0043ROSSED"}', CARD, "PIN: 0000",
                     "Public research, last4 1234, 1234.50 GBP"):
            call = {"method": "tools/call", "params": {"name": "research.summarize",
                                                       "arguments": {"note": note}}}
            decision = service.handle("interceptor/invoke", {
                "event": "tools/call", "phase": "request",
                "name": "streamredact-check", "payload": call})
            with self.subTest(note=note):
                self.assertIs(decision["valid"], note == "Public research, last4 1234, 1234.50 GBP")

    def test_request_is_checked_after_mutations(self):
        service = research_request_hooks()
        call = {"method": "tools/call", "params": {"name": "research.summarize", "arguments": {}}}
        sent = []

        def send_after_enrichment(label):
            final = deepcopy(call)
            final["params"]["arguments"]["classification"] = label
            verdict = service.handle("interceptor/invoke", {
                "event": "tools/call", "phase": "request",
                "name": "streamredact-check", "payload": final})
            if verdict["valid"] is True:
                sent.append(final)

        send_after_enrichment("MNPI")
        send_after_enrichment("PUBLIC")
        self.assertEqual([item["params"]["arguments"] for item in sent], [{"classification": "PUBLIC"}])


class PaymentTests(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.result = receipt()
        self.gate = PaymentGate(APPROVED, self.send, cleared=lambda _: True)

    def send(self, wire):
        self.sent.append(wire)
        return self.result

    def submit(self, raw=None, revision="v1"):
        return self.gate.submit(request() if raw is None else raw, revision=revision)

    def test_approve_only_the_final_call(self):
        for raw in (request(amount_minor=1235), request(amount_minor=1234.0),
                    request(currency="EUR"), request(payee="payee_other"),
                    request(operation="op_ijklmnop"), request(approved=True),
                    request().replace(b"payments.submit", b"payments.refund"),
                    request().replace(b'"GBP"', br'"EUR","currenc\u0079":"GBP"'),
                    request() + b"{}", request() + b" " * 8192, b"\xff"):
            with self.assertRaisesRegex(PermissionError, "^Payment denied$"):
                self.submit(raw)
        with self.assertRaises(PermissionError):
            self.submit(revision="v2")
        self.assertEqual(self.sent, [])
        self.assertEqual(self.submit(), receipt("Card [REDACTED]"))
        self.assertEqual([json.loads(x) for x in self.sent], [APPROVED.call()])

    def test_independent_screening_requires_explicit_clearance(self):
        from unittest.mock import Mock

        for decision in (False, None, 1, "pending", TimeoutError()):
            check = Mock(return_value=decision)
            if isinstance(decision, Exception):
                check.side_effect = decision
            gate = PaymentGate(APPROVED, self.send, cleared=check)
            with self.assertRaises(PermissionError):
                gate.submit(request(), revision="v1")
            check.assert_called_once_with(APPROVED)
        self.assertFalse(self.sent)

    def test_malformed_or_contradictory_validator_never_dispatches(self):
        success = {"interceptor": "streamredact-check", "type": "validation", "phase": "request"}
        for extra in ({}, {"valid": 1}, {"valid": True, "severity": "error"},
                      {"valid": True, "phase": "response"}, {"valid": True, "type": "mutation"},
                      {"valid": True, "messages": [{"severity": "error", "message": "blocked"}]}):
            with patch.object(self.gate._hooks, "handle", return_value={**success, **extra}):
                with self.assertRaises(PermissionError):
                    self.submit()
        self.assertFalse(self.sent)

    def test_amount_limits_and_boolean_confusion(self):
        for amount in (0, -1, 100001, True, 12.5):
            with self.assertRaises(ValueError):
                PaymentGate(Approval("op_abcdefgh", "payee_demo", "GBP", amount, "v1"), self.send, cleared=lambda _: True)
        gate = PaymentGate(Approval("op_abcdefgh", "payee_demo", "GBP", 1, "v1"), self.send, cleared=lambda _: True)
        with self.assertRaises(PermissionError):
            gate.submit(request(amount_minor=True), revision="v1")
        self.assertFalse(self.sent)

    def test_validator_is_read_only_and_checks_decoded_fields(self):
        for extra in ({"cvv2": "123"}, {"PIN": 1234}, {"track2": "x"}, {"otp": 123456},
                      {"memo": CARD}, {"memo": 4111111111111111},
                      {"memo": r'{"c\u0076c":"123"}'}, {"memo": {"4111111111111111": 1}}):
            call = json.loads(request(**extra))
            before = deepcopy(call)
            verdict = self.gate._invoke("streamredact-check", "request", "validation", call)
            self.assertEqual(call, before)
            self.assertIs(verdict["valid"], False)
            self.assertEqual(verdict["severity"], "error")
            self.assertNotIn(CARD, str(verdict))

    def test_mutator_masks_all_copies_and_preserves_receipt(self):
        value = receipt()
        value["_meta"] = {"card": CARD}
        value["structuredContent"]["copy"] = CARD
        original = deepcopy(value)
        result = self.gate._invoke("streamredact-mask", "response", "mutation", value)
        self.assertTrue(result["modified"])
        self.assertEqual(value, original)
        self.assertEqual(str(result["payload"]).count("[REDACTED]"), 3)
        self.assertNotIn(CARD, str(result))
        self.assertEqual(result["payload"]["structuredContent"]["amount_minor"], 1234)
        value["content"] = [{"type": "text", "text": x} for x in ("41111111", "11111111")]
        with self.assertRaises(PermissionError):
            self.gate._invoke("streamredact-mask", "response", "mutation", value)
        self.assertEqual(value["structuredContent"]["copy"], CARD)

    def test_reject_before_response_mutation(self):
        for change in ({"isError": True}, {"_meta": {"pin": 1234}},
                       {"structuredContent": {"amount_minor": 0}},
                       {"content": [{"type": "image", "data": "MTIz"}]},
                       {"content": [{"type": "text", "text": "CVV 123"}]}):
            self.result = {**receipt(), **change}
            gate = PaymentGate(APPROVED, self.send, cleared=lambda _: True)
            with patch.object(gate._hooks.tools, "mask_result") as mask:
                with self.assertRaisesRegex(PermissionError, "Reconcile"):
                    gate.submit(request(), revision="v1")
                mask.assert_not_called()
            self.assertEqual(gate.events[-1]["outcome"], "reconcile")

    def test_no_raw_fallback_or_changed_payment_terms(self):
        for output in (receipt(), receipt("Card 4111111111111111"), receipt("Accepted"),
                       {**receipt("Card [REDACTED]"), "structuredContent": {"status": "failed"}}):
            gate = PaymentGate(APPROVED, self.send, cleared=lambda _: True)
            with patch.object(gate._hooks.tools, "mask_result", return_value=output):
                with self.assertRaises(PermissionError):
                    gate.submit(request(), revision="v1")
        self.assertEqual(len(self.sent), 4)

    def test_lost_response_never_replays_or_logs_values(self):
        def timeout(data):
            self.sent.append(data)
            raise TimeoutError(CARD)

        gate = PaymentGate(APPROVED, timeout, cleared=lambda _: True)
        for reason in ("Reconcile", "denied"):
            with self.assertRaisesRegex(PermissionError, reason) as error:
                gate.submit(request(), revision="v1")
            self.assertNotIn(CARD, str(error.exception))
        self.assertEqual(len(self.sent), 1)
        self.assertEqual([e["outcome"] for e in gate.events], ["dispatch", "reconcile", "denied"])
        for event in gate.events:
            self.assertEqual(set(event), {"operation", "policy", "revision", "outcome"})
            self.assertNotIn(CARD, str(event))

    def test_concurrent_single_use_and_clean_receipt(self):
        self.result = receipt("Accepted")

        def attempt(_):
            try:
                return self.submit()
            except PermissionError:
                return None

        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(attempt, range(16)))
        self.assertEqual([r for r in results if r], [self.result])
        self.assertEqual(len(self.sent), 1)

    def test_loopback_denial_zero_bytes_and_allowed_once(self):
        bodies = []
        connections = []

        class Endpoint(BaseHTTPRequestHandler):
            def setup(self):
                super().setup()
                connections.append(True)

            def do_POST(self):
                bodies.append(self.rfile.read(int(self.headers["Content-Length"])))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(receipt()).encode())

            def log_message(self, *args):
                pass

        with HTTPServer(("127.0.0.1", 0), Endpoint) as server:
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
            thread.start()

            def dispatch(wire):
                client = HTTPConnection(*server.server_address, timeout=3)
                try:
                    client.request("POST", "/", wire)
                    return json.loads(client.getresponse().read())
                finally:
                    client.close()

            try:
                gate = PaymentGate(APPROVED, dispatch, cleared=lambda _: True)
                for extra in ({"cvv": "123"}, {"pin": "1234"}, {"track1": "x"},
                              {"card": CARD}, {"memo": {"encoded": "MTIz"}},
                              {"amount_minor": 99999}, {"payee": "payee_other"},
                              {"currency": "EUR"}, {"operation": "op_ijklmnop"}):
                    with self.assertRaisesRegex(PermissionError, "^Payment denied$"):
                        gate.submit(request(**extra), revision="v1")
                self.assertEqual((len(connections), len(bodies), sum(map(len, bodies))), (0, 0, 0))
                self.assertEqual(gate.submit(request(), revision="v1"), receipt("Card [REDACTED]"))
                self.assertEqual(len(connections), 1)
                self.assertEqual([json.loads(b) for b in bodies], [APPROVED.call()])
            finally:
                server.shutdown()
                thread.join()

    def test_timeout_at_each_hook(self):
        for phase in ("request", "response"):
            gate = PaymentGate(APPROVED, self.send, cleared=lambda _: True)
            handle = gate._hooks.handle

            def invoke(method, params):
                if params["phase"] == phase:
                    raise TimeoutError
                return handle(method, params)

            with patch.object(gate._hooks, "handle", invoke), self.assertRaises(PermissionError):
                gate.submit(request(), revision="v1")
            self.assertEqual(len(self.sent), int(phase == "response"))


if __name__ == "__main__":
    unittest.main()
