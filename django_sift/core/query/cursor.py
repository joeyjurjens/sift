"""Opaque cursors for keyset ("search after") pagination.

A cursor holds the last hit's sort key (backend-specific, JSON-compatible
values ending with the document id) and a fingerprint of the sort it came
from, so a cursor used with a different sort is rejected instead of silently
skipping or repeating results.
"""

import base64
import hashlib
import json
from collections.abc import Sequence
from typing import Any

from django_sift.core.exceptions import SiftError
from django_sift.core.query.sorting import Sort


class InvalidCursor(SiftError, ValueError):
    pass


def sort_fingerprint(sort: Sequence[Sort], has_text: bool) -> str:
    return hashlib.sha256(repr((tuple(sort), has_text)).encode()).hexdigest()[:16]


def encode(key: Sequence[Any], fingerprint: str) -> str:
    payload = json.dumps({"k": list(key), "s": fingerprint}, separators=(",", ":"))
    return base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=")


def decode(cursor: str) -> tuple[tuple[Any, ...], str]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode()))
        key, fingerprint = payload["k"], payload["s"]
    except (ValueError, KeyError, TypeError) as exc:
        raise InvalidCursor("Malformed cursor.") from exc
    if not isinstance(key, list) or not isinstance(fingerprint, str) or len(key) > 32:
        raise InvalidCursor("Malformed cursor.")
    return tuple(key), fingerprint
