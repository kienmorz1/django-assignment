"""Safe retries via the optional `Idempotency-Key` header.

In-memory store (fine for one process; use Redis/DB for several workers):

    _store = {key: {"path": ..., "body": ..., "response": {"status": ..., "data": ...}}}
"""
import copy
import json
import threading

from rest_framework.response import Response

from .errors import error_response

_store = {}
_lock = threading.Lock()  # makes check-then-create atomic, so parallel retries can't both create


def clear_store():
    """Used by tests."""
    with _lock:
        _store.clear()


def _normalise_body(data):
    return json.dumps(data, sort_keys=True, default=str)


def run_idempotent(request, operation):
    """Run `operation()` (returns a Response) at most once per Idempotency-Key.

    - no header                      -> just run it
    - same key + same request        -> stored response, nothing is created, operation not called
    - same key + different request   -> 422
    - only 2xx responses are stored, so the client can fix bad input and retry with the same key
    """
    key = request.headers.get("Idempotency-Key")
    if not key:
        return operation()
    if len(key) > 255:
        return error_response(
            "VALIDATION_ERROR", "Validation failed",
            [{"field": "Idempotency-Key", "issue": "must be at most 255 characters"}], 400,
        )

    path = request.path
    body = _normalise_body(request.data)

    with _lock:
        entry = _store.get(key)
        if entry is not None:
            if entry["path"] != path or entry["body"] != body:
                return error_response(
                    "IDEMPOTENCY_KEY_REUSED",
                    "Idempotency-Key was already used with a different request",
                    [{"field": "Idempotency-Key", "issue": "reused with a different body or endpoint"}],
                    422,
                )
            stored = entry["response"]
            replay = Response(copy.deepcopy(stored["data"]), status=stored["status"])
            replay["Idempotent-Replayed"] = "true"
            return replay

        response = operation()
        if 200 <= response.status_code < 300:
            _store[key] = {
                "path": path,
                "body": body,
                "response": {"status": response.status_code, "data": copy.deepcopy(response.data)},
            }
        return response
