"""The conformance suite's indexes and the documents loaded into them."""

import datetime as dt

from python_sift.query.profiles import Matching, Profile, Searched
from python_sift.schema.attributes import Attributes
from python_sift.schema.fields import (
    DateField,
    DateTimeField,
    FloatField,
    GeoPoint,
    GeoPointField,
    IntegerField,
    KeywordField,
    ListField,
    TextField,
    VectorField,
)
from python_sift.schema.index import Index
from python_sift.schema.objects import NestedField, Object, ObjectField
from python_sift.schema.partitions import Partitions
from python_sift.schema.periods import Period
from python_sift.schema.translations import Translate
from python_sift.text.analysis import PRESETS
from python_sift.text.normalizers import Normalizer, Remove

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
    stock = IntegerField(filterable=True, sortable=True, facetable=True)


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


class ConformanceRouteIndex(Index):
    """Words that start alike, for the last word typed as a prefix."""

    title = TextField()

    class Meta:
        name = "sift_conformance_routes"


ROUTES = [
    # The whole word in the longer title: it must still rank first.
    {"id": "train", "title": "The slow night train over the mountains to Vienna"},
    {"id": "training", "title": "Training runs in the mountains"},
    {"id": "trail", "title": "A mountain trail"},
    {"id": "walks", "title": "Walks with Lars Henriksen and Zoë"},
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


class ConformanceCodedIndex(Index):
    """Codes typed with or without their separators: a keyword variant that
    drops them, read by text searches as a whole value."""

    title = TextField()
    reference = KeywordField(filterable=True)
    reference_match = KeywordField(
        variant_of="reference",
        searchable=True,
        normalizer=Normalizer("lowercase", Remove(" -/.")),
    )

    main = Profile(title, Searched(reference_match, 5))
    typing = Profile(title, Searched(reference_match, 5, match=Matching.PREFIX))

    class Meta:
        name = "sift_conformance_coded"


CODED = [
    {"id": "clamp", "title": "Hose clamp", "reference": "221-2411"},
    {"id": "long", "title": "Hose clamp, long", "reference": "221-2499"},
    # The code's parts as words of a title: a loose match, never first.
    {"id": "kit", "title": "Kit of 221 parts in 2411 boxes", "reference": "2273-204"},
    {"id": "bell", "title": "Bicycle bell", "reference": "AB 12/3"},
]


class ConformanceTranslatedIndex(Index):
    """Every language in one document (``sift.Translate``)."""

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
    """A price per customer group (``python_sift.schema.dimensions``)."""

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


class ConformanceEventIndex(Index):
    """Moments stored in several time zones."""

    starts = DateTimeField(filterable=True, facetable=True, sortable=True)

    class Meta:
        name = "sift_conformance_events"


_CET = dt.timezone(dt.timedelta(hours=1))
_EST = dt.timezone(dt.timedelta(hours=-5))
EVENTS: list[dict[str, object]] = [
    # 08:00 UTC
    {"id": "opening", "starts": dt.datetime(2026, 3, 1, 9, tzinfo=_CET)},
    {"id": "talk", "starts": dt.datetime(2026, 3, 1, 10, tzinfo=dt.UTC)},
    # 01:00 UTC the next day
    {"id": "party", "starts": dt.datetime(2026, 3, 2, 20, tzinfo=_EST)},
]


class ConformanceTrickyIndex(Index):
    title = TextField()
    label = KeywordField(filterable=True, facetable=True)

    class Meta:
        name = "sift_conformance_tricky"
