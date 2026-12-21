"""Consume Anthropic SDK Messages streams before selecting a client tool."""
import math

from streamredact_native.streamredact_native import _tool_scalar_object

from .agent import _load_json


class MessageNotCompleted(RuntimeError):
    """The stream did not deliver an unambiguous terminal tool turn."""


def _same(left, right, depth=0):
    # Python equality alone equates True with 1 and 1 with 1.0.
    if depth > 32 or type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(
            _same(value, right[key], depth + 1) for key, value in left.items()
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(_same(a, b, depth + 1) for a, b in zip(left, right))
    if isinstance(left, float) and left == right == 0:
        return math.copysign(1, left) == math.copysign(1, right)
    return left == right


def _identity(block):
    caller = getattr(block, "caller", None)
    if (getattr(block, "toolset_name", None) is not None
            or (caller is not None and caller.type != "direct")):
        raise ValueError
    return block.id, block.name


class _Turn:
    def __init__(self):
        self.message_id = None
        self.blocks = []
        self.active = None
        self.stopped = False
        self.final = None

    def advance(self, event):
        try:
            # The SDK emits both the raw delta and a derived snapshot.
            # Only a live tool block can take this path. Keep final and
            # out-of-order events on the strict state machine.
            kind = event.type
            if self.active == "tool_use":
                if kind == "input_json":
                    return
                if kind == "content_block_delta":
                    if event.index != len(self.blocks) or event.delta.type != "input_json_delta":
                        raise ValueError
                    self.parts.append(event.delta.partial_json)
                    return
            self._accept(event, kind)
        except (AttributeError, TypeError, ValueError, RecursionError):
            raise MessageNotCompleted("Invalid Messages tool stream") from None

    def _accept(self, event, kind):
        if self.final is not None:
            raise ValueError
        if self.message_id is None:
            if kind != "message_start" or not event.message.id:
                raise ValueError
            self.message_id = event.message.id
        elif kind == "message_stop":
            message = event.message
            if (not self.stopped or message.id != self.message_id or message.type != "message"
                    or message.role != "assistant" or message.stop_reason != "tool_use"
                    or len(message.content) != len(self.blocks)):
                raise ValueError
            for block, (tag, data) in zip(message.content, self.blocks):
                if block.type != tag:
                    raise ValueError
                if tag == "tool_use":
                    key, name, args = data
                    if _identity(block) != (key, name) or not _same(args, block.input):
                        raise ValueError
            if not any(tag == "tool_use" for tag, _ in self.blocks):
                raise ValueError
            self.final = message
        elif self.stopped:
            raise ValueError
        elif kind == "message_delta":
            if self.active is not None or event.delta.stop_reason != "tool_use":
                raise ValueError
            self.stopped = True
        elif kind == "content_block_start":
            if self.active is not None or event.index != len(self.blocks):
                raise ValueError
            block = event.content_block
            self.active = block.type
            if block.type == "tool_use":
                if block.input != {}:
                    raise ValueError
                self.identity = _identity(block)
                self.parts = []
        elif self.active is None:
            raise ValueError
        elif kind in ("content_block_delta", "content_block_stop"):
            if event.index != len(self.blocks):
                raise ValueError
            if kind == "content_block_delta":
                return
            data = None
            if self.active == "tool_use":
                # The SDK's partial JSON snapshots may hide duplicates or a
                # truncated suffix. Decode the raw deltas once at block end.
                raw = "".join(self.parts)
                self.parts.clear()
                args = _tool_scalar_object(raw) if raw and raw.isascii() else None
                if args is None:
                    args = _load_json(raw) if raw else {}
                if type(args) is not dict:
                    raise ValueError
                data = (*self.identity, args)
            self.blocks.append((self.active, data))
            self.active = None
        elif kind not in ("input_json", "text", "thinking", "signature", "citation"):
            raise ValueError

    def finish(self):
        if self.final is None:
            raise MessageNotCompleted("Missing Messages tool completion")
        return self.final


def completed_tool_message(events):
    """Consume an entire SDK messages.stream() iterator owned by the caller."""
    turn = _Turn()
    for event in events:
        turn.advance(event)
    return turn.finish()


async def completed_tool_message_async(events):
    """Async counterpart. SDK errors and cancellation propagate."""
    turn = _Turn()
    async for event in events:
        turn.advance(event)
    return turn.finish()
