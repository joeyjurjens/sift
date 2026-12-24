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
from python_sift.query import minimum, stopwords
from python_sift.query.nodes import DocumentIds, Node, transform
from python_sift.testing.base import aids, ids
from python_sift.text.analysis import PRESETS, Analyzer, Step

_COUNTED = {
    sift.Feature.TEXT_ANALYZERS,
    sift.Feature.TEXT_KEYWORD_VALUES,
    sift.Feature.TEXT_MINIMUM_MATCH,
}


class HostedBackend(MemoryBackend):
    """Memory, taking token filters as the hosted engines do."""

    family = "meilisearch"
    features = replace(
        MemoryBackend.features,
        supported=MemoryBackend.features.supported - _COUNTED,
        emulated=MemoryBackend.features.emulated | _COUNTED,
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


def test_joined_tokens_span_their_parts_in_phrases(search_backends):
    search = load(search_backends, [tool("1", code="desk-lamp shade")])
    for alias in ("hosted", "default"):
        field = (code.boosted(1),)
        assert ids(search.using(alias).query(sift.Phrase("desklamp shade", field))) == [
            "1"
        ]
        assert ids(search.using(alias).query(sift.Phrase("desklamp lamp", field))) == []


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        (sift.Phrase("bulb 40 w", (code.boosted(1),)), {"apart"}),
        (every("40W", code), {"joined", "apart"}),
        (every("40W bulb", code), {"apart"}),
        (every("desk-lamp", code), {"joined"}),
        (sift.Match("40W chair", (code.boosted(1),), at_least=2), set()),
        (sift.Match("40W bulb chair", (code.boosted(1),), at_least=2), {"apart"}),
        (
            sift.Match("40W bulb chair", (code.boosted(1),)),
            {"joined", "apart", "other"},
        ),
        (sift.Phrase("desk lamp", (name.boosted(1),)), {"joined"}),
        (sift.Phrase("desk lamp", (code.boosted(1),)), {"joined"}),
        (sift.Phrase("bulb 40W", (code.boosted(1),)), {"apart"}),
        (sift.Phrase("lamp for a garden", (about.boosted(1),)), {"spread"}),
        (sift.Phrase("lamp garden", (about.boosted(1),)), set()),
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


@pytest.mark.parametrize(
    "query",
    [
        every("rare common", about),
        sift.Autocomplete("rare comm", (about.boosted(1),)),
        sift.Phrase("rare common", (about.boosted(1),)),
        sift.Match("rare common absent", (about.boosted(1),), at_least=2),
    ],
)
def test_words_are_filtered_together_when_each_has_too_many_matches(
    search_backends, monkeypatch, query
):
    monkeypatch.setattr(minimum, "MAX_HITS", 3)
    rows = [
        tool(f"{word}{n}", about=word) for word in ("rare", "common") for n in "123"
    ]
    search = load(search_backends, [*rows, tool("both", about="rare common")])
    assert ids(search.query(query)) == ["both"]
    # Any of the words would do here, and each has more matches than fit.
    either = search.query(sift.Match("rare common", (about.boosted(1),)))
    with pytest.raises(UnsupportedFeature, match="over 3 matches"):
        either.execute()
    with pytest.raises(UnsupportedFeature, match="over 3 matches"):
        asyncio.run(either.aexecute())


def test_every_word_is_one_request(tools):
    fields = [name]
    assert ids(tools.query(sift.Match("desk lamp", (name.boosted(1),)))) != []
    requests(tools).clear()
    assert ids(tools.query(every("desk lamp", name)).only(*fields)) != []
    (request,) = requests(tools)
    assert request.query is None
    assert request.fields == ("name",)


def test_the_original_text_is_only_read_where_order_matters(tools):
    shade = ToolIndex.shade
    ids(tools.query(every("lamp", name)).only(shade))
    ids(tools.query(sift.Phrase("desk lamp", (name.boosted(1),))).only(shade))
    assert [request.fields for request in requests(tools)] == [
        ("shade",),
        ("shade", "name"),
    ]


def test_a_whole_word_ranks_above_one_it_starts(tools):
    typing = sift.Match("lamp", (about.boosted(1),), prefix_last=True)
    rows = [tool("started", about="Lampooning"), tool("whole", about="Old lamps")]
    backends["hosted"].upsert(ToolIndex, list(ToolIndex.prepare_many(rows)))
    found = tools.query(typing).filter(DocumentIds(("started", "whole")))
    assert ids(found) == ["whole", "started"]


def test_more_of_the_words_rank_higher(tools):
    found = tools.query(sift.Match("chair 40W bulb", (code.boosted(1),))).execute()
    assert found.hits[0].id == "apart"
    assert all(hit.score is not None and hit.score <= 1 for hit in found)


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


def both(search: sift.Search[ToolIndex], query: Node) -> set[str]:
    found = search.query(query)
    assert sorted(asyncio.run(aids(found))) == sorted(ids(found))
    return set(ids(found))


def test_combined_queries_search_the_tokens_of_the_text_as_typed(
    search_backends, monkeypatch
):
    search = load(
        search_backends,
        [tool("whole", shade="The rose"), tool("part", shade="rose")],
    )
    monkeypatch.setattr(
        stopwords.rules, "source", lambda index, language: frozenset({"the"})
    )
    typed = sift.Match("the rose", (ToolIndex.shade.boosted(1),))
    assert both(search, typed) == {"whole"}
    assert both(search, ~typed) == {"part"}
    assert both(search, typed | sift.Match("absent", (name.boosted(1),))) == {"whole"}


def test_combined_queries_read_the_original_text_before_a_rebuild(tools, monkeypatch):
    backend = tools.get_backend()
    execute = backend._execute

    def pending(index: Any, spec: Any) -> Any:
        for node in (part for root in spec.filters for part in root.walk()):
            if isinstance(node, analysis.Token):
                raise BackendError(
                    f"Attribute `{analysis.attribute(node.field)}` is not filterable"
                )
        if isinstance(spec.query, sift.Match):
            # The engine reads several words as all of them.
            spec = replace(spec, query=replace(spec.query, operator=sift.Operator.AND))
        return execute(index, spec)

    monkeypatch.setattr(backend, "_execute", pending)
    either = sift.Match("lampshade chair", (name.boosted(1),))
    dark = sift.Match("dark", (ToolIndex.notes.boosted(1),))
    assert both(tools, either & ~dark) == {"spread"}
    assert both(tools, ~either) == {"joined", "apart"}
    assert both(tools, dark | ~either) == {"joined", "apart", "other"}


def test_a_profile_stays_one_when_relaxing_shortens_a_part(tools):
    typed = "desk lamp absent"
    profile = every(typed, name, relax=True) | sift.Fuzzy(
        typed, (ToolIndex.notes.boosted(1),)
    )
    requests(tools).clear()
    assert set(ids(tools.query(profile))) == {"joined", "apart"}
    texts = {spec.query.text for spec in requests(tools) if spec.query}
    assert texts == {typed}


def test_long_tokens_that_share_a_key_stay_apart(search_backends):
    start = "x" * 60
    rows = [tool("a", code=f"{start}a"), tool("b", code=f"{start}b")]
    search = load(search_backends, rows)
    assert ids(search.query(every(f"{start}b", code))) == ["b"]
    typing = sift.Autocomplete(f"{start}a", (code.boosted(1),))
    assert ids(search.query(typing)) == ["a"]


def test_filters_compile_for_both_engines():
    node = analysis.Analyzed("", (code.boosted(1),), source=every("AB-1 x", code))
    analyzer = ToolIndex.get_field("code").analyzer
    assert analyzer is not None
    (condition,) = analysis.FieldSearch(node, analyzer).probes()
    keys = {word: analysis.key(word) for word in ("ab-1", "ab1", "ab", "1", "x")}
    meili = meilisearch.FilterCompiler(ToolIndex, "meili").compile(condition)
    types = typesense.FilterCompiler(ToolIndex, "typesense").compile(condition)
    for compiled in (meili, types):
        assert all(key in compiled for key in keys.values())
        assert compiled.count("(") == compiled.count(")")
