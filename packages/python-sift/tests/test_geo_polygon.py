import pytest

from python_sift import GeoPoint, indexing
from python_sift.exceptions import FieldError
from python_sift.schema.fields import MAX_POLYGON_POINTS
from python_sift.testing import PLACES, ConformancePlaceIndex

PlaceIndex = ConformancePlaceIndex
SQUARE = [GeoPoint(53, 4), GeoPoint(53, 6), GeoPoint(51, 6), GeoPoint(51, 4)]


@pytest.fixture(autouse=True)
def documents():
    indexing.update(PlaceIndex, PLACES)


def test_closed_rings_drop_the_repeated_corner():
    node = PlaceIndex.location.within_polygon([*SQUARE, SQUARE[0]])
    assert len(node.points) == 4


@pytest.mark.parametrize(
    "corners",
    [
        SQUARE[:2],
        [GeoPoint(0, n / 100) for n in range(MAX_POLYGON_POINTS + 1)],
        [GeoPoint(91, 0), GeoPoint(0, 1), GeoPoint(1, 1)],
        [GeoPoint(0, 181), GeoPoint(0, 1), GeoPoint(1, 1)],
    ],
)
def test_invalid_polygons_are_refused(corners):
    with pytest.raises(FieldError):
        PlaceIndex.location.within_polygon(corners)


def test_either_winding_works():
    clockwise = PlaceIndex.location.within_polygon(SQUARE)
    counter = PlaceIndex.location.within_polygon(SQUARE[::-1])
    for node in (clockwise, counter):
        found = sorted(hit.id for hit in PlaceIndex.search().filter(node).execute())
        assert found == ["1", "2", "3"]


def test_excluding_a_polygon_keeps_places_without_a_location():
    inside = PlaceIndex.location.within_polygon(SQUARE)
    assert [hit.id for hit in PlaceIndex.search().exclude(inside).execute()] == ["4"]
