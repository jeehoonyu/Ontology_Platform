"""A ceiling on the request body of the routes that take a whole model file (I50).

The import routes check a file's size only after the request body has been read and parsed, so
without a ceiling in front of them a client could send any amount. This middleware refuses a
body past the route's ceiling with 413, by its Content-Length before anything is read, and by
counting bytes as they arrive when no length is given. Other routes are untouched.
"""
from __future__ import annotations

import json
import re
from typing import Any, Awaitable, Callable, Dict, List, Tuple

from . import ontology_interchange

# JSON escaping can double a file's size; a little room is left for the other fields.
_LIMITS: List[Tuple[re.Pattern, int]] = [
    (re.compile(r"^/ontology-packages/[^/]+/versions/import-rdf$"), 2 * ontology_interchange.MAX_SET_BYTES + 65536),
    # A model set and, since I64, a data set of several files beside it.
    (re.compile(r"^/ontology-packages/rdf/records$"), 2 * (2 * ontology_interchange.MAX_SET_BYTES) + 65536),
    (re.compile(r"^/ontology-packages/json/records$"), 2 * ontology_interchange.MAX_INPUT_BYTES + 65536),
]


def limit_for(path: str) -> int:
    for pattern, limit in _LIMITS:
        if pattern.match(path):
            return limit
    return 0


class BodyLimitMiddleware:
    def __init__(self, app: Callable[..., Awaitable[None]]):
        self.app = app

    async def __call__(self, scope: Dict[str, Any], receive: Callable, send: Callable) -> None:
        limit = limit_for(scope.get("path", "")) if scope.get("type") == "http" else 0
        if not limit:
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers") or [])
        declared = headers.get(b"content-length")
        if declared is not None and declared.isdigit() and int(declared) > limit:
            await _too_large(send, limit)
            return
        received = [0]

        async def counted() -> Dict[str, Any]:
            message = await receive()
            if message.get("type") == "http.request":
                received[0] += len(message.get("body") or b"")
                if received[0] > limit:
                    raise _BodyTooLarge()
            return message

        try:
            await self.app(scope, counted, send)
        except _BodyTooLarge:
            await _too_large(send, limit)


class _BodyTooLarge(Exception):
    pass


async def _too_large(send: Callable, limit: int) -> None:
    body = json.dumps({"detail": f"The request body is larger than {limit} bytes"}).encode("utf-8")
    await send({"type": "http.response.start", "status": 413,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})
