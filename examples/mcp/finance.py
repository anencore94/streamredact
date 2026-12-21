"""Synthetic one-payment host. Approvals and the destination come from trusted code."""
from dataclasses import dataclass
import json
import re
from threading import Lock

from streamredact_adapter.agent import _load_json
from streamredact_adapter.interceptors import Interceptors

# Conservative display policy. False positives are preferable to partial PANs.
PAN = r"[0-9](?:[ -]?[0-9]){12,18}"
CREDENTIAL = r"\b(?:cvv2?|cvc2?|cid|pin|otp|track[12]?|card_verification_code)\b"


@dataclass(frozen=True)
class Approval:
    operation: str
    payee: str
    currency: str
    amount_minor: int
    tool_revision: str

    def call(self):
        if not (re.fullmatch(r"op_[a-z]{8}", self.operation)
                and re.fullmatch(r"payee_[a-z]{4,16}", self.payee)
                and self.currency in ("GBP", "EUR")
                and type(self.amount_minor) is int and 0 < self.amount_minor <= 100_000
                and re.fullmatch(r"v[0-9]{1,4}", self.tool_revision)):
            raise ValueError("Invalid approval")
        return {"method": "tools/call", "params": {"name": "payments.submit", "arguments": {
            "operation": self.operation, "payee": self.payee, "currency": self.currency,
            "amount_minor": self.amount_minor}}}


class PaymentGate:
    """One instance per trusted approval. Only the host can supply send and revision."""

    def __init__(self, approval, send, *, cleared):
        approval.call()
        self._approval = approval
        self._send = send
        self._cleared = cleared
        self._hooks = Interceptors([PAN, CREDENTIAL], join_text_blocks=True)
        self._lock = Lock()
        self._used = False
        self.events = []

    def _event(self, outcome):
        self.events.append({"operation": self._approval.operation, "policy": "payment-v1",
                            "revision": self._approval.tool_revision, "outcome": outcome})

    def _invoke(self, name, phase, kind, payload):
        result = self._hooks.handle("interceptor/invoke", {
            "event": "tools/call", "name": name, "phase": phase, "payload": payload})
        if (result["interceptor"], result["phase"], result["type"]) != (name, phase, kind):
            raise ValueError
        return result

    def submit(self, raw, *, revision):
        # Parse the final request once. No coercion, defaults or later rewrites.
        try:
            if type(raw) is not bytes or len(raw) > 8192:
                raise ValueError
            call = _load_json(raw.decode("utf-8"))
            decision = self._invoke("streamredact-check", "request", "validation", call)
            messages = decision.get("messages", [])
            if (decision["valid"] is not True or decision.get("severity", "info") not in ("info", "warn")
                    or not isinstance(messages, list)
                    or any(m["severity"] not in ("info", "warn") for m in messages)):
                raise ValueError
            if (revision != self._approval.tool_revision or call != self._approval.call()
                    or type(call["params"]["arguments"]["amount_minor"]) is not int):
                raise ValueError
            # Only the host can supply a current screening decision for these terms.
            if self._cleared(self._approval) is not True:
                raise ValueError
            wire = json.dumps(call, allow_nan=False, separators=(",", ":")).encode()
            with self._lock:
                if self._used:
                    raise ValueError
                self._used = True
        except Exception:
            self._event("denied")
            raise PermissionError("Payment denied") from None

        self._event("dispatch")
        try:
            result = self._send(wire)
            clean = self._receipt(result)
        except Exception:
            # A timeout or invalid reply cannot establish whether money moved.
            self._event("reconcile")
            raise PermissionError("Payment outcome withheld. Reconcile before retry") from None
        self._event("released")
        return clean

    def _receipt(self, result):
        # Receiving boundary. Reject unexpected channels before any mutation.
        expected = {**self._approval.call()["params"]["arguments"], "status": "accepted"}
        if (type(result) is not dict or set(result) != {"content", "structuredContent"}
                or result["structuredContent"] != expected
                or type(result["structuredContent"]["amount_minor"]) is not int):
            raise ValueError
        blocks = result["content"]
        if (type(blocks) is not list or len(blocks) != 1 or type(blocks[0]) is not dict
                or set(blocks[0]) != {"type", "text"} or blocks[0]["type"] != "text"):
            raise ValueError
        text = blocks[0]["text"]
        if type(text) is not str or not (text == "Accepted" or re.fullmatch("Card " + PAN, text)):
            raise ValueError
        change = self._invoke("streamredact-mask", "response", "mutation", result)
        # Verify exactly what will be released, including unchanged financial terms.
        masked = text != "Accepted"
        receipt = {"content": [{"type": "text", "text": "Card [REDACTED]" if masked else text}],
                   "structuredContent": expected}
        if (change["modified"] is not masked or change["payload"] != receipt
                or type(change["payload"]["structuredContent"]["amount_minor"]) is not int):
            raise ValueError
        return receipt


def research_request_hooks():
    """Request validation only. Labels indicate that the whole document is restricted."""
    return Interceptors([
        PAN, CREDENTIAL,
        r"\bGB[0-9]{2} ?[A-Z]{4}(?: ?[0-9]{4}){3} ?[0-9]{2}\b",
        r"\b[0-9]{3}-[0-9]{2}-[0-9]{4}\b",
        r"\b(?:MNPI|WALL-CROSSED|CLIENT-ORDER-FLOW)\b",
    ])
