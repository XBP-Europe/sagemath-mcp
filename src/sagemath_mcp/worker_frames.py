"""The worker's side of the JSON protocol: reading one request line, encoding
a response within the reader's bound, and capturing a call's stdout within
the same budget, streamed as `stdout` events when the client asked for them.

Nothing here holds module state but the limits: the worker owns the protocol
stream (`_sage_worker._protocol_stream`) and passes it in. Split out of
`_sage_worker.py`, which imports this module and reads every name through it,
so a test patches the name where it is used.
"""

from __future__ import annotations

import io
import json
from typing import Any

# Bound captured output in the worker, before it reaches the protocol pipe.
# This is an encoded JSON budget, so non-ASCII and control characters cannot
# expand a seemingly small response beyond the parent's stream limit.
_MAX_CAPTURED_STDOUT_JSON_BYTES = 2 * 1024 * 1024
_MAX_RESPONSE_JSON_BYTES = 6 * 1024 * 1024
_MAX_STDOUT_EVENTS = 1_000
_CAPTURE_TRUNCATION_MARKER = "\n… [output truncated]"


class BoundedStdout(io.StringIO):
    """Capture a bounded prefix while preserving the file write contract."""

    def __init__(self) -> None:
        super().__init__()
        self._remaining = _MAX_CAPTURED_STDOUT_JSON_BYTES
        self._truncated = False

    def _capture(self, text: str) -> str:
        if not isinstance(text, str):
            raise TypeError("write() argument must be str")
        if self._truncated:
            return ""
        candidate = text[:self._remaining]
        size = len(json.dumps(candidate)) - 2
        if size > self._remaining:
            low, high = 0, len(candidate)
            while low < high:
                mid = (low + high + 1) // 2
                if len(json.dumps(candidate[:mid])) - 2 <= self._remaining:
                    low = mid
                else:
                    high = mid - 1
            candidate = candidate[:low]
            size = len(json.dumps(candidate)) - 2
        self._remaining -= size
        self._truncated |= len(candidate) != len(text)
        super().write(candidate)
        return candidate

    def write(self, text: str) -> int:
        self._capture(text)
        return len(text)

    def getvalue(self) -> str:
        text = super().getvalue()
        return text + _CAPTURE_TRUNCATION_MARKER if self._truncated else text


class DiscardStdout(io.StringIO):
    """Discard output without buffering it when capture was not requested."""

    def write(self, text: str) -> int:
        if not isinstance(text, str):
            raise TypeError("write() argument must be str")
        return len(text)


class StreamingStdout(BoundedStdout):
    """Capture and emit bounded stdout as completed lines."""

    def __init__(self, msg_id: str, sink) -> None:
        super().__init__()
        self._msg_id = msg_id
        self._sink = sink
        self._pending = io.StringIO()
        self._events = 0

    def write(self, text: str) -> int:
        captured = self._capture(text)
        while captured and self._events < _MAX_STDOUT_EVENTS:
            line, separator, captured = captured.partition("\n")
            self._pending.write(line)
            if not separator:
                break
            self._emit(self._pending.getvalue())
            self._pending = io.StringIO()
        return len(text)

    def flush(self) -> None:
        if self._pending.tell() and self._events < _MAX_STDOUT_EVENTS:
            self._emit(self._pending.getvalue())
            self._pending = io.StringIO()

    def _emit(self, line: str) -> None:
        self._events += 1
        print(
            json.dumps({"type": "stdout", "id": self._msg_id, "text": line}),
            file=self._sink,
            flush=True,
        )


def _protocol_error(kind: str, message: str, msg_id: object = None) -> dict[str, Any]:
    """The response for a frame that cannot be served."""
    return {"ok": False, "id": msg_id, "error": {"type": kind, "message": message}}


def encode_response(response: dict[str, Any]) -> str:
    """Keep each protocol line below the reader's bounded frame size."""
    encoded = json.dumps(response)
    if len(encoded) <= _MAX_RESPONSE_JSON_BYTES:
        return encoded
    limited = _protocol_error(
        "OutputTooLarge", "Result exceeds the worker response limit", response.get("id")
    )
    limited.update({key: response[key] for key in ("names", "symbols") if key in response})
    encoded = json.dumps(limited)
    if len(encoded) > _MAX_RESPONSE_JSON_BYTES:
        return json.dumps(_protocol_error(
            "OutputTooLarge", "Result exceeds the worker response limit", response.get("id")
        ))
    return encoded


def read_frame(line: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Parse one protocol line into `(frame, error)`.

    Exactly one of the two is set, or both are None for a blank line that the
    loop skips. Pure, so the whole malformed-input surface can be fuzzed
    without a subprocess (`fuzz/fuzz_protocol.py`).

    It exists because the checks it now performs were missing. The worker
    holds the session's entire namespace, so an uncaught exception here does
    not drop one request -- it discards every variable the caller has built
    and leaves the parent with a closed pipe and no reason. Two shapes did
    exactly that: any well-formed JSON that is not an object (`[].get` is an
    AttributeError), and an execute frame with no `code` (a KeyError). Frames
    come from `session.py`, so neither was reachable from a caller; both were
    one bug in that file away from a dead session (REVIEW_ACTIONS 91).
    """
    line = line.strip()
    if not line:
        return None, None
    try:
        message = json.loads(line)
    except (json.JSONDecodeError, RecursionError):
        return None, _protocol_error("JSONDecodeError", "Invalid JSON payload")
    if not isinstance(message, dict):
        return None, _protocol_error(
            "InvalidFrame", f"Expected a JSON object, got {type(message).__name__}"
        )
    if message.get("type") == "execute" and "code" not in message:
        return None, _protocol_error(
            "InvalidFrame", "An execute frame needs 'code'", message.get("id")
        )
    return message, None
