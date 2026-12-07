import json
import secrets
from dataclasses import replace

import pytest

from python_sift import indexing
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


def test_snapshot_needs_a_backend_with_one():
    with pytest.raises(UnsupportedFeature, match="snapshot"):
        PlaceIndex.search().snapshot().execute()


def test_scan_without_a_snapshot_backend_still_walks_everything():
    hits = PlaceIndex.search().order_by(PlaceIndex.price.desc()).scan(size=1)
    assert [hit.id for hit in hits] == ["2", "4", "1", "3"]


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
