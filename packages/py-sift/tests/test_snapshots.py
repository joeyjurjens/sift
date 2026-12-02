import pytest

from sift import indexing
from sift.exceptions import UnsupportedFeature
from sift.query import cursor
from sift.query.cursor import InvalidCursor, Snapshot
from sift.testing import PLACES, ConformancePlaceIndex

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
    import base64
    import json

    token = cursor.encode(["120", "1"], "abc", Snapshot(30, "pit-1"))
    payload = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
    payload["p"][0] = "someone-elses-pit"
    forged = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()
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
