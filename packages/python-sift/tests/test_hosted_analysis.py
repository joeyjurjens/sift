"""Fields with an analyzer on engines that only filter on its tokens."""

import asyncio
from collections.abc import Iterable
from dataclasses import replace
from typing import Any

import pytest

import python_sift as sift
from python_sift.backends.base.handler import backends
from python_sift.backends.hosted import analysis
from python_sift.backends.meilisearch import compiler as meilisearch
from python_sift.backends.memory import MemoryBackend
from python_sift.backends.typesense import compiler as typesense
from python_sift.exceptions import BackendError, UnsupportedFeature
from python_sift.query.nodes import DocumentIds, Node, transform
from python_sift.testing.base import aids, ids
from python_sift.text.analysis import PRESETS, Analyzer, Step

_FILTERED = {sift.Feature.TEXT_ANALYZERS, sift.Feature.TEXT_KEYWORD_VALUES}


class HostedBackend(MemoryBackend):
    """Memory, taking token filters as the hosted engines do."""

    family = "meilisearch"
    features = replace(
        MemoryBackend.features,
        supported=MemoryBackend.features.supported - _FILTERED,
        emulated=MemoryBackend.features.emulated | _FILTERED,
    )

    def __init__(self, alias: str, params: Any) -> None:
        super().__init__(alias, params)
        self.requests: list[Any] = []

    def _execute(self, index, spec):
        self.requests.append(spec)

        def resolved(node: Node) -> Node:
            if not isinstance(node, analysis.Token):
                return node
            key = analysis.key(node.value)
            return DocumentIds(
                tuple(
                    doc_id
                    for doc_id, data in self.documents(index).items()
                    for keys in [
                        analysis.attributes(index, sift.Document(doc_id, data))
                    ]
                    if any(
                        kept.startswith(key) if node.prefix else kept == key
                        for kept in keys[analysis.attribute(node.field)]
                    )
                )
            )

        filters = tuple(transform(node, resolved) for node in spec.filters)
        return super()._execute(index, replace(spec, filters=filters))


class ToolIndex(sift.Index):
    code = sift.TextField(
        analyzer=Analyzer(
            "codes", Step("whitespace"), (Step("word_parts"), Step("lowercase"))
        )
    )
    name = sift.TextField(analyzer=PRESETS["search_as_you_type"])
    about = sift.TextField(analyzer=PRESETS["language"])
    shade = sift.TextField(analyzer=PRESETS["exact_insensitive"])
    notes = sift.TextField()

    class Meta:
        name = "hosted_tools"


def tool(key: str, **values: str) -> dict[str, str]:
    empty = dict.fromkeys(("code", "name", "about", "shade", "notes"), "")
    return {**empty, "id": key, **values}


TOOLS = [
    tool("joined", code="DeskLamp-40W", name="Desk lamp", shade="Dark Grey"),
    tool("apart", code="Bulb 40 W", name="Lamp desk", shade="Grey"),
    tool("spread", code="40 cm W", name="Lampshade", about="The lamps for a garden"),
    tool("other", code="Chair", name="Chair", about="Running gardens", notes="dark"),
]


def load(search_backends: dict[str, Any], rows: Iterable[dict[str, str]]):
    path = f"{__name__}.HostedBackend"
    search_backends["hosted"] = {"BACKEND": path}
    prepared = list(ToolIndex.prepare_many(rows))
    for alias in ("hosted", "default"):
        backends[alias].upsert(ToolIndex, prepared)
    return ToolIndex.search().using("hosted")


@pytest.fixture
def tools(search_backends) -> sift.Search[ToolIndex]:
    return load(search_backends, TOOLS)


def requests(search: sift.Search[ToolIndex]) -> list[Any]:
    backend = search.get_backend()
    assert isinstance(backend, HostedBackend)
    return backend.requests


def every(text: str, field: Any, **options: Any) -> sift.Match:
    fields = (field.boosted(1),)
    return sift.Match(text, fields, operator=sift.Operator.AND, **options)


code, name, about = ToolIndex.code, ToolIndex.name, ToolIndex.about


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        (every("40W bulb", code), {"apart"}),
        (every("desk-lamp", code), {"joined"}),
        (sift.Match("desk chair", (name.boosted(1),)), {"joined", "apart", "other"}),
        (sift.Autocomplete("desk la", (name.boosted(1),)), {"joined", "apart"}),
        (sift.Autocomplete("desk-la", (code.boosted(1),)), {"joined"}),
        (sift.Autocomplete("lamps", (about.boosted(1),)), {"spread"}),
        (every("the garden", about), {"spread", "other"}),
        (every("garden lam", about, prefix_last=True), {"spread"}),
        (sift.Match("the", (about.boosted(1),)), set()),
        (every("dark grey", ToolIndex.shade), {"joined"}),
        (every("dark", ToolIndex.shade), set()),
    ],
)
def test_filters_find_what_memory_finds(tools, query, expected):
    assert set(ids(tools.query(query))) == expected
    assert set(ids(tools.using("default").query(query))) == expected
    assert set(asyncio.run(aids(tools.query(query)))) == expected


def test_every_word_is_one_request(tools):
    fields = [name]
    assert ids(tools.query(sift.Match("desk lamp", (name.boosted(1),)))) != []
    requests(tools).clear()
    assert ids(tools.query(every("desk lamp", name)).only(*fields)) != []
    (request,) = requests(tools)
    assert request.query is None
    assert request.fields == ("name",)


def test_a_whole_word_ranks_above_one_it_starts(tools):
    typing = sift.Match("lamp", (about.boosted(1),), prefix_last=True)
    rows = [tool("started", about="Lampooning"), tool("whole", about="Old lamps")]
    backends["hosted"].upsert(ToolIndex, list(ToolIndex.prepare_many(rows)))
    found = tools.query(typing).filter(DocumentIds(("started", "whole")))
    assert ids(found) == ["whole", "started"]


def test_words_are_dropped_until_something_is_found(tools):
    assert ids(tools.query(every("40W bulb absent", code))) == []
    relaxed = every("40W bulb absent", code, relax=True)
    assert ids(tools.query(relaxed)) == ["apart"]
    assert asyncio.run(aids(tools.query(relaxed))) == ["apart"]
    fields = (name.boosted(1), ToolIndex.notes.boosted(1))
    mixed = sift.Match(
        "desk lamp absent", fields, operator=sift.Operator.AND, relax=True
    )
    assert sorted(ids(tools.query(mixed))) == ["apart", "joined"]


def test_filters_compile_for_both_engines():
    node = analysis.Analyzed("", (code.boosted(1),), source=every("AB-1 x", code))
    analyzer = ToolIndex.get_field("code").analyzer
    assert analyzer is not None
    (condition,) = analysis.FieldSearch(node, analyzer, "hosted").whole
    keys = {word: analysis.key(word) for word in ("ab-1", "ab1", "ab", "1", "x")}
    meili = meilisearch.FilterCompiler(ToolIndex, "meili").compile(condition)
    types = typesense.FilterCompiler(ToolIndex, "typesense").compile(condition)
    for compiled in (meili, types):
        assert all(key in compiled for key in keys.values())
        assert compiled.count("(") == compiled.count(")")


def test_words_that_the_engine_cannot_place_are_found_apart(tools):
    # Tokens are filters: "40 cm W" has both as well.
    assert set(ids(tools.query(every("40W", code)))) == {"joined", "apart", "spread"}
    with pytest.raises(UnsupportedFeature, match="phrases"):
        ids(tools.query(sift.Phrase("desk lamp", (name.boosted(1),))))


def test_any_word_is_only_enough_when_nothing_has_them_all(tools):
    both = tools.query(sift.Match("desk lamp", (name.boosted(1),)))
    assert set(ids(both)) == {"joined", "apart"}
    assert len(requests(tools)) == 1
    either = tools.query(sift.Match("desk chair", (name.boosted(1),)))
    assert set(ids(either)) == {"joined", "apart", "other"}


def test_a_new_analyzer_reads_the_original_text_until_a_rebuild(tools, monkeypatch):
    backend = tools.get_backend()
    execute = backend._execute

    def pending(index: Any, spec: Any) -> Any:
        for node in (part for root in spec.filters for part in root.walk()):
            if isinstance(node, analysis.Token):
                raise BackendError(
                    f"Attribute `{analysis.attribute(node.field)}` is not filterable"
                )
        return execute(index, spec)

    monkeypatch.setattr(backend, "_execute", pending)
    fields = (name.boosted(1), ToolIndex.notes.boosted(1))
    assert set(ids(tools.query(sift.Match("chair dark", fields)))) == {"other"}


def test_a_pin_does_not_hide_the_matches_with_any_of_the_words(tools):
    either = sift.Match("desk chair", (name.boosted(1),))
    pinned = tools.query(sift.Pinned(("spread",), either))
    assert ids(pinned)[0] == "spread"
    assert set(ids(pinned)) == {"spread", "joined", "apart", "other"}


def test_long_tokens_that_start_alike_stay_apart(search_backends):
    start = "x" * 60
    rows = [tool("a", code=f"{start}a"), tool("b", code=f"{start}b")]
    search = load(search_backends, rows)
    assert ids(search.query(every(f"{start}b", code))) == ["b"]
    begun = search.query(sift.Autocomplete("x" * 20, (code.boosted(1),)))
    assert set(ids(begun)) == {"a", "b"}


def test_a_field_read_twice_is_left_to_the_engine_when_collapsing(tools):
    from python_sift.query import tiers

    words = (name.boosted(1),)
    query = sift.Match("lamp", words) | sift.Fuzzy("lamp", words)
    spec = replace(tools.query(query).rewritten(), collapse="name")
    backend = tools.get_backend()
    assert tiers.needed(backend, spec)
    assert not tiers.needed(backend, tiers._as_words(backend, spec))
