"""Opaque cursors for keyset ("search after") pagination.

A cursor holds the last hit's sort key (backend-specific, JSON-compatible
values ending with the document id) and a fingerprint of the sort it came
from, so a cursor used with a different sort is rejected instead of silently
skipping or repeating results. Cursors of a ``snapshot()`` search also carry
the engine's point-in-time id, so later pages see the same data.
"""

import base64
import hashlib
import hmac
import json
import math
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from python_sift.exceptions import ConfigurationError, InvalidCursor
from python_sift.query.sorting import Sort

MAX_CURSOR = 32768
"""Characters a cursor may have. ``encode()`` refuses to make a longer one
and ``decode()`` to read one, so every cursor sift issues can be read back."""
MAX_SORT_VALUES = 32
"""Values a cursor's sort key may have: one per sort field, plus the id."""
MAX_PAYLOAD = 4 * MAX_CURSOR
"""Bytes a cursor may hold once decompressed, so a small cursor can't
inflate into a large one."""


def sort_fingerprint(sort: Sequence[Sort], scored: bool) -> str:
    return hashlib.sha256(repr((tuple(sort), scored)).encode()).hexdigest()[:16]


_secret: bytes | None = None


def set_secret(secret: str | bytes | None) -> None:
    """Sign cursors, so only cursors this application issued are accepted.

    Cursors reach the backend as sort values; signing means request input
    can't put arbitrary values there. django-sift derives the key from
    ``SECRET_KEY``; other applications should call this at startup.
    """
    global _secret
    if secret is None:
        _secret = None
        return
    raw = secret.encode() if isinstance(secret, str) else secret
    _secret = hashlib.sha256(b"sift.cursor:" + raw).digest()


def require_secret() -> None:
    """Refuse to take cursors from requests while they can't be signed:
    unsigned, a visitor could put any sort values in them."""
    if _secret is None:
        raise ConfigurationError(
            "Cursor parameters need a secret to sign cursors with. Call "
            "python_sift.query.cursor.set_secret(key) at startup with a "
            "private key; django-sift sets it from SECRET_KEY."
        )


MAX_KEEP_ALIVE = 3600
"""Seconds a snapshot may be kept open between pages, at most."""


@dataclass(frozen=True)
class Snapshot:
    """A point-in-time view a search pages over; ``id`` is the engine's."""

    keep_alive: int = 60
    id: str | None = None

    def __post_init__(self) -> None:
        if not 1 <= self.keep_alive <= MAX_KEEP_ALIVE:
            raise ValueError(f"keep_alive must be 1 to {MAX_KEEP_ALIVE} seconds.")


def _signature(key: list[Any], fingerprint: str, snapshot: Any = None) -> str:
    assert _secret is not None
    message = json.dumps([key, fingerprint, snapshot], separators=(",", ":")).encode()
    return hmac.new(_secret, message, hashlib.sha256).hexdigest()[:32]


def _scalar(value: Any) -> bool:
    if isinstance(value, float):
        return math.isfinite(value)
    return value is None or isinstance(value, str | int | bool)


def encode(
    key: Sequence[Any], fingerprint: str, snapshot: Snapshot | None = None
) -> str:
    data: dict[str, Any] = {"k": list(key), "s": fingerprint}
    if snapshot is not None and snapshot.id is not None:
        data["p"] = [snapshot.id, snapshot.keep_alive]
    if _secret is not None:
        data["h"] = _signature(data["k"], fingerprint, data.get("p"))
    # Not ASCII-escaped: \uXXXX would make non-Latin sort values six
    # times longer.
    payload = json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode()
    token = _packed(payload)
    if (
        len(token) > MAX_CURSOR
        or len(payload) > MAX_PAYLOAD
        or len(data["k"]) > MAX_SORT_VALUES
    ):
        raise InvalidCursor(
            f"The last hit's sort values don't fit in a cursor (at most "
            f"{MAX_SORT_VALUES} values in {MAX_CURSOR} characters). Sort by fewer "
            "or shorter values, or page by number instead of by cursor."
        )
    return token


def _packed(payload: bytes) -> str:
    """Compressed (raw deflate), so long sort values still make short cursors."""
    packer = zlib.compressobj(9, zlib.DEFLATED, -zlib.MAX_WBITS)
    packed = packer.compress(payload) + packer.flush()
    return base64.urlsafe_b64encode(packed).decode().rstrip("=")


def _unpacked(cursor: str) -> bytes:
    padded = cursor + "=" * (-len(cursor) % 4)
    unpacker = zlib.decompressobj(-zlib.MAX_WBITS)
    payload = unpacker.decompress(base64.urlsafe_b64decode(padded), MAX_PAYLOAD)
    if not unpacker.eof or unpacker.unconsumed_tail:
        raise ValueError("Truncated or oversized cursor.")
    return payload


def decode(cursor: str) -> tuple[tuple[Any, ...], str, Snapshot | None]:
    if len(cursor) > MAX_CURSOR:
        raise InvalidCursor("Malformed cursor.")
    try:
        payload = json.loads(_unpacked(cursor))
        key, fingerprint = payload["k"], payload["s"]
        pit = payload.get("p")
        snapshot = None if pit is None else Snapshot(int(pit[1]), str(pit[0]))
    except (ValueError, KeyError, TypeError, IndexError, zlib.error) as exc:
        raise InvalidCursor("Malformed cursor.") from exc
    if (
        not isinstance(key, list)
        or not isinstance(fingerprint, str)
        or len(key) > MAX_SORT_VALUES
        or not all(_scalar(value) for value in key)
    ):
        raise InvalidCursor("Malformed cursor.")
    if _secret is not None:
        signature = payload.get("h")
        if not isinstance(signature, str) or not hmac.compare_digest(
            signature, _signature(key, fingerprint, payload.get("p"))
        ):
            raise InvalidCursor("This cursor wasn't issued by this application.")
    return tuple(key), fingerprint, snapshot


def check_key(
    index: Any, sort: Sequence[Sort], scored: bool, key: Sequence[Any]
) -> None:
    """Refuse cursor values that don't fit the sort's fields.

    Signed cursors can't be altered; this also keeps unsigned ones from
    sending, say, text where a number is sorted, which would make the
    backend fail instead of returning a clean "invalid cursor".
    """
    from decimal import Decimal, InvalidOperation

    from python_sift.query import positions
    from python_sift.query.sorting import SCORE

    if positions.position_of(key) is not None:
        return  # a position, on engines that page by position
    names = [item.field for item in sort] or ([SCORE] if scored else [])
    if len(key) != len(names) + 1 or not isinstance(key[-1], str):
        raise InvalidCursor("This cursor doesn't match the search's sort.")
    for name, value in zip(names, key, strict=False):
        if value is None:
            continue
        kind = "float" if name == SCORE else index.get_field(name).type_name
        if kind == "geo_point":
            kind = "float"  # sorted by distance
        if kind in ("integer", "float", "decimal"):
            if isinstance(value, bool):
                raise InvalidCursor("Malformed cursor.")
            if isinstance(value, str):
                try:
                    if not Decimal(value).is_finite():
                        raise InvalidOperation
                except InvalidOperation as exc:
                    raise InvalidCursor("Malformed cursor.") from exc
        elif kind == "boolean" and not isinstance(value, bool | int):
            raise InvalidCursor("Malformed cursor.")
