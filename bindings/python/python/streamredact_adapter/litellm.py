"""Pre-call policy enforcement for text and opt-in agent transcripts."""

from pathlib import Path

import yaml
from litellm.exceptions import GuardrailRaisedException
from litellm.integrations.custom_guardrail import CustomGuardrail
from streamredact_native import Scanner

from ._chat_policy import (
    SCANNER as SCANNER,
    UNSUPPORTED_FIELDS as UNSUPPORTED_FIELDS,
    inspect_messages,
)
from .agent import AgentPolicy, _call_fields, _decoded_result_fields, _identifier, _json_fields, _result_fields
from .rules import _compile_rules


def load_litellm_scanner(path, *, guardrail_name="streamredact") -> Scanner | AgentPolicy:
    """Compile a named, default-on pre-call policy from a single LiteLLM YAML file.

    Each load takes a snapshot. Use literal rules in the selected guardrail and
    reload both the gateway and the proxy when the policy changes.
    """
    try:
        with Path(path).open(encoding="utf-8") as stream:
            config = yaml.safe_load(stream)
    except yaml.YAMLError:
        # YAML diagnostics can include unrelated lines from a provider config.
        raise ValueError("invalid LiteLLM YAML") from None
    if not isinstance(config, dict) or not isinstance(config.get("guardrails"), list):
        raise ValueError("expected a LiteLLM config with a guardrails list")
    if config.get("include"):
        raise ValueError("load_litellm_scanner requires a single, resolved YAML file")
    matches = [entry for entry in config["guardrails"]
               if isinstance(entry, dict) and entry.get("guardrail_name") == guardrail_name]
    if len(matches) != 1:
        raise ValueError(f"expected exactly one guardrail named {guardrail_name!r}")
    params = matches[0].get("litellm_params")
    if not isinstance(params, dict) or params.get("guardrail") != "streamredact_adapter.litellm.StreamRedact":
        raise ValueError("expected a streamredact_adapter.litellm.StreamRedact guardrail")
    mode = params.get("mode")
    pre_call = mode == "pre_call" or (isinstance(mode, list) and "pre_call" in mode)
    if not pre_call or params.get("default_on") is not True:
        raise ValueError("the selected guardrail must enable pre_call and set default_on to true")
    patterns = params.get("dlp_patterns")
    proximity = params.get("dlp_proximity")
    presets = params.get("dlp_presets")
    if presets is not None and (
        not isinstance(presets, list)
        or any(not isinstance(p, str) or p.startswith("os.environ/") for p in presets)
    ):
        raise ValueError("dlp_presets must be a list of literal preset names")
    # LiteLLM can resolve settings through a secret manager at startup. An
    # independently started ingress can share the exact policy only from literals.
    if patterns is not None and (
        not isinstance(patterns, list)
        or any(not isinstance(p, str) or p.startswith("os.environ/") for p in patterns)
    ):
        raise ValueError("dlp_patterns must be a list of literal patterns")
    if proximity is not None and (
        not isinstance(proximity, list)
        or any(not isinstance(row, list) or len(row) != 3
               or any(not isinstance(word, str) or word.startswith("os.environ/") for word in row[:2])
               or type(row[2]) is not int for row in proximity)
    ):
        raise ValueError("dlp_proximity must be a list of [literal word, literal word, integer gap]")
    return _compile_rules(params)


class StreamRedact(CustomGuardrail):
    def __init__(self, **kwargs):
        policy = {name: kwargs.pop(name) for name in list(kwargs) if name.startswith("dlp_")}
        super().__init__(**kwargs)
        self.scanner = _compile_rules(policy)

    def inspect(self, data):
        if isinstance(self.scanner, AgentPolicy):
            return self.scanner.inspect(data)
        return inspect_messages(data, self.scanner)

    async def async_pre_call_hook(self, user_api_key_dict, cache, data, call_type):
        try:
            if call_type != "acompletion":
                raise ValueError("only Chat Completions is supported")
            blocked = self.inspect(data)
        except (ValueError, UnicodeError) as exc:
            raise GuardrailRaisedException(
                guardrail_name=self.guardrail_name, message="Unsupported DLP input"
            ) from exc
        if blocked:
            raise GuardrailRaisedException(
                guardrail_name=self.guardrail_name, message="Request matched DLP policy", blocked_content=True
            )
        return data


class StreamRedactGuardrail(CustomGuardrail):
    """Block or mask matches on every route LiteLLM translates for guardrails.

    LiteLLM extracts request and response text from Chat Completions,
    Anthropic Messages, Responses and streamed replies, then calls
    ``apply_guardrail``. Use ``StreamRedact`` instead when a Chat agent transcript
    must be rejected for unsupported fields or checked across turns.

    Settings: ``dlp_presets``, ``dlp_patterns``, ``dlp_proximity``, ``dlp_luhn``,
    ``dlp_code_files`` and ``dlp_code_width``, or ``dlp_policy_file`` alone.
    ``dlp_action`` is ``"block"`` (default) or ``"mask"``. Masking replaces each
    request match with ``[REDACTED:<rule>]``. Responses, code references and
    tool-call arguments are always blocked: LiteLLM drops rewrites of a
    streamed reply, so masking a response could release the original text.

    Streams are withheld until the end-of-stream verdict by default
    (``streaming_buffer_until_moderated``). A guardrail that released chunks
    first would send a value split across chunks before it could judge it.
    """

    streaming_buffer_until_moderated = True
    streaming_hold_tool_calls = True

    @property
    def scan_tool_calls_as_text(self):
        # LiteLLM 1.113.0 assigns None after initialization for an unset
        # scope. Preserve the default even for histories without user text.
        return getattr(self, "_scan_tool_calls", True)

    @scan_tool_calls_as_text.setter
    def scan_tool_calls_as_text(self, value):
        self._scan_tool_calls = True if value is None else value

    def supports_scan_tool_calls_as_text(self):
        return True

    def __init__(self, **kwargs):
        from .findings import unified_rules

        settings = {name: kwargs.pop(name) for name in list(kwargs) if name.startswith("dlp_")}
        super().__init__(**kwargs)
        self.rules, self.action, self.join_results = unified_rules(settings)

    @classmethod
    def get_supported_event_hooks(cls):
        from litellm.types.guardrails import GuardrailEventHooks

        return [GuardrailEventHooks.pre_call, GuardrailEventHooks.during_call, GuardrailEventHooks.post_call]

    def _deny(self, input_type, rule):
        side = "Request" if input_type == "request" else "Response"
        raise GuardrailRaisedException(
            guardrail_name=self.guardrail_name, message=f"{side} matched DLP policy ({rule})",
            blocked_content=True,
        )

    async def apply_guardrail(self, inputs, request_data, input_type, logging_obj=None):
        if input_type == "request" and (self.join_results or isinstance(request_data, dict)):
            # Use original item boundaries, never the flattened list of extracted text.
            try:
                rule = _result_rule(self.rules, request_data, self.join_results)
                if rule is not None:
                    self._deny(input_type, rule)
            except (TypeError, ValueError):
                raise GuardrailRaisedException(guardrail_name=self.guardrail_name,
                                              message="Unsupported DLP tool result") from None
        texts = inputs.get("texts") or []
        out = []
        for text in texts:
            if not isinstance(text, str):
                raise GuardrailRaisedException(guardrail_name=self.guardrail_name, message="Unsupported DLP input")
            if self.action == "mask" and input_type == "request":
                masked, blocked = self.rules.mask_for_gateway(text)
                if blocked is not None:
                    self._deny(input_type, blocked)
                out.append(masked)
                continue
            hit = self.rules.first(text.encode("utf-8", errors="surrogatepass"))
            if hit is not None:
                self._deny(input_type, hit[0])
            out.append(text)
        for function in _functions(inputs, request_data, input_type):
            try:
                rule = _function_rule(self.rules, function)
            except (ValueError, TypeError, RecursionError):
                raise GuardrailRaisedException(guardrail_name=self.guardrail_name,
                                              message="Unsupported DLP tool call") from None
            if rule is not None:
                self._deny(input_type, rule)
        if texts:
            inputs["texts"] = out
        return inputs


def _functions(inputs, request_data, input_type):
    # Some Responses configurations expose history as raw input items only.
    # Always inspect those calls, even when extracted text is present.
    if input_type == "request" and isinstance(request_data, dict):
        items = request_data.get("input")
        if isinstance(items, list):
            for item in items:
                if _field(item, "type") == "function_call":
                    yield item
    for call in inputs.get("tool_calls") or []:
        yield _field(call, "function")


def _function_rule(rules, function):
    name = _field(function, "name")
    arguments = _field(function, "arguments")
    if rules.code is None and type(name) is str and type(arguments) is str:
        hits = rules.scanner._tool_rules(_identifier(name), arguments)
        if hits is not None:
            return rules.names[hits[0]] if hits else None
    for part in _function_fields(name, arguments):
        hit = rules.first(part.encode("utf-8"))
        if hit is not None:
            return hit[0]
    return None


def _function_fields(name, arguments):
    """Use the same raw and decoded JSON semantics as the agent hook."""
    if isinstance(arguments, dict):
        yield _identifier(name)
        yield from _json_fields(arguments)
    else:
        yield from _call_fields(name, arguments)


def _field(value, name):
    if isinstance(value, dict):
        return value.get(name)
    return getattr(value, name, None)


def _tool_text(value):
    if isinstance(value, str):
        return value
    if not isinstance(value, list) or not value:
        raise ValueError
    chunks = []
    for part in value:
        if (_field(part, "type") not in ("text", "input_text")
                or not isinstance(_field(part, "text"), str)):
            raise ValueError
        chunks.append(_field(part, "text"))
    return "".join(chunks)


def _runs(items, key, kind, payload):
    run = []
    for item in items:
        if _field(item, key) == kind:
            value = _field(item, payload)
            text = _tool_text(value)
            if isinstance(value, list) and len(value) > 1:
                yield text
            run.append(text)
        else:
            if len(run) > 1:
                yield "".join(run)
            run.clear()
    if len(run) > 1:
        yield "".join(run)


def _result_sources(data):
    if not isinstance(data, dict):
        raise ValueError
    items = data.get("input")
    if isinstance(items, list):
        yield items, "type", "function_call_output", "output"
    messages = data.get("messages")
    if isinstance(messages, list):
        yield messages, "role", "tool", "content"
        for message in messages:
            blocks = _field(message, "content")
            if _field(message, "role") == "user" and isinstance(blocks, list):
                yield blocks, "type", "tool_result", "content"


def _result_rule(rules, data, join):
    """Check decoded tool fields and optional original-boundary concatenations."""
    for source in _result_sources(data):
        items, key, kind, payload = source
        for item in items:
            if _field(item, key) != kind:
                continue
            value = _field(item, payload)
            parts = value if isinstance(value, list) else [value]
            for part in parts:
                text = part if isinstance(part, str) else _field(part, "text")
                if isinstance(text, str):
                    # The regular text path handles the raw field. A decoded
                    # match must deny because rewriting it could change JSON.
                    if rules.code is None and type(text) is str and text.startswith(("{", "[", '"')):
                        hits = rules.scanner._result_rules(text)
                        if hits is not None:
                            if hits:
                                return rules.names[hits[0]]
                            continue
                    for field in _decoded_result_fields(text):
                        hit = rules.first(field.encode("utf-8"))
                        if hit is not None:
                            return hit[0]
        if join:
            for group in _runs(*source):
                for field in _result_fields(group):
                    hit = rules.first(field.encode("utf-8"))
                    if hit is not None:
                        return hit[0]
    return None
