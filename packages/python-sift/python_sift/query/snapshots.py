"""Short-lived, ordered search results for engines without point-in-time reads."""

import secrets
import time
from copy import deepcopy
from dataclasses import dataclass, replace
from threading import Lock, Timer
from typing import TYPE_CHECKING, Any

from python_sift.backends.base.steps import Call, Offload, Steps
from python_sift.exceptions import InvalidCursor, UnsupportedFeature
from python_sift.query import hybrid, minimum, picking, positions, rerank

if TYPE_CHECKING:
    from python_sift.backends.base.base import BaseBackend
    from python_sift.query.cursor import Snapshot
    from python_sift.query.search import SearchSpec
    from python_sift.results import Results
    from python_sift.schema.index import Index

MAX_HITS = 10_000
MAX_OPEN = 32


@dataclass
class _Entry:
    result: "Results[Any]"
    expires: float
    counts: tuple[picking.Count, ...]


class Store:
    """Per backend instance. A cursor can only read its own search."""

    def __init__(self, alias: str) -> None:
        self.alias = alias
        self._lock = Lock()
        self._entries: dict[str, _Entry] = {}
        self._opening = 0
        self._timer: Timer | None = None

    def _expire(self) -> None:
        with self._lock:
            now = time.monotonic()
            self._entries = {k: v for k, v in self._entries.items() if v.expires > now}
            self._schedule()

    def _schedule(self) -> None:
        # One timer per store, even with many simultaneous walks. Extending
        # a deadline needs no new timer: the wake-up checks it again.
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if self._entries:
            deadline = min(entry.expires for entry in self._entries.values())
            self._timer = Timer(max(0, deadline - time.monotonic()), self._expire)
            self._timer.daemon = True
            self._timer.start()

    def close(self, snapshot: "Snapshot") -> None:
        if snapshot.id is not None:
            with self._lock:
                if self._entries.pop(snapshot.id, None) is not None:
                    self._schedule()

    def _reserve(self) -> None:
        with self._lock:
            now = time.monotonic()
            self._entries = {k: v for k, v in self._entries.items() if v.expires > now}
            if len(self._entries) + self._opening >= MAX_OPEN:
                raise UnsupportedFeature(
                    f"more than {MAX_OPEN} open snapshots",
                    backend=self.alias,
                    hint="Close a snapshot or wait for one to expire.",
                )
            self._opening += 1

    def _collect[I: "Index"](
        self, backend: "BaseBackend", index: type[I], plain: "SearchSpec", limit: int
    ) -> Steps["Results[I]"]:
        size = plain.page_size
        # The re-ranker fetches every match for any page, in its own batches:
        # ask for all hits as one page.
        if rerank.reranking(backend, plain):
            ranked = replace(plain, page_size=limit)
            first = yield Call(
                lambda: rerank.execute(backend, index, ranked),
                lambda: rerank.aexecute(backend, index, ranked),
            )
        elif minimum.needed(backend, plain):
            backend.validate(plain, index)
            first = yield from minimum.search(
                backend, index, replace(plain, page_size=limit)
            )
        else:
            first = yield from backend._search_steps(index, plain)
        if not first.total_is_exact or first.total > limit:
            raise UnsupportedFeature(
                f"snapshots over {limit} hits or with an inexact total",
                backend=backend.alias,
                hint="Narrow the search or scan without a snapshot.",
            )
        hits = list(first.hits)
        while hits and len(hits) < first.total and len(hits) % size == 0:
            page = replace(plain, page=len(hits) // size + 1)
            more = yield from backend._search_steps(index, page)
            if not more.hits:
                break
            hits.extend(more.hits)
        if len(hits) != first.total or len({hit.id for hit in hits}) != first.total:
            raise UnsupportedFeature(
                "snapshots with incomplete or duplicate hits",
                backend=backend.alias,
                hint="Start again or narrow the search.",
            )
        return replace(first, hits=tuple(hits), raw=None, spec=plain)

    def page[I: "Index"](
        self,
        backend: "BaseBackend",
        index: type[I],
        spec: "SearchSpec",
        *,
        counts: tuple[picking.Count, ...] = (),
    ) -> Steps["Results[I]"]:
        backend.validate(spec, index)
        snapshot = spec.snapshot
        assert snapshot is not None
        if (
            spec.native
            or spec.collapse is not None
            or hybrid.find_hybrid(spec) is not None
        ):
            raise UnsupportedFeature(
                "snapshots with native hooks, collapsed hits or hybrid queries",
                backend=backend.alias,
                hint="Use an ordinary search without a snapshot.",
            )
        limit = min(MAX_HITS, backend.features.limits.max_total_hits or MAX_HITS)
        size = min(limit, backend.features.limits.max_page_size or limit)
        plain = replace(
            spec,
            snapshot=None,
            after=None,
            after_sort="",
            page=1,
            page_size=size,
            cache=False,
        )
        if snapshot.id is None:
            if spec.after is not None:
                raise InvalidCursor("Start a snapshot on the first page.")
            # Keep the hits, not just ids: even a document deleted between
            # pages must still be readable with its original values.
            start = (spec.page - 1) * spec.page_size
            self._reserve()
            try:
                first = yield from self._collect(backend, index, plain, limit)
                if counts:
                    first = yield from picking.counted(backend, index, first, counts)
                if len(first.hits) < start + spec.page_size:
                    return replace(first, hits=first.hits[start:], spec=spec)
                result = yield Offload(lambda: deepcopy(first))
                key = secrets.token_urlsafe(24)
                with self._lock:
                    self._entries[key] = _Entry(
                        result, time.monotonic() + snapshot.keep_alive, counts
                    )
                    self._schedule()
            finally:
                with self._lock:
                    self._opening -= 1
            spec = replace(spec, snapshot=replace(snapshot, id=key))
        else:
            position = positions.position_of(spec.after)
            if position is None:
                raise InvalidCursor("This snapshot needs a position cursor.")
            start = position + 1
            with self._lock:
                entry = self._entries.get(snapshot.id)
                now = time.monotonic()
                if entry is None or entry.expires <= now:
                    self._entries.pop(snapshot.id, None)
                    raise InvalidCursor(
                        "This snapshot has expired; start again from the first page."
                    )
                result = entry.result
                if (
                    result.index is not index
                    or result.spec != plain
                    or entry.counts != counts
                ):
                    raise InvalidCursor("This snapshot came from another search.")
                entry.expires = now + snapshot.keep_alive
        page_hits = result.hits[start : start + spec.page_size]
        return positions.numbered(
            replace(
                result,
                spec=spec,
                hits=deepcopy(page_hits),
                facets=deepcopy(result.facets),
            ),
            start,
        )
