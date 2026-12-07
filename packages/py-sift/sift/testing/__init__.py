"""Behaviour every backend must share, as a reusable pytest suite.

Backends (including third-party ones) subclass ``BackendConformance`` in a
test module and override the ``alias`` fixture to name a configured backend:

    class TestMyBackend(BackendConformance):
        @pytest.fixture
        def alias(self) -> str:
            return "my-backend"

Tests for optional features skip when the backend doesn't declare them, and
``test_undeclared_features_raise`` checks that it then refuses them loudly.
Assertions stick to what users can rely on everywhere: membership, order and
counts, never exact relevance scores. Requires pytest.
"""

import asyncio
import datetime as dt
import os
import pickle
from collections.abc import Iterator
from typing import Any

import pytest

from sift import configuration, indexing
from sift.backends.base.base import BaseBackend
from sift.backends.base.features import Feature
from sift.backends.base.handler import backends
from sift.configuration import AddedField, FieldSettings, IndexSettings
from sift.display.highlight import Snippets
from sift.exceptions import (
    DocumentError,
    InvalidCursor,
    RebuildRunning,
    UnsupportedFeature,
)
from sift.query.facets import CalendarInterval
from sift.query.nodes import (
    Autocomplete,
    DocumentIds,
    Everything,
    Fuzzy,
    Match,
    Node,
    Operator,
    Phrase,
    Pinned,
    UserQuery,
)
from sift.query.profiles import Matching, Profile, Searched
from sift.query.search import Search
from sift.query.sorting import score
from sift.results import Stats
from sift.schema.attributes import Attributes
from sift.schema.fields import (
    DateField,
    FloatField,
    GeoPoint,
    GeoPointField,
    IntegerField,
    KeywordField,
    ListField,
    TextField,
    VectorField,
)
from sift.schema.grouping import Grouping, ValueGroup
from sift.schema.index import Index
from sift.schema.objects import NestedField, Object, ObjectField
from sift.schema.partitions import Partitions
from sift.schema.periods import Period
from sift.schema.translations import Translate
from sift.text.analysis import PRESETS

PLACES: list[dict[str, object]] = [
    {
        "id": 1,
        "title": "Seaside cottage",
        "body": "A quiet cottage by the sea with a garden",
        "kind": "cottage",
        "amenities": ["wifi", "garden"],
        "price": 120,
        "listed": dt.date(2026, 1, 5),
        "location": GeoPoint(52.37, 4.89),
        "embedding": (0.9, 0.1, 0.0),
        "extras": {"color": "red", "beds": "2", "tags": ["quiet", "family"]},
    },
    {
        "id": 2,
        "title": "City loft",
        "body": "Modern loft in the city centre, close to the sea",
        "kind": "apartment",
        "amenities": ["wifi"],
        "price": 200,
        "listed": dt.date(2026, 2, 10),
        "location": GeoPoint(51.92, 4.48),
        "embedding": (0.6, 0.0, 0.8),
        "extras": {"color": "blue", "beds": "1", "tags": ["central"]},
    },
    {
        "id": 3,
        "title": "Forest cabin",
        "body": "Remote cabin in the forest",
        "kind": "cabin",
        "amenities": ["fireplace", "garden"],
        "price": 90,
        "listed": dt.date(2026, 2, 20),
        "location": GeoPoint(52.09, 5.12),
        "embedding": (0.0, 1.0, 0.1),
        "extras": {"color": "red", "beds": "4", "tags": "quiet"},
    },
    {
        "id": 4,
        "title": "Sea view apartment",
        "body": "Apartment with sea view",
        "kind": "apartment",
        "amenities": [],
        "price": 150,
        "listed": dt.date(2026, 3, 1),
        "location": None,
        "embedding": (0.8, 0.0, 0.3),
        "extras": {"beds": "not a number"},
    },
]


class ConformancePlaceIndex(Index):
    title = TextField(boost=3, autocomplete=True)
    body = TextField()
    kind = KeywordField(filterable=True, facetable=True, sortable=True)
    amenities = ListField(KeywordField(), filterable=True, facetable=True)
    price = IntegerField(filterable=True, facetable=True, sortable=True)
    listed = DateField(filterable=True, facetable=True, sortable=True)
    location = GeoPointField(null=True, filterable=True)
    embedding = VectorField(dims=3)
    extras = Attributes("extras")

    class Meta:
        name = "sift_conformance_places"

    @classmethod
    def get_documents(cls) -> list[dict[str, object]]:
        return PLACES


class ConformanceAuthor(Object):
    name = KeywordField(filterable=True, sortable=True)
    country = KeywordField(filterable=True, facetable=True)
    bio = TextField(null=True)


class ConformanceVariant(Object):
    color = KeywordField(filterable=True, facetable=True)
    size = KeywordField(filterable=True, facetable=True)
    stock = IntegerField(filterable=True, sortable=True)


class ConformanceProductIndex(Index):
    title = TextField()
    author = ObjectField(ConformanceAuthor, null=True)
    variants = NestedField(ConformanceVariant)
    on_sale = NestedField(Period)

    class Meta:
        name = "sift_conformance_products"

    @classmethod
    def get_documents(cls) -> list[dict[str, object]]:
        return PRODUCTS


PRODUCTS: list[dict[str, object]] = [
    {
        "id": 1,
        "title": "Trail runner",
        "author": {"name": "Ann Lee", "country": "nl", "bio": "Writes about trails"},
        "variants": [
            {"color": "red", "size": "M", "stock": 3},
            {"color": "blue", "size": "S", "stock": 0},
        ],
        "on_sale": [
            {"start": dt.date(2027, 7, 1), "end": dt.date(2027, 7, 10)},
            {"start": dt.date(2027, 8, 1), "end": dt.date(2027, 8, 31)},
        ],
    },
    {
        "id": 2,
        "title": "Road runner",
        "author": {"name": "Bo Chen", "country": "us", "bio": None},
        "variants": [
            {"color": "red", "size": "S", "stock": 5},
            {"color": "blue", "size": "M", "stock": 2},
        ],
        "on_sale": [{"start": dt.date(2027, 7, 5), "end": dt.date(2027, 7, 20)}],
    },
    {"id": 3, "title": "Hiking boot", "author": None, "variants": []},
]


class ConformanceStoryIndex(Index):
    """Vectors the engines embed themselves (opt-in: models are downloaded)."""

    title = TextField()
    meaning = VectorField(
        embed_from=["title"],
        options={
            "meilisearch": {"embedder": True},
            "typesense": {"embed": True},
            "opensearch": {"model": True},
        },
    )

    class Meta:
        name = "sift_conformance_stories"


STORIES = [
    {"id": "cat", "title": "A cat sleeps on the warm sofa"},
    {"id": "market", "title": "Stock markets fell sharply on Monday"},
    {"id": "kitten", "title": "The kitten naps on a soft couch"},
    {"id": "rain", "title": "Heavy rain floods the city streets"},
]


class ConformanceDutchIndex(Index):
    text = TextField(language="nl")

    class Meta:
        name = "sift_conformance_dutch"


DUTCH = [
    {"id": "bike", "text": "Mijn fiets is rood"},
    {"id": "cat", "text": "De kat slaapt"},
]


class ConformanceTypingIndex(Index):
    name = TextField(analyzer=PRESETS["search_as_you_type"])

    class Meta:
        name = "sift_conformance_typing"


TYPED = [
    {"id": "lamp", "name": "Desk lamp"},
    {"id": "lantern", "name": "Camping lantern"},
]


class ConformanceTitledIndex(Index):
    """One value stored several ways, each for its own kind of search."""

    title = TextField()
    title_exact = KeywordField(variant_of="title", filterable=True, sortable=True)
    title_typed = TextField(variant_of="title", autocomplete=True)
    title_words = TextField(variant_of="title", searchable=True)
    tags = ListField(KeywordField(), filterable=True)
    tag_words = ListField(TextField(), variant_of="tags", searchable=True)

    main = Profile(Searched(title, 2), tag_words)
    typing = Profile(Searched(title_typed, match=Matching.PREFIX))
    either = Profile(title, Searched(title_typed, match=Matching.PREFIX))

    class Meta:
        name = "sift_conformance_titled"


TITLED = [
    {"id": "kettle", "title": "Copper kettle", "tags": ["stainless steel"]},
    {"id": "pan", "title": "Copper pan", "tags": ["cast iron"]},
    {"id": "stand", "title": "Kettle stand", "tags": []},
]


class ConformanceTranslatedIndex(Index):
    """Every language in one document (``sift.translated``)."""

    title = TextField(searchable=True, translate=Translate(languages=("en", "nl")))
    category = KeywordField(
        filterable=True, facetable=True, translate=Translate(languages=("en", "nl"))
    )

    class Meta:
        name = "sift_conformance_translated"


TRANSLATED = [
    {
        "id": "kettle",
        "title_en": "Copper kettle",
        "title_nl": "Koperen ketel",
        "category_en": "Kitchen",
        "category_nl": "Keuken",
    },
    {
        "id": "lamp",
        "title_en": "Garden lamp",
        "title_nl": None,
        "category_en": "Garden",
        "category_nl": "Tuin",
    },
]


class ConformancePartitionedIndex(Index):
    """An index per language (``sift.Partitions``)."""

    title = TextField(searchable=True, source="title_{partition}")

    class Meta:
        name = "sift_conformance_parts"
        partitions = Partitions(("en", "nl"), language=True)


class ConformancePricedIndex(Index):
    """A price per customer group (``sift.schema.dimensions``)."""

    name = TextField(searchable=True)
    price = FloatField(filterable=True, sortable=True, per="customer_group")

    class Meta:
        name = "sift_conformance_priced"


TRICKY: dict[str, str] = {
    # Document id: a value that is also the document's label and title.
    "a) || (id:=x": "a) || (id:=x",
    'x" OR "1"="1': 'x" OR "1"="1',
    "{!terms f=id}1": "{!terms f=id}1",
    "*:*": "*:*",
    "NOT x": "NOT x",
    "x AND y": "x AND y",
    "it's": 'it\'s "quoted"',
    "back\\slash\\": "back\\slash\\",
    "tick": "back`tick` here",
    "punctuation": "a, b: c; d = e < f > g",
    "brackets": "(round) [square] {curly}",
    "operators": "&& || ! - + * ? ~ ^ /",
    "c++": "c++",
    "c#": "c#",
    "100% _under_ #hash": "100% _under_ #hash",
    "line\nbreak": "line\nbreak",
    "padded": "  padded  ",
    "東京 🎉": "Café 東京 🎉 שלום",
    "l" * 400: "long " + "x" * 5000,
}
"""Values with quotes, escapes and the engines' own syntax, which every
backend must store and find exactly."""


class ConformanceTrickyIndex(Index):
    title = TextField()
    label = KeywordField(filterable=True, facetable=True)

    class Meta:
        name = "sift_conformance_tricky"


class _GroupPrices:
    def keys(self) -> list[str]:
        return ["retail", "wholesale"]

    def default_key(self) -> str:
        return "retail"

    def varying_fields(self, cls: type) -> tuple[str, ...]:
        return ()

    def value(self, obj: Any, name: str, key: str) -> Any:
        return obj["prices"].get(key)


def ids[I: Index](search: Search[I]) -> list[str]:
    return [hit.id for hit in search.execute()]


def _requires(backend: BaseBackend, *features: Feature) -> None:
    missing = [feature for feature in features if not backend.features.has(feature)]
    if missing:
        pytest.skip(f"{backend.alias} doesn't support {', '.join(missing)}")


class BackendConformance:
    @pytest.fixture
    def alias(self) -> str:
        raise NotImplementedError("Override the `alias` fixture with a backend alias.")

    @pytest.fixture
    def backend(self, alias: str) -> BaseBackend:
        return backends[alias]

    @pytest.fixture(autouse=True)
    def places(self, backend: BaseBackend) -> Iterator[None]:
        index = ConformancePlaceIndex
        backend.setup(index)
        backend.clear(index).wait()
        backend.upsert(index, [index.prepare(place) for place in PLACES]).wait()
        yield
        backend.clear(index).wait()

    @pytest.fixture
    def search(self, alias: str) -> Search[ConformancePlaceIndex]:
        return ConformancePlaceIndex.search().using(alias)

    def test_match_all(self, search: Search[ConformancePlaceIndex]) -> None:
        results = search.execute()
        assert results.total == 4
        assert sorted(hit.id for hit in results) == ["1", "2", "3", "4"]

    def test_text_match_uses_field_boosts(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.TEXT_MATCH)
        found = ids(search.query("sea"))
        assert set(found) == {"1", "2", "4"}
        assert found[0] == "4", "a title match (boost 3) must outrank body matches"

    def test_text_match_limited_to_fields(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.TEXT_MATCH)
        index = ConformancePlaceIndex
        assert ids(search.query("sea", fields=[index.title])) == ["4"]

    def test_user_syntax(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.TEXT_MATCH)

        def found(text: str) -> list[str]:
            return sorted(ids(search.query(UserQuery(text))))

        assert found("sea garden") == ["1"], "all words"
        assert found("sea -apartment") == ["1", "2"], "-word excludes"
        assert found('"sea view"') == ["4"], "quotes make a phrase"
        if not backend.features.has(Feature.TEXT_USER_SYNTAX):
            assert found("cabin or loft") == ["2", "3"], "or joins neighbours"

    def test_phrase(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.TEXT_PHRASE)
        assert ids(search.query(Phrase("sea view"))) == ["4"]

    def test_phrases_stay_within_one_field(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.TEXT_PHRASE)
        index = ConformancePlaceIndex
        # "City loft" then "Modern loft in the city": "loft modern" spans both.
        assert ids(search.query(Phrase("loft modern"))) == []
        fields = (index.title.boosted(1), index.body.boosted(1))
        assert ids(search.query(Phrase("loft modern", fields=fields))) == []

    def test_all_words_may_be_in_different_fields(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.TEXT_MATCH)
        index = ConformancePlaceIndex
        # "seaside" is only in a title, "garden" only in bodies.
        both = Match("seaside garden", operator=Operator.AND)
        assert ids(search.query(both)) == ["1"]
        fields = (index.title.boosted(1), index.body.boosted(1))
        explicit = Match("seaside garden", operator=Operator.AND, fields=fields)
        assert ids(search.query(explicit)) == ["1"]
        if backend.features.has(Feature.TEXT_AUTOCOMPLETE):
            typed = Autocomplete("seaside gard", fields=fields)
            assert ids(search.query(typed)) == ["1"]

    def test_autocomplete_matches_prefixes_of_the_last_word(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.TEXT_AUTOCOMPLETE)
        assert ids(search.query(Autocomplete("cott"))) == ["1"]
        assert ids(search.query(Autocomplete("fo"))) == ["3"]
        assert ids(search.query(Autocomplete("sea vi"))) == ["4"]
        assert ids(search.query(Autocomplete("cabin sea"))) == []

    def test_autocomplete_highlights_the_completed_word(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.TEXT_AUTOCOMPLETE, Feature.RESULTS_HIGHLIGHT)
        index = ConformancePlaceIndex
        hit = (
            search.query(Autocomplete("cott")).highlight(index.title).execute().hits[0]
        )
        (fragment,) = hit.highlights["title"]
        assert "<mark>cott" in fragment.lower()

    def test_document_ids_filter(self, search: Search[ConformancePlaceIndex]) -> None:
        assert sorted(ids(search.filter(DocumentIds(("1", "3"))))) == ["1", "3"]
        assert sorted(ids(search.exclude(DocumentIds(("1", "3"))))) == ["2", "4"]

    def test_pinned_documents_lead_even_without_matching(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.RANKING_PINNED, Feature.TEXT_MATCH)
        results = search.query(Pinned(("3", "2"), Match("sea"))).execute()
        found = [hit.id for hit in results]
        assert found[:2] == ["3", "2"], "pinned, in their order; 3 doesn't match 'sea'"
        assert sorted(found[2:]) == ["1", "4"]
        assert results.total == 4

    def test_pinned_documents_lead_without_text(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.RANKING_PINNED)
        assert search.query(Everything()).execute().total == 4, "like no query"
        results = search.query(Pinned(("3", "2"), Everything())).execute()
        found = [hit.id for hit in results]
        assert found[:2] == ["3", "2"], "a category page's pins, in their order"
        assert sorted(found[2:]) == ["1", "4"]
        assert results.total == 4
        # Pins still have to pass the page's filters.
        filtered = (
            search.query(Pinned(("3", "2"), Everything()))
            .filter(ConformancePlaceIndex.price >= 100)
            .execute()
        )
        found = [hit.id for hit in filtered]
        assert found[0] == "2" and "3" not in found
        assert filtered.total == 3

    def test_nearest_vectors(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.VECTOR_NEAREST)
        embedding = ConformancePlaceIndex.embedding
        assert ids(search.query(embedding.nearest((1, 0, 0), k=4))) == [
            "1",
            "4",
            "2",
            "3",
        ]
        results = search.query(embedding.nearest((1, 0, 0), k=2)).execute()
        assert [hit.id for hit in results] == ["1", "4"]
        assert results.total == 2
        first, second = (hit.score for hit in results.hits)
        assert first is not None and second is not None
        assert first > second

    def test_nearest_vectors_after_filters(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.VECTOR_NEAREST)
        index = ConformancePlaceIndex
        nearest = search.query(index.embedding.nearest((1, 0, 0), k=2))
        assert ids(nearest.filter(index.kind == "apartment")) == ["4", "2"]

    def test_hybrid_fuses_text_and_vector_rankings(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.VECTOR_HYBRID)
        index = ConformancePlaceIndex
        near_forest = index.embedding.nearest((0, 1, 0), k=4)
        # "sea" finds 1, 2, 4; the vector ranks 3 (forest) first.
        balanced = search.hybrid("sea", near_forest).execute()
        assert sorted(hit.id for hit in balanced) == ["1", "2", "3", "4"]
        assert balanced.total == 4
        text_only = search.hybrid("sea", near_forest, semantic_ratio=0).execute()
        assert [hit.id for hit in text_only][0] == "4"
        vector_only = search.hybrid("sea", near_forest, semantic_ratio=1).execute()
        assert [hit.id for hit in vector_only][0] == "3"
        filtered = search.hybrid("sea", near_forest).filter(index.kind == "apartment")
        assert sorted(ids(filtered)) == ["2", "4"]

    def test_spelling_suggestions(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.TEXT_SUGGEST)
        suggestion = search.suggest("cotage by the sea")
        assert suggestion is not None
        assert suggestion.text == "cottage by the sea"
        assert suggestion.corrections == {"cotage": "cottage"}
        assert str(search.suggest("Forrest cabin")) == "forest cabin"
        assert search.suggest("forest cabin") is None
        assert search.suggest("xyzzy") is None, "nothing close: no suggestion"

    def test_similar_documents(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.TEXT_MATCH)
        index = ConformancePlaceIndex
        similar = ids(search.similar_to("4"))  # "Sea view apartment"
        assert similar and "4" not in similar
        assert set(similar) <= {"1", "2", "3"}
        assert "1" in similar or "2" in similar, "the other sea places"
        narrowed = ids(search.similar_to("4").filter(index.kind == "apartment"))
        assert narrowed == ["2"]

    def test_fuzzy_matches_misspellings(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.TEXT_FUZZY)
        assert ids(search.query(Fuzzy("cotage")))[0] == "1"

    def test_comparisons_and_ranges(
        self, search: Search[ConformancePlaceIndex]
    ) -> None:
        index = ConformancePlaceIndex
        assert sorted(ids(search.filter(index.price >= 150))) == ["2", "4"]
        assert sorted(ids(search.filter(index.price.range(100, 160)))) == ["1", "4"]
        assert sorted(ids(search.filter(index.listed < dt.date(2026, 2, 15)))) == [
            "1",
            "2",
        ]
        assert sorted(ids(search.filter(index.kind != "apartment"))) == ["1", "3"]

    def test_multi_valued_fields(self, search: Search[ConformancePlaceIndex]) -> None:
        index = ConformancePlaceIndex
        assert sorted(ids(search.filter(index.amenities == "garden"))) == ["1", "3"]
        assert sorted(
            ids(search.filter(index.amenities.any_of(["fireplace", "wifi"])))
        ) == ["1", "2", "3"]

    def test_boolean_composition_and_exclude(
        self, search: Search[ConformancePlaceIndex]
    ) -> None:
        index = ConformancePlaceIndex
        either = (index.kind == "cabin") | (index.price > 180)
        assert sorted(ids(search.filter(either))) == ["2", "3"]
        assert sorted(ids(search.exclude(index.kind == "apartment"))) == ["1", "3"]

    def test_exists(self, search: Search[ConformancePlaceIndex]) -> None:
        index = ConformancePlaceIndex
        assert ids(search.exclude(index.location.exists())) == ["4"]

    def test_keyword_lookups(self, search: Search[ConformancePlaceIndex]) -> None:
        assert sorted(ids(search.filter(kind__in=["cabin", "cottage"]))) == ["1", "3"]
        assert ids(search.filter(location__isnull=True)) == ["4"]

    def test_startswith(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.FILTER_STARTSWITH)
        index = ConformancePlaceIndex
        assert sorted(ids(search.filter(index.kind.startswith("ca")))) == ["3"]

    def test_geo_distance(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.FILTER_GEO)
        index = ConformancePlaceIndex
        amsterdam = GeoPoint(52.37, 4.90)
        assert ids(search.filter(index.location.within(amsterdam, km=5))) == ["1"]

    def test_geo_bounding_box(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.FILTER_GEO)
        index = ConformancePlaceIndex
        box = index.location.within_box(GeoPoint(52.5, 4.8), GeoPoint(52.0, 5.2))
        assert sorted(ids(search.filter(box))) == ["1", "3"]
        assert ids(search.filter(box, index.kind == "cabin")) == ["3"]
        # From 170 east across the antimeridian to 10 east: the Netherlands too.
        wrapping = index.location.within_box(GeoPoint(53, 170), GeoPoint(51, 10))
        assert sorted(ids(search.filter(wrapping))) == ["1", "2", "3"]

    def test_geo_polygon(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.FILTER_GEO_POLYGON)
        index = ConformancePlaceIndex
        # An L shape around Amsterdam (1) and Rotterdam (2), not Utrecht (3).
        corners = [
            (52.6, 4.3),
            (52.6, 5.0),
            (52.2, 5.0),
            (52.2, 4.7),
            (51.8, 4.7),
            (51.8, 4.3),
        ]
        shape = index.location.within_polygon([GeoPoint(*c) for c in corners])
        assert sorted(ids(search.filter(shape))) == ["1", "2"]
        around = [
            GeoPoint(52.6, 4.7),
            GeoPoint(52.6, 5.3),
            GeoPoint(52.0, 5.3),
            GeoPoint(52.2, 4.8),
        ]
        closed = index.location.within_polygon([*around, around[0]])
        assert sorted(ids(search.filter(closed))) == ["1", "3"]
        assert ids(search.filter(closed, index.kind == "cabin")) == ["3"]

    def test_sort_by_distance(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.SORT_GEO_DISTANCE)
        index = ConformancePlaceIndex
        utrecht = GeoPoint(52.09, 5.12)
        nearest = search.order_by(index.location.by_distance(utrecht))
        assert ids(nearest) == ["3", "1", "2", "4"], "no location sorts last"
        located = search.filter(index.location.exists())
        farthest = located.order_by(
            index.location.by_distance(utrecht, descending=True)
        )
        assert ids(farthest) == ["2", "1", "3"]
        assert ids(nearest.query("sea")) == ["1", "2", "4"]

    def test_boosts_by_number_and_date(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.RANKING_BOOST)
        index = ConformancePlaceIndex
        assert ids(search.boost(index.price)) == ["2", "4", "1", "3"]
        newest = search.boost(index.listed, half_life=dt.timedelta(days=30))
        assert ids(newest) == ["4", "3", "2", "1"]
        assert sorted(ids(search.query("sea").boost(index.price, weight=2))) == [
            "1",
            "2",
            "4",
        ]
        hits = search.boost(index.price).execute().hits
        assert hits[0].score is not None and hits[0].score > (hits[-1].score or 0)

    def test_collapse_keeps_the_best_hit_per_group(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.RESULTS_COLLAPSE)
        index = ConformancePlaceIndex
        by_price = search.order_by(index.price.desc()).collapse(index.kind).execute()
        assert [hit.id for hit in by_price] == ["2", "1", "3"]
        assert by_price.total == 3
        relevant = search.query("sea").collapse(index.kind).execute()
        assert [hit.id for hit in relevant][0] == "4"
        assert sorted(hit.id for hit in relevant) == ["1", "4"]
        assert relevant.total == 2
        faceted = search.collapse(index.kind).facet(index.kind.terms()).execute()
        counts = {b.value: b.count for b in faceted.facets[index.kind].buckets}
        assert counts["apartment"] == 2, "facets count documents"

    def test_sort_and_pagination(self, search: Search[ConformancePlaceIndex]) -> None:
        ordered = search.order_by(ConformancePlaceIndex.price.desc())
        assert ids(ordered.page(1, size=2)) == ["2", "4"]
        second = ordered.page(2, size=2).execute()
        assert [hit.id for hit in second] == ["1", "3"]
        assert second.total == 4

    def test_sort_by_score(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.TEXT_MATCH)
        assert ids(search.query("sea").order_by(score.desc()))[0] == "4"

    def test_filter_values_of_every_type(
        self, search: Search[ConformancePlaceIndex]
    ) -> None:
        index = ConformancePlaceIndex
        assert ids(search.filter(index.listed == dt.date(2026, 2, 20))) == ["3"]
        assert ids(search.filter(index.price.any_of([90, 200]))) in (
            ["2", "3"],
            ["3", "2"],
        )
        assert sorted(ids(search.filter(index.amenities != "wifi"))) == ["3", "4"]

    def _walk(self, search: Search[ConformancePlaceIndex], size: int) -> list[str]:
        """All hit ids, fetched page by page with cursors."""
        seen: list[str] = []
        cursor = None
        for _ in range(10):
            results = search.page(1, size=size).after(cursor).execute()
            seen += [hit.id for hit in results]
            cursor = results.next_cursor
            if cursor is None:
                break
        return seen

    def test_cursor_pagination_walks_every_hit_once(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.PAGINATION_CURSOR)
        index = ConformancePlaceIndex
        for ordered in (
            search.order_by(index.price.desc()),
            search.order_by(index.kind.asc(), index.price.desc()),
            search.order_by(index.listed.asc()),
            search,
        ):
            everything = [hit.id for hit in ordered.page(1, size=10).execute()]
            assert self._walk(ordered, 1) == everything
            assert self._walk(ordered, 3) == everything

    def test_cursor_pagination_with_relevance(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.PAGINATION_CURSOR_BY_RELEVANCE, Feature.TEXT_MATCH)
        ranked = search.query("sea")
        everything = [hit.id for hit in ranked.page(1, size=10).execute()]
        assert self._walk(ranked, 1) == everything

    def test_cursor_pagination_ordered_by_boosts_alone(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(
            backend, Feature.PAGINATION_CURSOR_BY_RELEVANCE, Feature.RANKING_BOOST
        )
        boosted = search.boost(ConformancePlaceIndex.price)
        everything = [hit.id for hit in boosted.page(1, size=10).execute()]
        assert everything == ["2", "4", "1", "3"]
        assert self._walk(boosted, 1) == everything
        assert self._walk(boosted, 3) == everything

    def test_cursor_pages_keep_the_total_and_facet_counts(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.PAGINATION_CURSOR, Feature.FACET_TERMS)
        index = ConformancePlaceIndex
        ordered = search.order_by(index.price.desc()).facet(index.kind.terms())
        first = ordered.page(1, size=2).execute()
        second = ordered.page(1, size=2).after(first.next_cursor).execute()
        assert [hit.id for hit in second] == ["1", "3"]
        assert second.total == first.total == 4
        counts = {b.value: b.count for b in second.facets[index.kind].buckets}
        assert counts == {"apartment": 2, "cabin": 1, "cottage": 1}

    def test_cursors_must_match_the_sort(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.PAGINATION_CURSOR)
        index = ConformancePlaceIndex
        cursor = (
            search.order_by(index.price.desc()).page(1, size=1).execute().next_cursor
        )
        with pytest.raises(InvalidCursor):
            search.order_by(index.price.asc()).after(cursor).page(1, size=1).execute()
        with pytest.raises(InvalidCursor):
            search.after("not a cursor")

    def test_typed_documents_round_trip(
        self, search: Search[ConformancePlaceIndex]
    ) -> None:
        index = ConformancePlaceIndex
        doc = search.filter(index.kind == "cottage").execute().hits[0].doc
        assert doc.title == "Seaside cottage"
        assert doc.price == 120
        assert doc.listed == dt.date(2026, 1, 5)
        assert doc.amenities == ["wifi", "garden"]
        assert doc.location == GeoPoint(52.37, 4.89)
        assert doc.embedding == (0.9, 0.1, 0.0)

    def test_terms_facet(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.FACET_TERMS)
        index = ConformancePlaceIndex
        results = search.facet(index.kind.terms()).execute()
        buckets = [(b.value, b.count) for b in results.facets[index.kind].buckets]
        assert buckets[0] == ("apartment", 2)
        assert sorted(buckets[1:]) == [("cabin", 1), ("cottage", 1)]

    def test_disjunctive_facet(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.FACET_TERMS, Feature.FACET_DISJUNCTIVE)
        index = ConformancePlaceIndex
        results = search.facet(index.kind.terms(multi=True).select("cabin")).execute()
        assert [hit.id for hit in results] == ["3"]
        buckets = {
            b.value: (b.count, b.selected) for b in results.facets[index.kind].buckets
        }
        assert buckets == {
            "apartment": (2, False),
            "cabin": (1, True),
            "cottage": (1, False),
        }

    def test_facet_selection_narrows_other_facets(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.FACET_TERMS, Feature.FACET_DISJUNCTIVE)
        index = ConformancePlaceIndex
        results = search.facet(
            index.amenities.terms().select("garden"), index.kind.terms(multi=True)
        ).execute()
        kinds = {b.value: b.count for b in results.facets[index.kind].buckets}
        assert kinds == {"cabin": 1, "cottage": 1}

    def test_facet_value_search(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.FACET_SEARCH)
        index = ConformancePlaceIndex

        def values(search: Search[ConformancePlaceIndex], field, prefix: str):
            return [(b.value, b.count) for b in search.facet_values(field, prefix)]

        assert sorted(values(search, index.kind, "c")) == [("cabin", 1), ("cottage", 1)]
        assert values(search, index.kind, "AP") == [("apartment", 2)]
        assert values(search, index.amenities, "fire") == [("fireplace", 1)]
        assert values(search, index.kind, "x") == []
        assert values(search, index.kind, "  ") == []
        # Counted within the search's text and filters.
        sea = ConformancePlaceIndex.search("sea").using(backend.alias)
        assert values(sea, index.kind, "c") == [("cottage", 1)]
        garden = search.filter(index.amenities == "garden")
        assert values(garden, index.kind, "a") == []
        # The field's own selection doesn't hide its values; others' do.
        chosen = search.facet(index.kind.terms(multi=True).select("cabin"))
        assert values(chosen, index.kind, "ap") == [("apartment", 2)]
        other = search.facet(index.amenities.terms().select("wifi"))
        assert sorted(values(other, index.kind, "c")) == [("cottage", 1)]

    @pytest.fixture
    def products(
        self, backend: BaseBackend
    ) -> Iterator[Search[ConformanceProductIndex]]:
        index = ConformanceProductIndex
        backend.setup(index)
        backend.clear(index).wait()
        backend.upsert(index, index.prepare_many(PRODUCTS)).wait()
        yield index.search().using(backend.alias)
        backend.clear(index).wait()

    def test_object_and_nested_fields(
        self, products: Search[ConformanceProductIndex]
    ) -> None:
        index = ConformanceProductIndex

        def found(search: Search[ConformanceProductIndex]) -> list[str]:
            return sorted(hit.id for hit in search.execute())

        assert found(products.filter(index.author.country == "nl")) == ["1"]
        assert found(products.filter(index.variants.color == "red")) == ["1", "2"]
        assert found(products.filter(index.variants.stock > 4)) == ["2"]
        assert found(products.filter(index.variants.color.exists())) == ["1", "2"]
        assert found(products.query("trails")) == ["1"]
        ordered = products.filter(index.author.name.exists()).order_by(
            index.author.name.desc()
        )
        assert [hit.id for hit in ordered.execute()] == ["2", "1"]
        facets = products.facet(
            index.author.country.terms(), index.variants.color.terms()
        ).execute()
        countries = {
            b.value: b.count for b in facets.facets[index.author.country].buckets
        }
        colors = {b.value: b.count for b in facets.facets[index.variants.color].buckets}
        assert countries == {"nl": 1, "us": 1}
        assert colors == {"red": 2, "blue": 2}
        docs = {hit.id: hit.doc for hit in products.execute()}
        author = docs["1"].author
        assert author is not None
        assert (author.name, author.country) == ("Ann Lee", "nl")
        assert docs["3"].author is None
        assert [(v.color, v.size, v.stock) for v in docs["2"].variants] == [
            ("red", "S", 5),
            ("blue", "M", 2),
        ]
        assert docs["3"].variants == []

    def test_nested_match_within_one_element(
        self, backend: BaseBackend, products: Search[ConformanceProductIndex]
    ) -> None:
        _requires(backend, Feature.FILTER_NESTED)
        variants = ConformanceProductIndex.variants

        def found(search: Search[ConformanceProductIndex]) -> list[str]:
            return sorted(hit.id for hit in search.execute())

        red_medium = variants.match((variants.color == "red") & (variants.size == "M"))
        assert found(products.filter(red_medium)) == ["1"]
        # Two separate filters may match different variants.
        both = products.filter(variants.color == "red", variants.size == "M")
        assert found(both) == ["1", "2"]
        in_stock_blue = variants.match(
            (variants.color == "blue") & (variants.stock > 0)
        )
        assert found(products.filter(in_stock_blue)) == ["2"]
        either = variants.match(
            (variants.color == "blue")
            & (variants.size.any_of(["S", "XL"]) | (variants.stock >= 9))
        )
        assert found(products.filter(either)) == ["1"]

    def test_nested_match_tells_which_elements_matched(
        self, backend: BaseBackend, products: Search[ConformanceProductIndex]
    ) -> None:
        _requires(backend, Feature.FILTER_NESTED)
        variants = ConformanceProductIndex.variants
        red = variants.match((variants.color == "red") & (variants.stock > 2))
        results = products.filter(red).execute()
        matched = {hit.id: hit.matched["variants"] for hit in results}
        assert {
            key: [(v.color, v.stock) for v in value] for key, value in matched.items()
        } == {
            "1": [("red", 3)],
            "2": [("red", 5)],
        }
        first = next(hit for hit in results if hit.id == "2")
        assert first.to_json()["matched"] == {"variants": [0]}
        # Not under an or: a hit there may be for the other reason.
        loose = products.filter(
            red | (ConformanceProductIndex.author.country == "x")
        ).execute()
        assert all(not hit.matched for hit in loose)

    def test_facets_pick_within_one_element(
        self, backend: BaseBackend, products: Search[ConformanceProductIndex]
    ) -> None:
        _requires(backend, Feature.FILTER_NESTED, Feature.FACET_TERMS)
        variants = ConformanceProductIndex.variants

        def picked(colors: list[str], sizes: list[str]) -> Any:
            return (
                products.pick_within(variants)
                .facet(
                    variants.color.terms(multi=True).select(*colors),
                    variants.size.terms(multi=True).select(*sizes),
                )
                .execute()
            )

        # Separately, "red" and "M" find both; within one variant, only 1.
        loose = products.facet(
            variants.color.terms(multi=True).select("red"),
            variants.size.terms(multi=True).select("M"),
        ).execute()
        assert sorted(hit.id for hit in loose) == ["1", "2"]
        results = picked(["red"], ["M"])
        assert [hit.id for hit in results] == ["1"]
        assert [(v.color, v.size) for v in results.hits[0].matched["variants"]] == [
            ("red", "M")
        ]
        colors = {
            b.value: (b.count, b.selected)
            for b in results.facets[variants.color].buckets
        }
        # Counted with "M" held within one variant, its own selection left out.
        assert colors == {"red": (1, True), "blue": (1, False)}
        sizes = {
            b.value: (b.count, b.selected)
            for b in results.facets[variants.size].buckets
        }
        # With "red" held: product 1's red variant is M, product 2's is S.
        assert sizes == {"M": (1, True), "S": (1, False)}
        assert picked(["blue"], ["S"]).total == 1
        assert picked(["blue"], ["XL"]).total == 0

    def test_picked_facets_count_with_the_other_facets_selections(
        self, backend: BaseBackend, products: Search[ConformanceProductIndex]
    ) -> None:
        _requires(backend, Feature.FILTER_NESTED, Feature.FACET_TERMS)
        index = ConformanceProductIndex
        variants = index.variants
        results = (
            products.pick_within(variants)
            .facet(
                variants.color.terms(multi=True).select("red"),
                variants.size.terms(multi=True),
                index.author.country.terms().select("nl"),
            )
            .execute()
        )
        assert [hit.id for hit in results] == ["1"]
        # Only product 1 is by an author from "nl": its red variant is M.
        sizes = {b.value: b.count for b in results.facets[variants.size].buckets}
        assert sizes == {"M": 1}
        colors = {b.value: b.count for b in results.facets[variants.color].buckets}
        assert colors == {"red": 1, "blue": 1}

    def test_nested_values_sort_and_filter_by_their_smallest_and_largest(
        self, backend: BaseBackend, products: Search[ConformanceProductIndex]
    ) -> None:
        stock = ConformanceProductIndex.variants.stock
        lowest_first = products.filter(stock.min().exists()).order_by(stock.min().asc())
        assert [hit.id for hit in lowest_first.execute()] == ["1", "2"]
        highest_first = products.filter(stock.max().exists()).order_by(
            stock.max().desc()
        )
        assert [hit.id for hit in highest_first.execute()] == ["2", "1"]
        assert [hit.id for hit in products.filter(stock.max() >= 5).execute()] == ["2"]

    def test_periods_cover_overlap_and_lie_within(
        self, backend: BaseBackend, products: Search[ConformanceProductIndex]
    ) -> None:
        _requires(backend, Feature.FILTER_NESTED)
        on_sale = ConformanceProductIndex.on_sale

        def found(node: Node) -> list[str]:
            return sorted(hit.id for hit in products.filter(node).execute())

        july = dt.date(2027, 7, 1)
        assert found(on_sale.covers(july.replace(day=6), july.replace(day=9))) == [
            "1",
            "2",
        ]
        assert found(on_sale.covers(july.replace(day=8), july.replace(day=12))) == ["2"]
        # Two periods with a gap between them don't cover it together.
        assert found(on_sale.covers(july.replace(day=8), dt.date(2027, 8, 5))) == []
        assert found(on_sale.overlaps(july.replace(day=15), july.replace(day=25))) == [
            "2"
        ]
        assert found(on_sale.overlaps(july.replace(day=25), dt.date(2027, 8, 2))) == [
            "1"
        ]
        assert found(on_sale.within(july, july.replace(day=31))) == ["1", "2"]
        assert found(on_sale.within(july.replace(day=2), july.replace(day=31))) == ["2"]
        august = products.filter(on_sale.covers(dt.date(2027, 8, 10))).execute()
        assert [(p.start, p.end) for p in august.hits[0].matched["on_sale"]] == [
            (dt.date(2027, 8, 1), dt.date(2027, 8, 31))
        ]
        soonest = products.filter(on_sale.start.min().exists()).order_by(
            on_sale.start.min().asc()
        )
        assert [hit.id for hit in soonest.execute()] == ["1", "2"]

    def test_nested_match_with_negation(
        self, backend: BaseBackend, products: Search[ConformanceProductIndex]
    ) -> None:
        _requires(backend, Feature.FILTER_NESTED)
        variants = ConformanceProductIndex.variants

        def found(search: Search[ConformanceProductIndex]) -> list[str]:
            return sorted(hit.id for hit in search.execute())

        red_medium = variants.match((variants.color == "red") & (variants.size == "M"))
        try:
            not_medium = variants.match(
                (variants.color == "red") & ~(variants.size == "M")
            )
            assert found(products.filter(not_medium)) == ["2"]
            assert found(products.exclude(red_medium)) == ["2", "3"]
        except UnsupportedFeature as error:
            pytest.skip(str(error))

    def test_snapshot_pages_ignore_later_writes(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.PAGINATION_SNAPSHOT)
        index = ConformancePlaceIndex
        ordered = search.order_by(index.price.asc()).snapshot().page(1, size=2)
        first = ordered.execute()
        assert [hit.id for hit in first] == ["3", "1"]
        cursor = first.next_cursor
        assert cursor is not None
        # Between pages: a new place that would sort next, and a deleted one.
        added = {**PLACES[0], "id": 99, "price": 130}
        backend.upsert(index, [index.prepare(added)]).wait()
        backend.delete(index, ["2"]).wait()
        second = ordered.after(cursor).execute()
        assert [hit.id for hit in second] == ["4", "2"]
        assert second.spec.snapshot is not None
        backend.close_snapshot(second.spec.snapshot)
        # Without a snapshot, the same walk sees the writes.
        live = search.order_by(index.price.asc()).page(1, size=2)
        assert [hit.id for hit in live.after(live.execute().next_cursor).execute()] == [
            "99",
            "4",
        ]

    def test_scan_returns_every_hit(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.PAGINATION_CURSOR)
        index = ConformancePlaceIndex
        scanned = [hit.id for hit in search.order_by(index.price.asc()).scan(size=3)]
        assert scanned == ["3", "1", "4", "2"]
        assert sorted(hit.id for hit in search.scan(size=3)) == ["1", "2", "3", "4"]
        filtered = search.filter(index.kind == "apartment").order_by(index.price.desc())
        assert [hit.id for hit in filtered.scan(size=1)] == ["2", "4"]

        async def collect() -> list[str]:
            return [
                hit.id async for hit in search.order_by(index.price.asc()).ascan(size=2)
            ]

        assert asyncio.run(collect()) == ["3", "1", "4", "2"]

    def test_scan_keeps_ticked_facet_values(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.PAGINATION_CURSOR, Feature.FACET_TERMS)
        index = ConformancePlaceIndex
        apartments = search.facet(index.kind.terms().select("apartment")).order_by(
            index.price.asc()
        )
        assert [hit.id for hit in apartments.scan(size=1)] == ["4", "2"]
        if backend.features.has(Feature.FACET_RANGES):
            cheap = search.facet(
                index.price.ranges([(None, 130), (130, None)]).select((None, 130))
            )
            assert sorted(
                hit.id for hit in cheap.order_by(index.price.asc()).scan(size=1)
            ) == ["1", "3"]

        async def collect() -> list[str]:
            return [hit.id async for hit in apartments.ascan(size=1)]

        assert asyncio.run(collect()) == ["4", "2"]

    def test_engine_embedding(self, backend: BaseBackend, alias: str) -> None:
        if not os.environ.get("SIFT_TEST_ENGINE_EMBEDDING"):
            pytest.skip("set SIFT_TEST_ENGINE_EMBEDDING=1 (downloads a model)")
        index = ConformanceStoryIndex
        if "meaning" not in backend.engine_embedded(index):
            pytest.skip(f"{alias} doesn't embed in the engine")
        backend.setup(index)
        backend.clear(index).wait()
        backend.upsert(index, index.prepare_many(STORIES, embed=False)).wait(120)
        search = index.search().using(alias)
        nearest = search.query(index.meaning.nearest_text("a sleepy feline", k=2))
        assert sorted(hit.id for hit in nearest.execute()) == ["cat", "kitten"]
        mixed = search.hybrid(
            "markets", index.meaning.nearest_text("finance news"), semantic_ratio=0.5
        )
        assert mixed.execute().hits[0].id == "market"
        backend.clear(index).wait()

    def test_synonyms_and_stopwords(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        """Native engines get the rules on setup; the others, rewritten queries."""
        from sift.query import rewrite, stopwords, synonyms

        index = ConformancePlaceIndex
        registered = list(rewrite.rewriters)
        rules = synonyms.parse(["flat, apartment"])
        synonyms.rules.use(lambda _: rules)
        stopwords.rules.use(lambda _: frozenset({"quiet"}))
        try:
            backend.setup(index)  # pushes the rules to native engines
            assert ids(search.query("flat")) == ["4"], "flat finds apartments"
            both = Match("quiet cabin", operator=Operator.AND)
            assert ids(search.query(both)) == ["3"], "quiet is left out"
        finally:
            synonyms.rules.source = None
            stopwords.rules.source = None
            rewrite.rewriters[:] = registered
            backend.setup(index)

    def test_only_some_fields(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        index = ConformancePlaceIndex
        results = search.query("cabin").only(index.title, index.kind).execute()
        (hit,) = results.hits
        assert (hit.doc.title, hit.doc.kind) == ("Forest cabin", "cabin")
        assert hit.doc.body is None and hit.doc.price is None
        if backend.features.has(Feature.RESULTS_HIGHLIGHT):
            marked = search.query("forest").only(index.kind).highlight(index.body)
            assert "forest" in marked.execute().hits[0].highlights["body"][0].lower()
        if backend.features.has(Feature.PAGINATION_CURSOR):
            ordered = (
                search.order_by(index.price.asc()).only(index.title).page(1, size=2)
            )
            first = ordered.execute()
            second = ordered.after(first.next_cursor).execute()
            assert [hit.id for hit in [*first, *second]] == ["3", "1", "4", "2"]

    def test_only_object_and_nested_fields(
        self, products: Search[ConformanceProductIndex]
    ) -> None:
        index = ConformanceProductIndex
        docs = {hit.id: hit.doc for hit in products.only(index.variants).execute()}
        assert docs["1"].author is None and docs["1"].title is None
        assert [v.color for v in docs["1"].variants] == ["red", "blue"]
        named = {hit.id: hit.doc for hit in products.only(index.author.name).execute()}
        author = named["1"].author
        assert author is not None
        assert (author.name, author.country) == ("Ann Lee", None)

    def test_configured_and_added_fields(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        """Configuration changes fields and adds some, on every backend."""
        index = ConformancePlaceIndex
        settings = IndexSettings(
            fields={
                "body": FieldSettings(searchable=False),
                "kind": FieldSettings(label="Type"),
            },
            added=(
                AddedField(
                    "color",
                    "keyword",
                    "extras",
                    "color",
                    facetable=True,
                    filterable=True,
                ),
                AddedField(
                    "beds", "integer", "extras", "beds", filterable=True, sortable=True
                ),
                AddedField(
                    "moods", "keyword", "extras", "tags", many=True, filterable=True
                ),
            ),
        )
        configuration.use(lambda configured: settings if configured is index else None)
        try:
            backend.setup(index)
            backend.upsert(index, index.prepare_many(PLACES)).wait()
            assert index.get_field("kind").label == "Type"
            # body isn't searched any more: only a title matches.
            assert ids(search.query("garden")) == []
            assert ids(search.query("forest")) == ["3"]
            if backend.features.has(Feature.FACET_TERMS):
                colors = search.facet(index.field("color").terms()).execute()
                counts = {b.value: b.count for b in colors.facets["color"].buckets}
                assert counts == {"red": 2, "blue": 1}
            assert sorted(ids(search.filter(color="red"))) == ["1", "3"]
            assert sorted(ids(search.filter(beds__gte=2))) == ["1", "3"]
            assert sorted(ids(search.filter(moods="quiet"))) == ["1", "3"]
            roomy = search.filter(beds__gte=1).order_by(index.field("beds").desc())
            assert ids(roomy) == ["3", "1", "2"]
            hit = search.filter(DocumentIds(("1",))).execute().hits[0]
            assert (hit.doc.color, hit.doc.beds, hit.doc.moods) == (
                "red",
                2,
                ["quiet", "family"],
            )
            fourth = search.filter(DocumentIds(("4",))).execute().hits[0]
            assert fourth.doc.beds is None, "a value that doesn't fit is left out"
        finally:
            configuration.use(None)
            backend.setup(index)

    def test_grouped_values(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        """Grouped values are stored with the documents: exact counts, a
        document with two values in one group counted once."""
        _requires(backend, Feature.FACET_TERMS)
        index = ConformancePlaceIndex
        retreat = ValueGroup("Retreat", values=("Garden",), contains=("fireplace",))
        settings = IndexSettings(groupings={"amenities": Grouping((retreat,))})
        configuration.use(lambda configured: settings if configured is index else None)
        try:
            backend.setup(index)
            backend.upsert(index, index.prepare_many(PLACES)).wait()
            grouped = index.field("amenities_grouped")
            results = search.facet(
                grouped.terms(multi=True).select("Retreat")
            ).execute()
            assert sorted(hit.id for hit in results) == ["1", "3"]
            counts = {
                b.value: (b.count, b.selected)
                for b in results.facets["amenities_grouped"].buckets
            }
            assert counts == {"Retreat": (2, True), "wifi": (2, False)}, (
                "place 3 has a garden and a fireplace: one Retreat"
            )
            hit = search.filter(DocumentIds(("1",))).execute().hits[0]
            assert hit.doc.amenities == ["wifi", "garden"], "the raw values stay"
        finally:
            configuration.use(None)
            backend.setup(index)

    def test_variants(self, backend: BaseBackend, alias: str) -> None:
        """A variant stores its field's value its own way: the title as one
        exact value to filter and sort by, and as words to complete as
        someone types, next to the plain title."""
        _requires(backend, Feature.TEXT_MATCH)
        index = ConformanceTitledIndex
        backend.setup(index)
        backend.clear(index).wait()
        backend.upsert(index, index.prepare_many(TITLED)).wait()
        try:
            search = index.search().using(alias)
            exact = search.filter(index.title_exact == "Copper kettle")
            assert [hit.id for hit in exact.execute()] == ["kettle"]
            ordered = search.order_by(index.title_exact.asc()).execute()
            assert [hit.id for hit in ordered] == ["kettle", "pan", "stand"]
            hit = exact.execute().hits[0]
            assert hit.doc.title_exact == "Copper kettle"
            assert hit.doc.tag_words == ["stainless steel"]
            words = search.query(Match("steel", fields=(index.tag_words.boosted(1),)))
            assert [hit.id for hit in words.execute()] == ["kettle"]
            # A text variant reads like its field wherever it's stored, and
            # hits show it, whether sift or the engine filled it
            # (Feature.INDEXING_NATIVE_VARIANTS).
            titled = search.query(
                Match("stand", fields=(index.title_words.boosted(1),))
            )
            found = titled.execute()
            assert [hit.id for hit in found] == ["stand"]
            assert found.hits[0].doc.title_words == "Kettle stand"
            only = titled.only(index.title_words).execute().hits[0]
            assert only.doc.title_words == "Kettle stand"
            if backend.features.has(Feature.RESULTS_HIGHLIGHT):
                marked = titled.highlight(index.title_words).execute().hits[0]
                (fragment,) = marked.highlights["title_words"]
                assert "<mark>stand</mark>" in fragment.lower()
            if backend.features.has(Feature.TEXT_AUTOCOMPLETE):
                typed = Autocomplete("cop", fields=(index.title_typed.boosted(1),))
                found = search.query(typed).execute()
                assert sorted(hit.id for hit in found) == ["kettle", "pan"]
        finally:
            backend.clear(index).wait()

    def test_translations(self, backend: BaseBackend, alias: str) -> None:
        """Translated fields are read in the search's language: Dutch text,
        filters and facets read the Dutch fields, and a product without a
        Dutch title is found and shown through the English one."""
        _requires(backend, Feature.TEXT_MATCH, Feature.FACET_TERMS)
        index = ConformanceTranslatedIndex
        backend.setup(index)
        backend.clear(index).wait()
        backend.upsert(index, index.prepare_many(TRANSLATED)).wait()
        try:
            dutch = index.search().using(alias).language("nl")
            # "koperen": no English word near it, even on typo-tolerant engines.
            found = dutch.query("koperen").execute()
            assert [hit.id for hit in found] == ["kettle"]
            assert found.hits[0].doc.title == "Koperen ketel"
            lamp = dutch.query("lamp").execute()
            assert [hit.doc.title for hit in lamp] == ["Garden lamp"]
            english = index.search().using(alias).language("en")
            assert english.query("koperen").execute().total == 0
            kitchen = dutch.filter(index.category == "Keuken").execute()
            assert [hit.id for hit in kitchen] == ["kettle"]
            facets = dutch.facet(index.category.terms()).execute().facets
            assert {b.value for b in facets[index.category].buckets} == {
                "Keuken",
                "Tuin",
            }
        finally:
            backend.clear(index).wait()

    def test_partitions(self, backend: BaseBackend, alias: str) -> None:
        """A partitioned index is an index per partition: each stores its
        own documents, under a name of its own, and searches read one."""
        _requires(backend, Feature.TEXT_MATCH)
        index = ConformancePartitionedIndex
        parts = index.partitions()
        for part in parts:
            backend.setup(part)
            backend.clear(part).wait()
        rows = [
            {"id": "kettle", "title_en": "Copper kettle", "title_nl": "Koperen ketel"}
        ]
        for part in parts:
            backend.upsert(part, part.prepare_many(rows)).wait()
        try:
            search = index.search().using(alias)
            dutch = search.partition("nl").query("koperen").execute()
            assert [hit.doc.title for hit in dutch] == ["Koperen ketel"]
            assert search.partition("en").query("koperen").execute().total == 0
            assert search.language("nl").query("koperen").execute().total == 1
        finally:
            for part in parts:
                backend.clear(part).wait()

    def test_dimensions(self, backend: BaseBackend, alias: str) -> None:
        """A value per customer group: each group's price filters and sorts,
        a group without its own price has the default's."""
        from sift.schema import dimensions

        dimensions.register("customer_group", _GroupPrices())
        index = ConformancePricedIndex
        try:
            backend.setup(index)
            backend.clear(index).wait()
            rows = [
                {
                    "id": "kettle",
                    "name": "Kettle",
                    "prices": {"retail": 40, "wholesale": 30},
                },
                {"id": "lamp", "name": "Lamp", "prices": {"retail": 25}},
            ]
            backend.upsert(index, index.prepare_many(rows)).wait()
            wholesale = index.search().using(alias).for_keys(customer_group="wholesale")
            cheap = wholesale.filter(index.price < 28).execute()
            assert [hit.id for hit in cheap] == ["lamp"]
            ordered = wholesale.order_by(index.price.desc()).execute()
            assert [hit.id for hit in ordered] == ["kettle", "lamp"]
            assert ordered.hits[0].doc.price == 30
            retail = index.search().using(alias).filter(index.price < 28).execute()
            assert [hit.id for hit in retail] == ["lamp"]
        finally:
            backend.clear(index).wait()
            dimensions.register("customer_group", None)

    def test_profiles(self, backend: BaseBackend, alias: str) -> None:
        """Profiles choose what a kind of search reads: the main one the
        title and tag words, the typing one prefixes of the title."""
        _requires(backend, Feature.TEXT_MATCH, Feature.TEXT_AUTOCOMPLETE)
        index = ConformanceTitledIndex
        backend.setup(index)
        backend.clear(index).wait()
        backend.upsert(index, index.prepare_many(TITLED)).wait()
        try:
            search = index.search().using(alias)
            steel = search.query("steel").execute()
            assert [hit.id for hit in steel] == ["kettle"], "main reads tag words"
            assert not search.query("cop").execute().total, "main: whole words"
            typed = search.query("cop", profile=index.typing).execute()
            assert sorted(hit.id for hit in typed) == ["kettle", "pan"]
            by_name = search.query("cop", profile="typing").execute()
            assert by_name.total == 2
            # Mixed: the title as words and its variant as you type, on every
            # engine (one query over both, where an engine takes one).
            either = search.query("kettle", profile=index.either).execute()
            assert sorted(hit.id for hit in either) == ["kettle", "stand"]
            started = search.query("cop", profile=index.either).execute()
            assert sorted(hit.id for hit in started) == ["kettle", "pan"]
        finally:
            backend.clear(index).wait()

    def test_text_in_its_language(self, backend: BaseBackend, alias: str) -> None:
        """Dutch stemming: "katten" (cats) finds "kat" (cat). (Stemmers
        differ per engine: PostgreSQL's keeps "fietsen" and "fiets" apart.)"""
        _requires(backend, Feature.TEXT_LANGUAGE, Feature.TEXT_STEMMING)
        index = ConformanceDutchIndex
        backend.setup(index)
        backend.clear(index).wait()
        backend.upsert(index, index.prepare_many(DUTCH)).wait()
        found = index.search("katten").using(alias).execute()
        assert [hit.id for hit in found] == ["cat"]
        backend.clear(index).wait()

    def test_custom_analyzers(self, backend: BaseBackend, alias: str) -> None:
        """Prefixes are stored, not searched: "lam" finds lamp, not lantern."""
        _requires(backend, Feature.TEXT_ANALYZERS)
        index = ConformanceTypingIndex
        backend.setup(index)
        backend.clear(index).wait()
        backend.upsert(index, index.prepare_many(TYPED)).wait()
        search = index.search().using(alias)
        assert [hit.id for hit in search.query("lam").execute()] == ["lamp"]
        assert sorted(hit.id for hit in search.query("la").execute()) == [
            "lamp",
            "lantern",
        ]
        stages = backend.explain(PRESETS["search_as_you_type"], "Lamp")
        assert stages[-1].tokens == ("la", "lam", "lamp")
        searched = backend.explain(
            PRESETS["search_as_you_type"], "Lamp", searching=True
        )
        assert searched[-1].tokens == ("lamp",)
        backend.clear(index).wait()

    def test_preset_examples_hold(self, backend: BaseBackend) -> None:
        """The admin shows each preset's example; the engine must agree."""
        _requires(backend, Feature.TEXT_ANALYZERS)
        for preset in PRESETS.values():
            assert preset.example is not None, f"{preset.name} has no example"
            stored, query = preset.example
            kept = set(backend.explain(preset, stored)[-1].tokens)
            searched = backend.explain(preset, query, searching=True)[-1].tokens
            assert set(searched) <= kept, (preset.name, searched, kept)

    def test_histograms(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.FACET_HISTOGRAM)
        index = ConformancePlaceIndex
        results = search.facet(
            index.price.histogram(interval=100),
            index.listed.histogram(interval=CalendarInterval.MONTH),
        ).execute()
        prices = {b.value: b.count for b in results.facets[index.price].buckets}
        months = {b.value: b.count for b in results.facets[index.listed].buckets}
        assert prices == {0: 1, 100: 2, 200: 1}
        assert months == {
            dt.date(2026, 1, 1): 1,
            dt.date(2026, 2, 1): 2,
            dt.date(2026, 3, 1): 1,
        }

    def test_histograms_count_within_the_picked_values(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.FACET_HISTOGRAM)
        index = ConformancePlaceIndex
        results = search.facet(
            index.kind.terms().select("apartment"),
            index.price.histogram(interval=100),
        ).execute()
        prices = {b.value: b.count for b in results.facets[index.price].buckets}
        assert prices == {100: 1, 200: 1}

    def test_async_searches_make_the_same_follow_up_requests(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        # Histograms and pins can take requests after (or before) the search.
        _requires(backend, Feature.FACET_HISTOGRAM, Feature.FACET_STATS)
        index = ConformancePlaceIndex
        faceted = search.facet(
            index.listed.histogram(interval=CalendarInterval.MONTH),
            index.price.stats(),
        )
        if backend.features.has(Feature.RANKING_PINNED):
            faceted = faceted.query(Pinned(("3",), Everything()))
        expected = faceted.execute()
        results = asyncio.run(faceted.aexecute())
        assert [hit.id for hit in results] == [hit.id for hit in expected]
        assert results.total == expected.total
        assert results.facets == expected.facets
        assert results.facets[index.price].stats == Stats(90, 200)

    def test_selected_ranges(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        """Picked ranges narrow the hits and the other facets; a multi-select
        range facet keeps counting its other ranges, so several can be picked."""
        _requires(backend, Feature.FACET_RANGES)
        _requires(backend, Feature.FACET_DISJUNCTIVE)
        index = ConformancePlaceIndex
        bands = [(None, 100), (100, 150), (150, None)]
        prices = index.price.ranges(bands, multi=True)
        picked = search.facet(
            prices.select((None, 100), (150, None)),
            index.kind.terms(multi=True),
        )
        results = picked.execute()
        assert sorted(hit.id for hit in results) == ["2", "3", "4"]
        assert [
            (b.value, b.count, b.selected) for b in results.facets[index.price].buckets
        ] == [((None, 100), 1, True), ((100, 150), 1, False), ((150, None), 2, True)]
        kinds = {b.value: b.count for b in results.facets[index.kind].buckets}
        assert kinds == {"apartment": 2, "cabin": 1}, "narrowed by the picked ranges"
        both = search.facet(
            prices.select((None, 100), (150, None)),
            index.kind.terms(multi=True).select("apartment"),
        )
        results = asyncio.run(both.aexecute())
        assert sorted(hit.id for hit in results) == ["2", "4"]
        assert [b.count for b in results.facets[index.price].buckets] == [0, 0, 2], (
            "the range counts follow the other facets' picks"
        )
        single = search.facet(index.price.ranges(bands).select((None, 100))).execute()
        assert [(b.count, b.selected) for b in single.facets[index.price].buckets] == [
            (1, True),
            (0, False),
            (0, False),
        ], "not multi: its own pick narrows it"

    def test_range_facets(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.FACET_RANGES)
        index = ConformancePlaceIndex
        results = search.facet(
            index.price.ranges([(None, 100), (100, 150), (150, None)], stats=True),
            index.listed.ranges(
                [(None, dt.date(2026, 2, 1)), (dt.date(2026, 2, 1), None)]
            ),
        ).execute()
        prices = results.facets[index.price]
        assert [(b.value, b.count) for b in prices.buckets] == [
            ((None, 100), 1),
            ((100, 150), 1),
            ((150, None), 2),
        ]
        assert prices.stats == Stats(90, 200)
        listed = [(b.value, b.count) for b in results.facets[index.listed].buckets]
        assert listed == [
            ((None, dt.date(2026, 2, 1)), 1),
            ((dt.date(2026, 2, 1), None), 3),
        ]
        narrowed = search.filter(index.kind == "apartment").facet(index.price.stats())
        assert narrowed.execute().facets[index.price].stats == Stats(150, 200)
        dates = search.facet(index.listed.stats()).execute().facets[index.listed]
        assert dates.stats == Stats(dt.date(2026, 1, 5), dt.date(2026, 3, 1))

    def test_highlight_marks_terms(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.TEXT_MATCH, Feature.RESULTS_HIGHLIGHT)
        index = ConformancePlaceIndex
        hit = search.query("cabin").highlight(index.title).execute().hits[0]
        assert any("<mark>cabin</mark>" in f.lower() for f in hit.highlights["title"])

    def test_highlight_snippets(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.TEXT_MATCH, Feature.RESULTS_HIGHLIGHT)
        index = ConformancePlaceIndex
        body = "quiet words " * 40 + "a hidden lake nearby " + "more words " * 40
        backend.upsert(
            index, [index.prepare({**PLACES[2], "id": 6, "body": body})]
        ).wait()
        results = search.query("lake").highlight(
            index.body, snippets=Snippets(size=60, count=2)
        )
        hit = next(hit for hit in results.execute() if hit.id == "6")
        (fragment,) = hit.highlights["body"]
        assert "<mark>lake</mark>" in fragment.lower()
        assert fragment.startswith("…") and fragment.endswith("…")
        assert len(fragment) < 100

    def test_highlights_escape_indexed_markup(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.TEXT_MATCH, Feature.RESULTS_HIGHLIGHT)
        index = ConformancePlaceIndex
        hostile = {**PLACES[2], "id": 5, "title": "<img src=x onerror=alert(1)> cabin"}
        backend.upsert(index, [index.prepare(hostile)]).wait()
        results = search.query("cabin").filter(index.price == 90)
        hit = next(h for h in results.highlight(index.title).execute() if h.id == "5")
        (fragment,) = hit.highlights["title"]
        assert "<img" not in fragment
        assert "&lt;img" in fragment
        assert "<mark>cabin</mark>" in fragment.lower()

    def test_async_execute(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.TEXT_MATCH)
        results = asyncio.run(search.query("loft").aexecute())
        assert [hit.id for hit in results] == ["2"]
        # A second event loop: async clients mustn't outlive their loop.
        index = ConformancePlaceIndex
        faceted = search.query("sea").facet(index.kind.terms())
        again = asyncio.run(faceted.filter(index.price >= 150).aexecute())
        assert sorted(hit.id for hit in again) == ["2", "4"]
        assert {b.value: b.count for b in again.facets[index.kind].buckets} == {
            "apartment": 2
        }

    def test_async_close_lets_later_searches_reconnect(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        async def search_then_close() -> int:
            total = (await search.aexecute()).total
            await backend.aclose()
            return total

        assert asyncio.run(search_then_close()) == 4
        assert asyncio.run(search.aexecute()).total == 4

    def test_results_survive_pickling(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        """Results must pickle, so result caches (e.g. Django's) can store them."""
        index = ConformancePlaceIndex
        results = search.query("sea").facet(index.kind.terms()).execute()
        restored = pickle.loads(pickle.dumps(results))
        assert [hit.id for hit in restored] == [hit.id for hit in results]
        assert restored.hits[0].doc.title == results.hits[0].doc.title
        assert restored.facets[index.kind].buckets == results.facets[index.kind].buckets

    def test_writes_are_visible_after_wait(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        index = ConformancePlaceIndex
        backend.delete(index, ["1", "2"]).wait()
        assert sorted(ids(search)) == ["3", "4"]
        updated = {**PLACES[2], "price": 999}
        backend.upsert(index, [index.prepare(updated)]).wait()
        assert ids(search.filter(index.price == 999)) == ["3"]
        backend.clear(index).wait()
        assert search.execute().total == 0

    def test_rebuild_swaps_documents_in_one_step(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.INDEXING_ATOMIC_REBUILD)
        index = ConformancePlaceIndex
        rebuild = backend.start_rebuild(index)
        rebuild.upsert([index.prepare({**PLACES[0], "id": 9, "title": "New"})]).wait()
        assert search.execute().total == 4, "old documents stay searchable meanwhile"
        rebuild.promote()
        assert ids(search) == ["9"]

    def test_writes_during_a_rebuild_survive_the_swap(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.INDEXING_ATOMIC_REBUILD)
        index = ConformancePlaceIndex
        rebuild = backend.start_rebuild(index)
        rebuild.upsert([index.prepare(PLACES[0]), index.prepare(PLACES[1])]).wait()
        # As another process would: find the rebuild in the backend's storage.
        backend.forget_rebuild_checks()
        backend.upsert(index, [index.prepare({**PLACES[2], "price": 95})]).wait()
        backend.forget_rebuild_checks()
        backend.delete(index, ["2"]).wait()
        rebuild.promote()
        assert sorted(ids(search)) == ["1", "3"]
        assert ids(search.filter(ConformancePlaceIndex.price == 95)) == ["3"]
        backend.forget_rebuild_checks()
        assert backend.rebuilding(index) is None

    def test_aborted_rebuild_leaves_the_index_alone(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.INDEXING_ATOMIC_REBUILD)
        index = ConformancePlaceIndex
        rebuild = backend.start_rebuild(index)
        rebuild.upsert([index.prepare({**PLACES[0], "id": 9})]).wait()
        rebuild.abort()
        assert search.execute().total == 4
        again = backend.start_rebuild(index)
        again.upsert([index.prepare(PLACES[1])]).wait()
        again.promote()
        assert ids(search) == ["2"]

    def test_a_second_rebuild_is_refused_while_one_runs(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.INDEXING_ATOMIC_REBUILD)
        index = ConformancePlaceIndex
        running = backend.start_rebuild(index)
        try:
            with pytest.raises(RebuildRunning, match="force=True"):
                backend.start_rebuild(index)
            forced = backend.start_rebuild(index, force=True)
            forced.upsert([index.prepare(PLACES[3])]).wait()
            forced.promote()
        except BaseException:
            running.abort()
            raise
        assert ids(search) == ["4"]

    def test_async_writes_are_visible_once_awaited(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        index = ConformancePlaceIndex

        async def write() -> None:
            await backend.asetup(index)
            await (await backend.adelete(index, ["1", "2"]))
            assert sorted(ids(search)) == ["3", "4"]
            updated = {**PLACES[2], "price": 999}
            await (await backend.aupsert(index, [index.prepare(updated)]))
            assert ids(search.filter(index.price == 999)) == ["3"]
            await (await backend.aclear(index))

        asyncio.run(write())
        assert search.execute().total == 0

    def test_async_rebuild_keeps_writes_made_meanwhile(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        _requires(backend, Feature.INDEXING_ATOMIC_REBUILD)
        index = ConformancePlaceIndex

        async def rebuild() -> None:
            staged = await backend.astart_rebuild(index)
            await (await staged.aupsert([index.prepare(PLACES[0])]))
            backend.forget_rebuild_checks()
            await (await backend.aupsert(index, [index.prepare(PLACES[1])]))
            assert search.execute().total == 4, "the old documents stay meanwhile"
            await staged.apromote()

        asyncio.run(rebuild())
        assert sorted(ids(search)) == ["1", "2"]

    def test_indexing_runs_async_too(
        self, alias: str, search: Search[ConformancePlaceIndex]
    ) -> None:
        index = ConformancePlaceIndex
        sizes: list[int] = []

        async def index_places() -> None:
            for result in await indexing.arebuild(
                index, PLACES[:3], using=[alias], batch_size=2, progress=sizes.append
            ):
                await result
            for result in await indexing.adelete(index, ["1"], using=[alias]):
                await result
            for result in await indexing.aupdate(index, PLACES[3:], using=[alias]):
                await result

        asyncio.run(index_places())
        assert sizes == [2, 1]
        assert sorted(ids(search)) == ["2", "3", "4"]

    @pytest.fixture
    def tricky(self, backend: BaseBackend) -> Iterator[Search[ConformanceTrickyIndex]]:
        index = ConformanceTrickyIndex
        backend.setup(index)
        backend.clear(index).wait()
        documents = [
            index.prepare({"id": doc_id, "title": value, "label": value})
            for doc_id, value in TRICKY.items()
        ]
        backend.upsert(index, documents).wait()
        yield index.search().using(backend.alias).page(1, size=len(TRICKY) + 10)
        backend.clear(index).wait()

    def test_tricky_values_are_stored_and_filtered_exactly(
        self, tricky: Search[ConformanceTrickyIndex]
    ) -> None:
        label = ConformanceTrickyIndex.label
        assert {hit.id: hit.doc.label for hit in tricky.execute()} == TRICKY
        for doc_id, value in TRICKY.items():
            assert ids(tricky.filter(label == value)) == [doc_id], value[:40]
            others = sorted(ids(tricky.exclude(label == value)))
            assert others == sorted(set(TRICKY) - {doc_id}), value[:40]
        pair = ["a) || (id:=x", "c++"]
        found = ids(tricky.filter(label.any_of(TRICKY[key] for key in pair)))
        assert sorted(found) == sorted(pair)
        everything = ids(tricky.filter(label.any_of(TRICKY.values())))
        assert sorted(everything) == sorted(TRICKY)

    def test_tricky_values_match_by_prefix(
        self, backend: BaseBackend, tricky: Search[ConformanceTrickyIndex]
    ) -> None:
        _requires(backend, Feature.FILTER_STARTSWITH)
        label = ConformanceTrickyIndex.label
        for doc_id, value in TRICKY.items():
            prefix = value[:6]
            assert doc_id in ids(tricky.filter(label.startswith(prefix))), prefix

    def test_tricky_values_are_facet_values(
        self, backend: BaseBackend, tricky: Search[ConformanceTrickyIndex]
    ) -> None:
        _requires(backend, Feature.FACET_TERMS, Feature.FACET_DISJUNCTIVE)
        label = ConformanceTrickyIndex.label
        facet = label.terms(size=len(TRICKY), multi=True)

        def shown(value: str) -> str:
            return value[:255]  # Typesense cuts facet values to 255 characters

        results = tricky.facet(facet).execute()
        counts = {shown(b.value): b.count for b in results.facets[label].buckets}
        assert counts == {shown(value): 1 for value in TRICKY.values()}
        for doc_id, value in TRICKY.items():
            chosen = tricky.facet(facet.select(value)).execute()
            assert [hit.id for hit in chosen] == [doc_id], value[:40]
            buckets = chosen.facets[label].buckets
            assert [shown(b.value) for b in buckets if b.selected] == [shown(value)]

    def test_tricky_text_is_searched_as_words(
        self, backend: BaseBackend, tricky: Search[ConformanceTrickyIndex]
    ) -> None:
        _requires(backend, Feature.TEXT_MATCH)
        for doc_id, value in TRICKY.items():
            if any(char.isalnum() for char in value):
                assert doc_id in ids(tricky.query(value)), value[:40]
        # Syntax is read as words, never as syntax: nothing matches everything.
        for text in ["*:*", "*", "x AND y", "NOT x", 'x" OR "1"="1', "-x"]:
            for node in (Match(text), Autocomplete(text)):
                if node.requires and not backend.features.has(node.requires):
                    continue
                assert len(ids(tricky.query(node))) < len(TRICKY), (node, text)
        # Sift's own search syntax: words, phrases and -exclusions only.
        if backend.features.has(Feature.TEXT_USER_SYNTAX):
            assert ids(tricky.query(UserQuery('"x" AND y'))) == ["x AND y"]
            excluded = ids(tricky.query(UserQuery("x -AND")))
            assert "x AND y" not in excluded and "NOT x" in excluded
        every_word = Match("NOT x", operator=Operator.AND)
        assert "NOT x" in ids(tricky.query(every_word))
        assert ids(tricky.query(Match("salt NOT x", operator=Operator.AND))) == []

    def test_tricky_ids_filter_pin_and_delete(
        self, backend: BaseBackend, tricky: Search[ConformanceTrickyIndex]
    ) -> None:
        chosen = ("a) || (id:=x", 'x" OR "1"="1', "{!terms f=id}1", "*:*")
        assert sorted(ids(tricky.filter(DocumentIds(chosen)))) == sorted(chosen)
        rest = sorted(ids(tricky.exclude(DocumentIds(chosen))))
        assert rest == sorted(set(TRICKY) - set(chosen))
        if backend.features.has(Feature.RANKING_PINNED):
            pinned = ids(tricky.query(Pinned(chosen[::-1], Everything())))
            assert pinned[:4] == list(chosen[::-1])
        backend.delete(ConformanceTrickyIndex, list(chosen)).wait()
        assert sorted(ids(tricky)) == sorted(set(TRICKY) - set(chosen))

    def test_pins_may_repeat_and_run_past_a_hundred(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        """Elasticsearch's pinned query refuses both; a repeat keeps its first place."""
        _requires(backend, Feature.RANKING_PINNED)
        repeated = search.query(Pinned(("3", "2", "3"), Everything()))
        assert ids(repeated)[:2] == ["3", "2"]
        many = ("4", *(f"missing-{n}" for n in range(120)))
        assert ids(search.query(Pinned(many, Everything())))[0] == "4"

    def test_ids_an_engine_cant_filter_by_are_refused_and_still_deleted(
        self, backend: BaseBackend, tricky: Search[ConformanceTrickyIndex]
    ) -> None:
        """Typesense's id filter can't express some ids (``*``, backticks,
        spaces at either end): filtering by them is refused, deleting works."""
        index = ConformanceTrickyIndex
        odd = ["*", " padded ", "back`tick", "a,b", "slash\\"]
        documents = [
            index.prepare({"id": doc_id, "title": "odd", "label": "odd"})
            for doc_id in odd
        ]
        backend.upsert(index, documents).wait()
        for doc_id in odd:
            try:
                found = ids(tricky.filter(DocumentIds((doc_id,))))
            except UnsupportedFeature as refusal:
                assert "document id" in str(refusal)
            else:
                assert found == [doc_id], doc_id
        backend.delete(index, odd).wait()
        assert sorted(ids(tricky)) == sorted(TRICKY)

    def test_empty_strings_are_values_or_refused(
        self, backend: BaseBackend, tricky: Search[ConformanceTrickyIndex]
    ) -> None:
        """Typesense matches string filters by their words; a blank value
        has none, so filtering by it is refused."""
        index = ConformanceTrickyIndex
        backend.upsert(
            index, [index.prepare({"id": "empty", "title": "", "label": ""})]
        ).wait()
        for condition, expected in (
            (index.label == "", ["empty"]),
            (index.label.any_of([""]), ["empty"]),
            (index.label.any_of(["", "c++"]), ["c++", "empty"]),
        ):
            try:
                found = ids(tricky.filter(condition))
            except UnsupportedFeature as refusal:
                assert "blank" in str(refusal)
            else:
                assert sorted(found) == expected, condition

    def test_words_keep_their_combining_marks(
        self, backend: BaseBackend, tricky: Search[ConformanceTrickyIndex]
    ) -> None:
        """Hindi vowel signs and combining accents (i, then U+0308) are part
        of their words, as engines analyse them."""
        index = ConformanceTrickyIndex
        texts = {"hindi": "हिन्दी पाठ", "accent": "nai\u0308ve re\u0301sume\u0301"}
        backend.upsert(
            index,
            [
                index.prepare({"id": doc_id, "title": text, "label": text})
                for doc_id, text in texts.items()
            ],
        ).wait()
        for doc_id, text in texts.items():
            for word in text.split():
                assert ids(tricky.query(Match(f"{word} zzz"))) == [doc_id], word
                every = Match(word, operator=Operator.AND)
                assert ids(tricky.query(every)) == [doc_id], word
        if backend.features.has(Feature.FACET_SEARCH):
            # Meilisearch's facet search matches values by their start.
            for text in texts.values():
                first = text.split()[0]
                found = [b.value for b in tricky.facet_values(index.label, first)]
                assert found == [text], first

    def test_long_queries_find_documents_with_every_word(
        self, backend: BaseBackend, tricky: Search[ConformanceTrickyIndex]
    ) -> None:
        """SQLite joins a lookup per word it must find; it allows 64 joins."""
        index = ConformanceTrickyIndex
        words = [f"word{n}" for n in range(80)]
        text = " ".join(words)
        backend.upsert(
            index, [index.prepare({"id": "wordy", "title": text, "label": "wordy"})]
        ).wait()
        assert ids(tricky.query(Match(text, operator=Operator.AND))) == ["wordy"]
        if backend.features.has(Feature.TEXT_AUTOCOMPLETE):
            assert ids(tricky.query(Autocomplete(text[:-1]))) == ["wordy"]

    def test_ids_too_long_for_the_engine_are_refused_before_writing(
        self, backend: BaseBackend, tricky: Search[ConformanceTrickyIndex]
    ) -> None:
        """Elasticsearch and OpenSearch take ids of up to 512 bytes."""
        index = ConformanceTrickyIndex
        long_id = "é" * 400
        batch = [
            index.prepare({"id": doc_id, "title": "long", "label": "long"})
            for doc_id in ("short", long_id)
        ]
        try:
            backend.upsert(index, batch).wait()
        except DocumentError as refusal:
            assert "id" in str(refusal)
            assert "short" not in ids(tricky), "nothing of the batch is written"
        else:
            found = ids(tricky.filter(index.label == "long"))
            assert sorted(found) == sorted(["short", long_id])
        backend.delete(index, ["short", long_id]).wait()
        assert sorted(ids(tricky)) == sorted(TRICKY)

    def test_nul_characters_round_trip_or_are_refused_before_writing(
        self, backend: BaseBackend, tricky: Search[ConformanceTrickyIndex]
    ) -> None:
        """PostgreSQL can't store the NUL character in text or JSON."""
        index = ConformanceTrickyIndex
        value = "nul\x00byte"
        batch = [
            index.prepare({"id": "fine", "title": "fine", "label": "fine"}),
            index.prepare({"id": "nul", "title": "nul", "label": value}),
        ]
        try:
            backend.upsert(index, batch).wait()
        except DocumentError as refusal:
            assert "NUL" in str(refusal) and "label" in str(refusal)
            assert "fine" not in ids(tricky), "nothing of the batch is written"
        else:
            found = {hit.id: hit.doc.label for hit in tricky.execute()}
            assert found["nul"] == value and found["fine"] == "fine"
            assert ids(tricky.filter(index.label == value)) == ["nul"]

    def test_keyword_values_past_the_engines_term_limit_are_kept(
        self, backend: BaseBackend, tricky: Search[ConformanceTrickyIndex]
    ) -> None:
        """Lucene refuses terms over 32766 bytes; Elasticsearch and OpenSearch
        keep longer keyword values without indexing them (``ignore_above``)."""
        index = ConformanceTrickyIndex
        value = "東" * 12000  # 36000 bytes
        backend.upsert(
            index, [index.prepare({"id": "huge", "title": "huge", "label": value})]
        ).wait()
        assert {hit.id: hit.doc.label for hit in tricky.execute()}["huge"] == value
        assert ids(tricky.query(Match("huge"))) == ["huge"]

    def test_pins_of_missing_documents_leave_no_gap(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        """Typesense keeps a pinned place for an id it doesn't find."""
        _requires(backend, Feature.RANKING_PINNED)
        for pins in (("missing", "3", "2"), ("3", "missing", "2")):
            found = ids(search.query(Pinned(pins, Everything())))
            assert found[:2] == ["3", "2"], pins
            assert sorted(found[2:]) == ["1", "4"], pins
            with_text = ids(search.query(Pinned(pins, Match("sea"))))
            assert with_text[:2] == ["3", "2"], pins

    def test_undeclared_features_raise(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        index = ConformancePlaceIndex
        probes = {
            Feature.TEXT_FUZZY: search.query(Fuzzy("cotage")),
            Feature.TEXT_PHRASE: search.query(Phrase("sea view")),
            Feature.FILTER_STARTSWITH: search.filter(index.kind.startswith("c")),
            Feature.FACET_HISTOGRAM: search.facet(index.price.histogram(interval=10)),
            Feature.FACET_RANGES: search.facet(index.price.ranges([(None, 100)])),
            Feature.FACET_STATS: search.facet(index.price.stats()),
            Feature.RESULTS_HIGHLIGHT: search.query("sea").highlight(index.title),
            Feature.VECTOR_NEAREST: search.query(index.embedding.nearest((1, 0, 0))),
        }
        for feature, probe in probes.items():
            if not backend.features.has(feature):
                with pytest.raises(UnsupportedFeature):
                    probe.execute()
