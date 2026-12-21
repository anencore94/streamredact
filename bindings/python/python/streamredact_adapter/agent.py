"""Inspect a coding agent's function calls, tool results and Chat Completions history."""

import json
from contextvars import ContextVar
import math

from streamredact_native import Scanner, normalize_for_match
from streamredact_native.streamredact_native import _tool_string_fields

from ._chat_policy import UNSUPPORTED_FIELDS
from .sessions import SignalPolicy

_UNSUPPORTED = (set(UNSUPPORTED_FIELDS) - {"tools", "tool_choice"}) | {
    "attachments", "files", "images", "image_url", "audio", "input_audio",
}
_TEXT_FIELDS = {"role", "content", "name"}
_MESSAGE_FIELDS = {
    "system": _TEXT_FIELDS,
    "developer": _TEXT_FIELDS,
    "user": _TEXT_FIELDS,
    "assistant": _TEXT_FIELDS | {"tool_calls"},
    "tool": _TEXT_FIELDS | {"tool_call_id"},
}
_MAX_DEPTH = 32
_audit_context = ContextVar("streamredact_request", default=None)


def _record_hit(kind, hit):
    context = _audit_context.get()
    if context is not None:
        context["rule_id"] = f"{kind}/{hit[0]}"
    return True


class _UnsupportedInput(ValueError):
    """The caller must reject this payload at either agent boundary."""


class _InvalidSyntax(_UnsupportedInput):
    """Distinguish ordinary tool output from JSON with ambiguous contents."""


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise _UnsupportedInput("duplicate JSON key")
    return obj


def _finite_float(token):
    number = float(token)
    if not math.isfinite(number):
        raise _UnsupportedInput("non-finite JSON number")
    return number


def _load_json(text):
    try:
        return json.loads(text, object_pairs_hook=_unique_object, parse_float=_finite_float,
                          parse_constant=_finite_float)
    except json.JSONDecodeError:
        raise _InvalidSyntax("malformed JSON") from None
    except (ValueError, RecursionError):
        raise _UnsupportedInput("unsupported JSON value") from None


def _json_fields(value, depth=0):
    """Yield each key, string and decoded number as a separate field."""
    if depth > _MAX_DEPTH:
        raise _UnsupportedInput("JSON nesting limit exceeded")
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, child in value.items():
            if not isinstance(key, str):
                raise _UnsupportedInput("expected string JSON keys")
            yield key
            yield from _json_fields(child, depth + 1)
    elif isinstance(value, list):
        for child in value:
            yield from _json_fields(child, depth + 1)
    elif type(value) in (int, float):
        if isinstance(value, float) and not math.isfinite(value):
            raise _UnsupportedInput("non-finite JSON number")
        yield str(value)
    elif value is not None and not isinstance(value, bool):
        raise _UnsupportedInput("unsupported JSON value")


def _identifier(value):
    if not isinstance(value, str) or not value.strip():
        raise _UnsupportedInput("expected a name or call identifier")
    return value


def _call_fields(name, arguments):
    yield _identifier(name)
    if not isinstance(arguments, str):
        raise _UnsupportedInput("expected JSON text for function arguments")
    if type(arguments) is str:
        try:
            fields = _tool_string_fields(arguments)
        except UnicodeEncodeError:
            # The reference decoder determines validation and first-hit ordering.
            fields = None
        if fields is not None:
            yield arguments
            yield from fields
            return
    decoded = _load_json(arguments)
    if not isinstance(decoded, dict):
        raise _UnsupportedInput("expected a JSON object for function arguments")
    yield arguments
    yield from _json_fields(decoded)


def _result_fields(content):
    if not isinstance(content, str):
        raise _UnsupportedInput("expected text tool output")
    yield content
    yield from _decoded_result_fields(content)


def _decoded_result_fields(content):
    # Source files and compiler output can also begin with brackets or quotes.
    if content.lstrip().startswith(("{", "[", '"')):
        try:
            decoded = _load_json(content)
        except _InvalidSyntax:
            return
        yield from _json_fields(decoded)


def _function(entry, *, call=False):
    fields = {"type", "function", "id"} if call else {"type", "function"}
    if not isinstance(entry, dict) or set(entry) != fields or entry["type"] != "function":
        raise _UnsupportedInput("expected a function tool")
    function = entry["function"]
    if not isinstance(function, dict):
        raise _UnsupportedInput("expected a function object")
    _identifier(function.get("name"))
    return function


def _tool_fields(data):
    tools = data.get("tools")
    if tools is not None:
        if not isinstance(tools, list):
            raise _UnsupportedInput("expected a list of tools")
        for tool in tools:
            function = _function(tool)
            if set(function) - {"name", "description", "parameters", "strict"}:
                raise _UnsupportedInput("unsupported function definition")
            if "description" in function and not isinstance(function["description"], str):
                raise _UnsupportedInput("expected a text function description")
            if "parameters" in function and not isinstance(function["parameters"], dict):
                raise _UnsupportedInput("expected an object for function parameters")
            if "strict" in function and not isinstance(function["strict"], bool):
                raise _UnsupportedInput("expected a boolean strict setting")
            yield from _json_fields(tool)
    choice = data.get("tool_choice")
    if choice is not None:
        if choice not in ("none", "auto", "required") and set(_function(choice)) != {"name"}:
            raise _UnsupportedInput("unsupported tool choice")
        yield from _json_fields(choice)


def _message_fields(message):
    if not isinstance(message, dict):
        raise _UnsupportedInput("expected a message object")
    role = message.get("role")
    if not isinstance(role, str) or role not in _MESSAGE_FIELDS or set(message) - _MESSAGE_FIELDS[role]:
        raise _UnsupportedInput("unsupported message shape")
    if "name" in message:
        yield _identifier(message["name"])
    content = message.get("content")
    if role == "tool":
        yield _identifier(message.get("tool_call_id"))
        yield from _result_fields(content)
        return
    if "tool_calls" in message:
        calls = message["tool_calls"]
        if not isinstance(calls, list) or not calls:
            raise _UnsupportedInput("expected a non-empty list of tool calls")
        for call in calls:
            function = _function(call, call=True)
            if set(function) != {"name", "arguments"}:
                raise _UnsupportedInput("unsupported function call")
            yield _identifier(call["id"])
            yield from _call_fields(function["name"], function["arguments"])
        if content is None:
            return
    if role == "user" and isinstance(content, list) and content:
        parts = []
        for block in content:
            if (not isinstance(block, dict) or set(block) != {"type", "text"}
                    or block["type"] != "text" or not isinstance(block["text"], str)):
                raise _UnsupportedInput("expected only plain text parts")
            parts.append(block["text"])
            yield block["text"]
        if len(parts) > 1:
            yield "".join(parts)
        return
    if not isinstance(content, str):
        raise _UnsupportedInput("expected message text")
    yield content


class AgentPolicy:
    """Check outbound agent fields locally. True blocks, False allows, ValueError rejects unsupported input."""

    def __init__(self, scanner, *, code_index=None, normalize=False, cross_turn=False,
                 rename_index=None, signal_policy=None, join_tool_results=False):
        if type(normalize) is not bool:
            raise ValueError("normalize must be a boolean")
        if type(cross_turn) is not bool:
            raise ValueError("cross_turn must be a boolean")
        if signal_policy is not None and (not cross_turn or not isinstance(signal_policy, SignalPolicy)):
            raise ValueError("a transcript signal policy requires cross_turn=True")
        if type(join_tool_results) is not bool:
            raise ValueError("join_tool_results must be a boolean")
        self.join_tool_results = join_tool_results
        self.signal_policy = signal_policy
        self.rename_index = rename_index
        self.cross_turn = cross_turn
        self.normalize = normalize
        self.scanner = scanner
        self.code_index = code_index

    def _matches(self, fields):
        for text in fields:
            try:
                chunks = [text.encode("utf-8")]
            except UnicodeEncodeError:
                raise _UnsupportedInput("invalid Unicode text") from None
            if (hit := self.scanner.scan_chunks(chunks)) is not None:
                return _record_hit("rule", hit)
            if self.normalize:
                view = normalize_for_match(text)
                if view != text and (hit := self.scanner.scan_chunks([view.encode()])) is not None:
                    return _record_hit("rule", hit)
            if self.code_index is not None and (hit := self.code_index.scan_chunks(chunks)) is not None:
                return _record_hit("source", hit)
            if self.rename_index is not None and (hit := self.rename_index.scan_chunks(chunks)) is not None:
                return _record_hit("rename", hit)
        return False

    def _adjacent_results(self, values):
        """Only called after validating every individual field in this request."""
        parts = []
        for value in values:
            if value is None:
                if len(parts) > 1 and self.inspect_tool_result("".join(parts)):
                    return True
                parts.clear()
            elif isinstance(value, str):
                parts.append(value)
            else:
                parts.append("".join(item["text"] for item in value))
        return len(parts) > 1 and self.inspect_tool_result("".join(parts))

    def inspect_tool_call(self, name: str, arguments: str) -> bool:
        """Inspect the function name and raw and decoded JSON arguments before dispatch."""
        return self._matches(_call_fields(name, arguments))

    def inspect_tool_result(self, content: str) -> bool:
        """Inspect a tool's text output before adding it to model context."""
        # Preserve raw-first audit order and the per-field transforms used
        # by normalization and source policies. None requests the full decoder.
        if (type(self) is AgentPolicy and type(self.scanner) is Scanner
                and not self.normalize and self.code_index is None and self.rename_index is None
                and type(content) is str):
            try:
                hits = self.scanner._result_rules(content, include_raw=True)
            except UnicodeEncodeError:
                raise _UnsupportedInput("invalid Unicode text") from None
            if hits is not None:
                return bool(hits) and _record_hit("rule", hits)
        return self._matches(_result_fields(content))

    def inspect(self, data: dict) -> bool:
        """Inspect Chat Completions messages, function definitions and tool selection."""
        if not isinstance(data, dict) or any(data.get(key) is not None for key in _UNSUPPORTED):
            raise _UnsupportedInput("unsupported request field")
        messages = data.get("messages")
        if not isinstance(messages, list) or not messages:
            raise _UnsupportedInput("expected chat messages")
        if self._matches(_tool_fields(data)):
            return True
        if any(self._matches(_message_fields(message)) for message in messages):
            return True
        if self.join_tool_results and self._adjacent_results(
                m["content"] if m["role"] == "tool" else None for m in messages):
            return True
        if not self.cross_turn:
            return False
        # Only the submitted transcript is trusted here. Never key shared
        # history on a header, model alias or caller-supplied session string.
        history = self.scanner.turn_scan()
        signals = ()
        comparison = [] if self.normalize or self.code_index is not None or self.rename_index is not None else None
        for message in messages:
            if message["role"] not in ("user", "tool"):
                continue
            text = message["content"]
            if isinstance(text, list):
                text = "".join(block["text"] for block in text)
            data = text.encode()
            if history.inspect(data):
                return True
            if self.signal_policy is not None:
                denied, signals = self.signal_policy.propose(signals, data)
                if denied:
                    return True
            if comparison is not None:
                comparison.append(text)
        return bool(comparison and len(comparison) > 1 and self._matches(["".join(comparison)]))
