"""Consume OpenAI Responses events without committing partial results."""


class ResponseNotCompleted(RuntimeError):
    """The stream did not deliver a single successful terminal response."""


def _advance(final, event):
    kind = event.type
    if final is not None or kind in ("error", "response.failed", "response.incomplete"):
        raise ResponseNotCompleted("Unsuccessful Responses stream")
    if kind == "response.completed":
        response = event.response
        if response.status != "completed" or response.error is not None:
            raise ResponseNotCompleted("Invalid Responses completion")
        return response
    return None


def _finish(final):
    if final is None:
        raise ResponseNotCompleted("Missing Responses completion")
    return final


def completed_response(events):
    """Return the final SDK response only after a successful stream ends.

    The caller owns the stream. SDK and transport errors propagate.
    """
    final = None
    for event in events:
        final = _advance(final, event)
    return _finish(final)


async def completed_response_async(events):
    """Async counterpart of completed_response. Cancellation propagates."""
    final = None
    async for event in events:
        final = _advance(final, event)
    return _finish(final)
