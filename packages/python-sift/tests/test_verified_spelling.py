"""Suggestions are searched for before they're given, as the search they
correct would search."""

import asyncio
import pickle
from dataclasses import replace
from typing import Any

import pytest

import python_sift as sift
from python_sift import indexing
from python_sift.backends.base.handler import backends
from python_sift.backends.base.steps import Call, arun, run
from python_sift.query import curation, rewrite, synonyms
from python_sift.query.curation import Curation
from python_sift.query.spelling import Suggestion
from python_sift.results import Results
from python_sift.schema import dimensions, translations


class Variant(sift.Object):
    color = sift.KeywordField(filterable=True, facetable=True)
    size = sift.KeywordField(filterable=True, facetable=True)


class ShirtIndex(sift.Index):
    title = sift.TextField(boost=2)
    body = sift.TextField()
    sku = sift.KeywordField(searchable=True)
    brand = sift.KeywordField(filterable=True, facetable=True)
    price = sift.IntegerField(filterable=True, sortable=True, facetable=True)
    variants = sift.NestedField(Variant)

    strict = sift.Profile(title, words=sift.Words.ALL)

    class Meta:
        name = "verified_shirts"


SHIRTS = [
    {
        "id": "1",
        "title": "Linen shirt",
        "body": "Woven in Portugal",
        "sku": "LS-1",
        "brand": "Kestrel",
        "price": 40,
        "variants": [{"color": "red", "size": "S"}, {"color": "blue", "size": "M"}],
    },
    {
        "id": "2",
        "title": "Cotton trousers",
        "body": "Goes with a shirt",
        "sku": "CT-2",
        "brand": "Osprey",
        "price": 60,
        "variants": [{"color": "red", "size": "M"}],
    },
]


class Path:
    """Both ways of running the same thing."""

    def __init__(self, waits: bool) -> None:
        self.waits = waits

    def call(self, sync: Any, asynchronous: Any) -> Any:
        def steps():
            return (yield Call(sync, asynchronous))

        return asyncio.run(arun(steps())) if self.waits else run(steps())

    def execute(self, search: sift.Search[Any]) -> Results[Any]:
        return self.call(search.execute, search.aexecute)

    def of(self, results: Results[Any], **options: Any) -> str | None:
        return shown(
            self.call(
                lambda: results.suggest(**options), lambda: results.asuggest(**options)
            )
        )

    def after(self, search: sift.Search[Any], **options: Any) -> str | None:
        return self.of(self.execute(search), **options)

    def ask(self, search: sift.Search[Any], text: str, **options: Any) -> str | None:
        return shown(
            self.call(
                lambda: search.suggest(text, **options),
                lambda: search.asuggest(text, **options),
            )
        )


def shown(found: Suggestion | None) -> str | None:
    return str(found) if found is not None else None


def executed(backend: Any, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The searches ``backend`` runs from here on."""
    specs: list[Any] = []
    original = backend._execute

    def execute(index, spec):
        specs.append(spec)
        return original(index, spec)

    async def aexecute(index, spec):
        return execute(index, spec)

    monkeypatch.setattr(backend, "_execute", execute)
    monkeypatch.setattr(backend, "_aexecute", aexecute)
    return specs


@pytest.fixture(params=[False, True], ids=["sync", "async"])
def path(request: pytest.FixtureRequest) -> Path:
    return Path(request.param)


@pytest.fixture(params=["memory", "sqlite"])
def engine(request: pytest.FixtureRequest, search_backends, tmp_path) -> str:
    if request.param == "sqlite":
        search_backends["default"] = {
            "BACKEND": "python_sift.backends.sqlite.SQLiteBackend",
            "OPTIONS": {"url": f"sqlite:///{tmp_path / 'sift.db'}"},
        }
    return request.param


@pytest.fixture
def shirts(engine) -> sift.Search[ShirtIndex]:
    indexing.update(ShirtIndex, SHIRTS)
    return ShirtIndex.search()


@pytest.fixture
def rules():
    yield
    curation.rules.source = None
    synonyms.rules.source = None


def test_a_correction_that_finds_something_is_given(shirts, path):
    results = path.execute(shirts.query("linne"))
    assert not results.total
    assert path.of(results) == "linen"
    assert path.after(shirts.query("linen")) is None
    assert path.after(shirts.query("xyzzy")) is None
    assert path.after(shirts) is None


def test_filters_and_ticked_facets_hold_for_the_correction(shirts, path):
    index = ShirtIndex
    osprey = [
        shirts.filter(index.brand == "Osprey"),
        shirts.exclude(index.brand == "Kestrel"),
        shirts.facet(index.brand.terms().select("Osprey")),
        shirts.facet(index.brand.terms(multi=True).select("Osprey")),
        shirts.facet(index.price.ranges([(None, 50), (50, None)]).select((50, None))),
    ]
    for narrowed in osprey:
        assert path.after(narrowed.query("linne")) is None
        assert path.after(narrowed.query("linne"), verify=False) == "linen"
        assert path.after(narrowed.query("cottn")) == "cotton"


def test_each_corrected_word_is_in_a_document_the_search_may_show(shirts, path):
    index = ShirtIndex
    merger = {**SHIRTS[1], "id": "3", "title": "Merger", "brand": "Private"}
    indexing.update(ShirtIndex, [merger])
    typed = shirts.query("linne mergre")
    assert path.after(typed) == "linen merger"
    assert path.after(shirts.query("shirt mergre")) == "shirt merger"
    public = [
        typed.exclude(index.brand == "Private"),
        typed.facet(index.brand.terms().select("Kestrel")),
        typed.facet(index.brand.terms(multi=True).select("Kestrel")),
    ]
    for narrowed in public:
        assert path.after(narrowed) is None
        assert path.after(narrowed.query("shirt mergre")) is None
        assert path.after(narrowed.query("linne wovne")) == "linen woven"


def test_only_words_the_hit_does_not_show_are_searched_for(shirts, path, monkeypatch):
    together = path.execute(shirts.query("linne shrit"))
    apart = path.execute(shirts.query("linne cottn"))
    specs = executed(backends["default"], monkeypatch)
    assert path.of(together) == "linen shirt"
    assert len(specs) == 1
    specs.clear()
    assert path.of(apart) == "linen cotton"
    assert len(specs) == 2


def test_nested_corrections_fetch_the_elements_but_only_check_the_chosen_field(
    engine, path, monkeypatch
):
    class Edition(sift.Object):
        title = sift.TextField()
        description = sift.TextField()

    class Book(sift.Index):
        editions = sift.NestedField(Edition)

        class Meta:
            name = "verified_editions"

    indexing.update(
        Book, [{"id": 1, "editions": [{"title": "Lantern", "description": "Linen"}]}]
    )
    search = Book.search("lantrn", fields=[Book.editions.title])
    specs = executed(backends["default"], monkeypatch)
    assert path.after(search) == "lantern"
    assert "editions" in specs[-1].fields
    assert path.after(Book.search("linne", fields=[Book.editions.title])) is None


def test_a_synonym_is_no_proof_of_the_word_itself(shirts, path, rules):
    flax = {**SHIRTS[1], "id": "3", "title": "Flax", "brand": "Merlin"}
    indexing.update(ShirtIndex, [flax])
    synonyms.rules.use(lambda index, language: synonyms.parse(["linen, flax"]))
    merlin = shirts.filter(ShirtIndex.brand == "Merlin")
    assert path.execute(merlin.query("linen")).total == 1
    assert path.after(merlin.query("linne")) is None
    assert path.after(shirts.query("linne")) == "linen"


def test_facets_picked_within_one_element_hold_together(shirts, path):
    color, size = ShirtIndex.variants.color, ShirtIndex.variants.size
    ticked = shirts.facet(
        color.terms(multi=True).select("red"), size.terms(multi=True).select("M")
    )
    assert path.after(ticked.query("linne")) == "linen"
    within = ticked.pick_within(ShirtIndex.variants)
    assert path.after(within.query("linne")) is None
    assert path.after(within.query("cottn")) == "cotton"


def test_text_keeps_its_fields_and_way_of_matching(shirts, path):
    index = ShirtIndex
    # "woven" is only in the body, which the title search doesn't read.
    assert path.after(shirts.query("wovne")) == "woven"
    assert path.after(shirts.query("wovne", fields=[index.title])) is None
    assert path.after(shirts.query("wovne", fields=[index.title]), verify=False) == (
        "woven"
    )
    # Each word exists, but no title has both.
    assert path.after(shirts.query("linen trosers", profile="strict")) is None
    assert path.after(shirts.query("linen shrit", profile="strict")) == "linen shirt"
    assert path.after(shirts.query(sift.Phrase("shrit linen"))) is None
    assert path.after(shirts.query(sift.Phrase("linen shrit"))) == "linen shirt"
    assert path.after(shirts.query(sift.UserQuery("shrit -linen"))) == "shirt -linen"
    assert path.after(shirts.query(sift.UserQuery('"shrit linen"'))) is None


def test_a_word_only_other_fields_have_is_corrected(shirts, path):
    indexing.update(ShirtIndex, [{**SHIRTS[1], "body": "linne"}])
    titles = shirts.query("linne", fields=[ShirtIndex.title])
    assert path.after(titles) == "linen"
    assert path.after(titles, verify=False) is None


def test_pages_sorts_and_cursors_do_not_hide_the_hit(shirts, path):
    index = ShirtIndex
    ordered = shirts.query("linne").order_by(index.price.asc())
    assert path.after(ordered.page(7, size=5)) == "linen"
    cheapest = shirts.query("shirt").order_by(index.price.asc()).page(1, size=1)
    last = cheapest.after(cheapest.execute().next_cursor).execute().next_cursor
    assert last is not None
    after = ordered.page(1, size=1).after(last)
    assert not after.query("linen").execute().hits
    assert path.after(after) == "linen"


def test_a_snapshot_is_not_opened_again(shirts, path):
    results = path.execute(shirts.query("linne").snapshot())
    store = backends["default"]._snapshots
    assert path.of(results) == "linen"
    assert not store._entries


def test_pinned_documents_are_no_proof(shirts, path):
    index = ShirtIndex
    pinned = sift.Pinned(("2",), sift.Match("linne"))
    assert path.after(shirts.query(pinned)) == "linen"
    osprey = shirts.filter(index.brand == "Osprey").query(pinned)
    assert path.after(osprey) is None


def test_documents_a_rule_pins_are_no_proof(shirts, path, rules):
    curation.rules.use(lambda index, language: [Curation("linen", pinned=("2",))])
    osprey = shirts.filter(ShirtIndex.brand == "Osprey")
    assert path.execute(osprey.query("linen")).total == 1
    assert path.after(osprey.query("linne")) is None
    assert path.after(shirts.query("linne")) == "linen"


def test_rewriters_see_the_corrected_search_with_its_options(shirts, path, monkeypatch):
    monkeypatch.setattr(rewrite, "rewriters", [])
    index = ShirtIndex

    @rewrite.register_rewriter
    def cheap_when_counted(index, spec, backend):
        if spec.facets and spec.sort and spec.page_size == 5:
            return replace(spec, filters=(*spec.filters, index.price > 50))
        return spec

    listed = shirts.page(1, size=5).order_by(index.price.asc())
    counted = listed.facet(index.brand.terms())
    assert not path.execute(counted.query("linen")).total
    assert path.after(counted.query("linne")) is None
    assert path.after(counted.query("cottn")) == "cotton"
    assert path.after(listed.query("linne")) == "linen"


def test_rules_apply_to_the_corrected_text(shirts, path, rules):
    curation.rules.use(lambda index, language: [Curation("linen", hidden=("1",))])
    assert path.after(shirts.query("linne")) is None
    assert path.after(shirts.query("linne").without_rewrites()) == "linen"


def test_rules_see_the_text_as_typed_not_as_rewritten(shirts, path, rules):
    synonyms.rules.use(lambda index, language: synonyms.parse(["linne, flax"]))
    results = path.execute(shirts.query("linne"))
    assert results.query_text == "linne"
    seen = []

    def watch(index, spec, backend):
        seen.append(spec.query)
        return spec

    rewrite.register_rewriter(watch)
    assert path.of(results) == "linen"
    assert seen == [sift.Match("linen")]


def test_native_hooks_adjust_the_request_they_know(
    search_backends, tmp_path, path, monkeypatch
):
    search_backends["default"] = {
        "BACKEND": "python_sift.backends.sqlite.SQLiteBackend",
        "OPTIONS": {"url": f"sqlite:///{tmp_path / 'sift.db'}"},
    }
    indexing.update(ShirtIndex, SHIRTS)
    requests: list[Any] = []

    def hook(request):
        requests.append(request)
        return request

    index = ShirtIndex
    search = (
        index.search("linne")
        .pick_within(index.variants)
        .facet(index.brand.terms(), index.variants.color.terms().select("red"))
        .order_by(index.price.asc())
        .native(hook)
    )
    results = path.execute(search)
    asked = len(requests)
    specs = executed(backends["default"], monkeypatch)
    assert path.of(results) == "linen"
    assert len(requests) > asked, "the verifying search is adjusted too"

    # What a hook may edit is still in the request.
    (check,) = specs
    assert [facet.field for facet in check.facets] == ["brand"]
    assert check.sort == search.spec.sort and check.native == (hook,)
    assert (check.page, check.page_size) == (1, 1)


def test_the_engine_is_asked_for_one_hit_and_nothing_else(shirts, path, monkeypatch):
    index = ShirtIndex
    search = (
        shirts.query("linne")
        .facet(index.brand.terms().select("Kestrel"))
        .order_by(index.price.asc())
        .highlight(index.title)
        .page(3)
    )
    results = path.execute(search)
    specs = executed(backends["default"], monkeypatch)
    assert path.of(results) == "linen"
    (spec,) = specs
    assert (spec.page, spec.page_size) == (1, 1)
    assert not (spec.facets or spec.sort or spec.highlight)


def test_the_backend_that_ran_the_search_verifies(search_backends, path):
    indexing.update(ShirtIndex, SHIRTS)
    secondary = backends["secondary"]
    secondary.upsert(ShirtIndex, [ShirtIndex.prepare(SHIRTS[1])])
    assert path.after(ShirtIndex.search("cottn").using("secondary")) == "cotton"
    assert path.after(ShirtIndex.search("linne").using("secondary")) is None
    assert path.after(ShirtIndex.search("linne")) == "linen"


class PosterIndex(sift.Index):
    title = sift.TextField(source="title_{partition}")

    class Meta:
        name = "verified_posters"
        partitions = sift.Partitions(("en", "nl"), language=True)


def test_the_partition_searched_verifies(engine, path):
    indexing.update(
        PosterIndex, [{"id": "1", "title_en": "Lighthouse", "title_nl": "Vuurtoren"}]
    )
    dutch = path.execute(PosterIndex.search().partition("nl").query("vuurtorne"))
    assert path.of(dutch) == "vuurtoren"
    assert path.after(PosterIndex.search("vuurtorne").partition("en")) is None
    with translations.using("nl"):
        active = path.execute(PosterIndex.search("vuurtorne"))
    # Asked for outside the block, where English is the default.
    assert path.of(active) == "vuurtoren"


def test_the_default_language_is_kept(engine, path):
    english = sift.Translate(languages=("en", "nl"), default="en", fallback=0)
    dutch = sift.Translate(languages=("en", "nl"), default="nl", fallback=0)

    class PostcardIndex(sift.Index):
        title = sift.TextField(translate=english)

        class Meta:
            name = "verified_postcards"

    class MixedIndex(sift.Index):
        title = sift.TextField(translate=english)
        caption = sift.TextField(translate=dutch)

        class Meta:
            name = "verified_mixed"

    card = {
        "id": "1",
        "title_en": "Lighthouse",
        "title_nl": "Vuurtoren",
        "caption_en": "Harbour",
        "caption_nl": "Zeehaven",
    }
    indexing.update(PostcardIndex, [card])
    indexing.update(MixedIndex, [card])
    found = path.execute(PostcardIndex.search("lighthuose"))
    missed = path.execute(PostcardIndex.search("vuurtorne"))
    mixed = [
        path.execute(MixedIndex.search(text)) for text in ("lighthuose", "zeehavne")
    ]
    for language in ("en", "nl"):
        with translations.using(language):
            assert path.of(found) == "lighthouse"
            assert path.of(missed) is None
            assert [path.of(results) for results in mixed] == ["lighthouse", "zeehaven"]
    with translations.using("nl"):
        active = path.execute(PostcardIndex.search("vuurtorne"))
    assert path.of(active) == "vuurtoren"


class GroupPrices:
    def keys(self):
        return ["retail", "wholesale"]

    def default_key(self):
        return "retail"

    def varying_fields(self, cls):
        return ()

    def value(self, obj, name, key):
        return obj[name].get(key)


def test_the_active_dimension_key_is_kept(engine, path):
    dimensions.register("customer_group", GroupPrices())
    try:

        class LampIndex(sift.Index):
            title = sift.TextField()
            price = sift.IntegerField(filterable=True, per="customer_group")

            class Meta:
                name = "verified_lamps"

        lamp = {
            "id": "1",
            "title": "Lantern",
            "price": {"retail": 50, "wholesale": 30},
        }
        indexing.update(LampIndex, [lamp])
        cheap = LampIndex.search("lantren").filter(LampIndex.price < 40)
        with dimensions.using(customer_group="wholesale"):
            wholesale = path.execute(cheap)
        assert path.of(wholesale) == "lantern"
        assert path.after(cheap) is None
    finally:
        dimensions.register("customer_group", None)


def test_search_suggest_verifies_when_asked(shirts, path):
    index = ShirtIndex
    osprey = shirts.filter(index.brand == "Osprey")
    assert path.ask(osprey, "linne") == "linen"
    assert path.ask(osprey, "linne", verify=True) is None
    assert path.ask(osprey, "cottn", verify=True) == "cotton"
    assert path.ask(shirts, "wovne", verify=True) == "woven"
    assert path.ask(shirts, "wovne", fields=[index.title], verify=True) is None
    assert path.ask(shirts, "", verify=True) is None
    with pytest.raises(sift.FieldError):
        path.ask(shirts, "linne", fields=[index.brand], verify=True)


def test_the_search_behind_results_stays_out_of_sight(shirts, path):
    search = shirts.query("linne").filter(ShirtIndex.brand == "Kestrel")
    # Raw requests of two runs are never equal on SQLite.
    results = replace(path.execute(search), raw=None)
    assert "_search" not in repr(results)
    assert results == replace(results, _search=None)
    restored = pickle.loads(pickle.dumps(results))
    assert restored == results and restored._search is None
    # Nothing to verify with; unverified corrections still work.
    assert path.of(restored) is None
    assert path.of(restored, verify=False) == "linen"
    assert path.of(results) == "linen", "pickling left the original alone"


def test_cached_results_never_hold_the_search(search_backends, path):
    class Store:
        def __init__(self) -> None:
            self.kept: dict[str, Any] = {}

        def get(self, key: str) -> Any:
            return self.kept.get(key)

        def set(self, key: str, value: Any, timeout: float | None) -> None:
            self.kept[key] = value

        async def aget(self, key: str) -> Any:
            return self.get(key)

        async def aset(self, key: str, value: Any, timeout: float | None) -> None:
            self.set(key, value, timeout)

    indexing.update(ShirtIndex, SHIRTS)
    store = Store()
    backends["default"].cache = sift.ResultCache(store)
    search = ShirtIndex.search("linne")
    first, second = path.execute(search), path.execute(search)
    assert second.from_cache and not first.from_cache
    assert path.of(first) == path.of(second) == "linen"
    cached = [value for value in store.kept.values() if isinstance(value, Results)]
    assert len(cached) == 2, "the search and the one that verified it"
    assert all(value._search is None for value in cached)
