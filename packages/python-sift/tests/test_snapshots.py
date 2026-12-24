import asyncio
import json
import secrets
from dataclasses import replace

import pytest

from python_sift import indexing
from python_sift.backends.base.features import Feature, Limits
from python_sift.backends.base.handler import backends
from python_sift.exceptions import InvalidCursor, UnsupportedFeature
from python_sift.query import cursor, range_selection
from python_sift.query.cursor import Snapshot
from python_sift.testing import PLACES, ConformancePlaceIndex

PlaceIndex = ConformancePlaceIndex


@pytest.fixture(autouse=True)
def documents():
    indexing.update(PlaceIndex, PLACES)


@pytest.fixture
def signed():
    cursor.set_secret("test")
    yield
    cursor.set_secret(None)


def test_cursor_carries_the_snapshot(signed):
    token = cursor.encode(["120", "1"], "abc", Snapshot(30, "pit-1"))
    assert cursor.decode(token) == (("120", "1"), "abc", Snapshot(30, "pit-1"))


def test_snapshot_id_is_signed(signed):
    token = cursor.encode(["120", "1"], "abc", Snapshot(30, "pit-1"))
    payload = json.loads(cursor._unpacked(token))
    payload["p"][0] = "someone-elses-pit"
    forged = cursor._packed(json.dumps(payload).encode())
    with pytest.raises(InvalidCursor, match="issued"):
        cursor.decode(forged)


def test_keep_alive_is_bounded():
    with pytest.raises(ValueError):
        PlaceIndex.search().snapshot(keep_alive=0)
    with pytest.raises(ValueError):
        PlaceIndex.search().snapshot(keep_alive=cursor.MAX_KEEP_ALIVE + 1)


def test_oversized_cursors_are_refused():
    with pytest.raises(InvalidCursor):
        cursor.decode("x" * (cursor.MAX_CURSOR + 1))


@pytest.mark.parametrize("signing", [None, "test"])
def test_cursors_decode_whatever_sort_values_they_were_encoded_with(signing):
    cursor.set_secret(signing)
    try:
        fingerprint = cursor.sort_fingerprint((), False)
        for key in (
            ["x" * 5000, "東京" * 3000, "3"],
            [secrets.token_urlsafe(20000), "3"],
            [None, 1.5, True, "3"],
        ):
            token = cursor.encode(key, fingerprint)
            assert len(token) <= cursor.MAX_CURSOR
            assert cursor.decode(token) == (tuple(key), fingerprint, None)
    finally:
        cursor.set_secret(None)


def test_sort_values_too_long_for_a_cursor_are_refused_when_encoding():
    fingerprint = cursor.sort_fingerprint((), False)
    with pytest.raises(InvalidCursor, match="page by number"):
        cursor.encode([secrets.token_urlsafe(40000), "3"], fingerprint)
    with pytest.raises(InvalidCursor, match="page by number"):
        cursor.encode([*range(40), "3"], fingerprint)


def test_cursors_that_inflate_past_the_limit_are_refused():
    token = cursor._packed(b" " * (cursor.MAX_PAYLOAD * 2))
    assert len(token) <= cursor.MAX_CURSOR
    with pytest.raises(InvalidCursor):
        cursor.decode(token)


def test_after_restores_the_snapshot():
    search = PlaceIndex.search().order_by(PlaceIndex.price.asc())
    token = cursor.encode(
        [90, "3"],
        cursor.sort_fingerprint(search.spec.sort, False),
        Snapshot(45, "pit-7"),
    )
    assert search.after(token).spec.snapshot == Snapshot(45, "pit-7")


def test_snapshot_is_bound_to_the_search_and_can_be_closed():
    search = PlaceIndex.search().page(1, size=1)
    first = search.snapshot().execute()
    token = first.next_cursor
    with pytest.raises(InvalidCursor, match="another search"):
        search.filter(PlaceIndex.kind == "cabin").after(token).execute()
    following = asyncio.run(search.after(token).page(1, size=2).aexecute())
    assert [hit.id for hit in following] == ["2", "3"]
    assert following.spec.snapshot is not None
    backends["default"].close_snapshot(following.spec.snapshot)
    with pytest.raises(InvalidCursor, match="expired"):
        search.after(token).execute()


def test_snapshot_pages_extend_the_expiry(monkeypatch):
    from python_sift.query import snapshots

    now = 100
    monkeypatch.setattr(snapshots.time, "monotonic", lambda: now)
    walk = PlaceIndex.search().snapshot(keep_alive=5).page(1, size=1)
    first = walk.execute()
    now += 4
    second = walk.after(first.next_cursor).execute()
    now += 4
    third = walk.after(second.next_cursor).execute()
    now += 6
    with pytest.raises(InvalidCursor, match="expired"):
        walk.after(third.next_cursor).execute()


def test_too_many_hits_are_refused_instead_of_truncated(monkeypatch):
    from python_sift.query import snapshots

    monkeypatch.setattr(snapshots, "MAX_HITS", 3)
    with pytest.raises(UnsupportedFeature, match="over 3"):
        PlaceIndex.search().snapshot().page(1, size=2).execute()


def test_scan_without_a_snapshot_backend_still_walks_everything():
    hits = PlaceIndex.search().order_by(PlaceIndex.price.desc()).scan(size=1)
    assert [hit.id for hit in hits] == ["2", "4", "1", "3"]


def test_numbered_scan_rejects_repeated_pages(monkeypatch):
    backend = backends["default"]
    original = backend._execute
    monkeypatch.setattr(
        backend, "_execute", lambda index, spec: original(index, replace(spec, page=1))
    )
    with pytest.raises(UnsupportedFeature, match="changing ranking"):
        list(PlaceIndex.search().collapse(PlaceIndex.kind).scan(size=1))


def test_scan_default_batch_size_fits_the_engine(monkeypatch):
    backend = backends["default"]
    monkeypatch.setattr(
        backend, "features", replace(backend.features, limits=Limits(max_page_size=2))
    )
    assert sorted(hit.id for hit in PlaceIndex.search().scan()) == ["1", "2", "3", "4"]


def test_snapshot_ranks_once_across_engine_pages():
    backend = backends["default"]
    features = backend.features
    backend.features = replace(
        features,
        supported=features.supported - {Feature.RANKING_BOOST},
        emulated=features.emulated | {Feature.RANKING_BOOST},
        limits=Limits(max_page_size=2),
    )
    walk = PlaceIndex.search().boost(PlaceIndex.price).snapshot()
    assert [hit.id for hit in walk.scan(size=1)] == ["2", "4", "1", "3"]
    first = walk.page(1, size=2).execute()
    backend.delete(PlaceIndex, ["1"]).wait()
    second = walk.page(1, size=2).after(first.next_cursor).execute()
    assert [hit.id for hit in second] == ["1", "3"]


def test_inexact_totals_release_the_reserved_snapshot(monkeypatch):
    from python_sift.query import snapshots

    monkeypatch.setattr(snapshots, "MAX_OPEN", 1)
    backend = backends["default"]
    execute = backend._execute
    walk = PlaceIndex.search().snapshot().page(1, size=1)
    with monkeypatch.context() as patches:
        patches.setattr(
            backend,
            "_execute",
            lambda index, spec: replace(execute(index, spec), total_is_exact=False),
        )
        with pytest.raises(UnsupportedFeature, match="inexact"):
            walk.execute()
    first = walk.execute()
    with pytest.raises(UnsupportedFeature, match="open snapshots"):
        walk.execute()
    assert first.spec.snapshot is not None
    backend.close_snapshot(first.spec.snapshot)
    assert len(list(walk.scan(size=2))) == 4


def test_own_range_counts_neither_open_snapshots_nor_drop_the_pages_one():
    """Snapshot engines open a point in time for a spec without an id; the
    count-only search must not open (and leak) one, and the results must keep
    the id the hits came from so the next page reuses it."""
    memory = backends["default"]
    opened: list[str] = []

    def run(spec):
        snapshot = spec.snapshot
        if snapshot is not None and snapshot.id is None:
            opened.append(f"pit-{len(opened)}")
            snapshot = replace(snapshot, id=opened[-1])
        results = memory._execute(PlaceIndex, replace(spec, snapshot=None))
        return replace(results, spec=replace(spec, snapshot=snapshot))

    prices = PlaceIndex.price.ranges([(None, 100), (100, None)], multi=True)
    spec = (
        PlaceIndex.search()
        .order_by(PlaceIndex.price.asc())
        .snapshot()
        .facet(prices.select((None, 100)))
        .spec
    )
    results = range_selection.execute(run, spec)
    assert opened == ["pit-0"]
    assert results.spec.snapshot == Snapshot(60, "pit-0")
