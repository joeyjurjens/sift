"""Search profiles: which fields a kind of search reads, how much each
counts, and how each matches.

Storing a value (a field and its variants) and searching it are separate
choices. The same title can be read by the main search as stemmed words,
by autocomplete as prefixes of a variant, and by a code lookup not at all:

    class ProductIndex(Index):
        title = TextField(language="en")
        title_typed = TextField(variant_of="title", autocomplete=True)
        sku = KeywordField(searchable=True)
        sku_parts = TextField(variant_of="sku")

        main = Profile(Searched(title, 3), Searched(sku, 10), description)
        typing = Profile(Searched(title_typed, match=Matching.PREFIX))

    ProductIndex.search("copper kettle")                    # the "main" profile
    ProductIndex.search().query("cop", profile=ProductIndex.typing)

An index without a ``main`` profile searches its searchable fields with
their boosts, and one without an ``autocomplete`` profile completes on its
``autocomplete=True`` fields, as before profiles existed.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from python_sift.exceptions import ConfigurationError
from python_sift.query.nodes import (
    Autocomplete,
    FieldBoost,
    Fuzzy,
    Match,
    Node,
    Operator,
    Or,
    Phrase,
    TextNode,
)

if TYPE_CHECKING:
    from python_sift.schema.fields import Field
    from python_sift.schema.index import Index

MAIN = "main"
"""The profile plain text searches use."""
AUTOCOMPLETE = "autocomplete"
"""The profile ``Autocomplete`` queries without fields use."""


class Matching(StrEnum):
    """How a profile's field matches the typed text."""

    WORDS = "words"
    """Any of the words, ranked by how well they match."""
    PREFIX = "prefix"
    """Every word, the last one as the start of a word: as someone types."""
    FUZZY = "fuzzy"
    """Words, forgiving typos."""
    PHRASE = "phrase"
    """The words together, in order."""


class Words(StrEnum):
    """How many of the typed words a result needs, where fields match words."""

    ANY = "any"
    """Any of them; results with more of them rank higher."""
    ALL = "all"
    """Every one of them."""
    ALL_BUT_ONE = "all_but_one"
    """Every one but one, so one stray word doesn't empty the results."""
    MOST = "most"
    """Three in four of them, rounded down."""

    def options(self) -> dict[str, Any]:
        """The ``Match`` options this asks for."""
        return {
            Words.ANY: {},
            Words.ALL: {"operator": Operator.AND},
            Words.ALL_BUT_ONE: {"at_least": -1},
            Words.MOST: {"at_least": 0.75},
        }[self]


_NODES: dict[Matching, type[TextNode]] = {
    Matching.PREFIX: Autocomplete,
    Matching.FUZZY: Fuzzy,
    Matching.PHRASE: Phrase,
}


@dataclass(frozen=True)
class Searched:
    """One field a profile reads, with its weight and way of matching."""

    field: "Field[Any] | str"
    boost: float = 1.0
    match: Matching = Matching.WORDS

    @property
    def name(self) -> str:
        return self.field if isinstance(self.field, str) else self.field.name


class Profile:
    """What one kind of search reads; see the module docs."""

    name: str = ""

    def __init__(
        self,
        *fields: "Field[Any] | FieldBoost | Searched",
        label: str = "",
        description: str = "",
        words: Words | str = Words.ANY,
        relax: bool = False,
    ) -> None:
        """``words`` and ``relax`` apply to fields matched by their words
        (``Matching.WORDS``): how many of the typed words a result needs,
        and whether to leave words out from the end when nothing has
        enough of them (``Match.at_least``, ``Match.relax``)."""
        if not fields:
            raise ConfigurationError("A profile reads at least one field.")
        self.entries = tuple(_entry(item) for item in fields)
        self.label = label
        self.description = description
        self.words = Words(words)
        self.relax = relax

    @classmethod
    def of(cls, name: str, entries: tuple[Searched, ...], **kwargs: Any) -> "Profile":
        profile = cls(*entries, **kwargs)
        profile.name = name
        return profile

    def __set_name__(self, owner: type, name: str) -> None:
        if not self.name:
            self.name = name

    def node(self, text: str, *, prefix_last: bool = False) -> Node:
        """The query for ``text``: one per way of matching, any of them
        matching, their scores adding up. ``prefix_last`` matches the last
        word as a prefix too where fields match words (``Match``)."""
        groups: dict[Matching, list[FieldBoost]] = {}
        for entry in self.entries:
            groups.setdefault(entry.match, []).append(
                FieldBoost(entry.name, entry.boost)
            )
        nodes = [
            Match(
                text,
                fields=tuple(boosts),
                prefix_last=prefix_last,
                relax=self.relax,
                **self.words.options(),
            )
            if match is Matching.WORDS
            else _NODES[match](text, fields=tuple(boosts))
            for match, boosts in groups.items()
        ]
        return nodes[0] if len(nodes) == 1 else Or(tuple(nodes))

    def check(self, owner: str, fields: Mapping[str, "Field[Any]"]) -> None:
        for entry in self.entries:
            declared = fields.get(entry.name)
            if declared is None:
                raise ConfigurationError(
                    f"{owner}'s profile {self.name!r} reads {entry.name!r}, "
                    "which isn't a field."
                )
            if not declared.searchable:
                raise ConfigurationError(
                    f"{owner}'s profile {self.name!r} reads {entry.name}, which "
                    "isn't searchable; declare it with searchable=True."
                )
            if entry.boost <= 0:
                raise ConfigurationError(
                    f"{owner}'s profile {self.name!r}: {entry.name}'s boost "
                    "must be above 0."
                )

    def __repr__(self) -> str:
        return (
            f"<Profile {self.name or '?'}: {', '.join(e.name for e in self.entries)}>"
        )


def _entry(item: "Field[Any] | FieldBoost | Searched") -> Searched:
    if isinstance(item, Searched):
        return item
    if isinstance(item, FieldBoost):
        return Searched(item.field, item.boost)
    return Searched(item, getattr(item, "boost", 1.0))


def defaults(
    searchable: tuple[FieldBoost, ...], completing: tuple[FieldBoost, ...]
) -> dict[str, Profile]:
    """The profiles of an index that declares none of its own."""
    found: dict[str, Profile] = {}
    if searchable:
        found[MAIN] = Profile.of(
            MAIN, tuple(Searched(b.field, b.boost) for b in searchable)
        )
    if completing:
        found[AUTOCOMPLETE] = Profile.of(
            AUTOCOMPLETE,
            tuple(Searched(b.field, b.boost, Matching.PREFIX) for b in completing),
        )
    return found


def for_index(index: type["Index"]) -> dict[str, Profile]:
    """``index``'s search profiles: its own, and ``main`` and
    ``autocomplete`` made from its fields where it declares none, then
    those configured outside the code (``configuration.ProfileSettings``),
    which replace the code's of the same name."""
    return {
        **defaults(index.searchable_fields(), _marked_autocomplete(index)),
        **index._profiles,
        **configured(index),
    }


def configured(index: type["Index"]) -> dict[str, Profile]:
    """``index``'s profiles as configured outside the code."""
    from python_sift import configuration

    settings = configuration.settings_for(index)
    if settings is None or not settings.profiles:
        return {}
    # Profiles may name a translated field by its own name.
    fields = {**index.get_fields(), **index._translated}
    found = {}
    for name, given in settings.profiles.items():
        # Entries that no longer fit (a field removed, or no longer
        # searched) are left out rather than breaking every search.
        entries = tuple(
            entry
            for entry in given.entries
            if (declared := fields.get(entry.name)) is not None
            and declared.searchable
            and entry.boost > 0
        )
        if entries:
            found[name] = Profile.of(
                name,
                entries,
                label=given.label,
                description=given.description,
                words=given.words,
                relax=given.relax,
            )
    return found


def declared(index: type["Index"], name: str) -> Profile | None:
    """The profile ``name`` as configured, else as the code declares it;
    ``None`` where only the default made from the fields would be."""
    return configured(index).get(name) or index._profiles.get(name)


def autocomplete_fields(index: type["Index"]) -> tuple[FieldBoost, ...]:
    """Fields ``Autocomplete`` uses by default: the ``autocomplete``
    profile's, else those declared ``autocomplete=True``, else every
    searchable one."""
    found = declared(index, AUTOCOMPLETE)
    if found is not None:
        return tuple(FieldBoost(e.name, e.boost) for e in found.entries)
    return _marked_autocomplete(index) or index.searchable_fields()


def _marked_autocomplete(index: type["Index"]) -> tuple[FieldBoost, ...]:
    from python_sift.schema.fields import TextField

    return tuple(
        FieldBoost(name, field.boost)
        for name, field in index.get_fields().items()
        if isinstance(field, TextField) and field.autocomplete
    )
