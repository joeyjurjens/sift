"""Catching what a backend can't do before a search runs into it: a backend
behaving like production's engine, and checks over the searches a project
is known to run."""

import pytest

import python_sift as sift
from python_sift import checks
from python_sift.backends.base.features import Feature, Features, Limits, Support
from python_sift.backends.base.handler import BackendHandler
from python_sift.exceptions import InvalidBackend, UnsupportedFeature

MEMORY = "python_sift.backends.memory.MemoryBackend"
MEILISEARCH = "python_sift.backends.meilisearch.MeilisearchBackend"
SQLITE = "python_sift.backends.sqlite.SQLiteBackend"
POSTGRES = "python_sift.backends.postgres.PostgresBackend"


class Titled(sift.Index):
    title = sift.TextField(searchable=True)
    title_typed = sift.TextField(variant_of="title", searchable=True)
    body = sift.TextField(searchable=True, language="en")
    tags = sift.KeywordField(filterable=True, facetable=True)
    views = sift.IntegerField(filterable=True, sortable=True)

    main = sift.Profile(
        sift.Searched(title, boost=2),
        sift.Searched(title_typed, match=sift.Matching.PREFIX),
        sift.Searched(body, match=sift.Matching.FUZZY),
    )

    class Meta:
        name = "checks_titled"
        backends = ("dev",)


def test_within_keeps_what_both_offer_at_the_lesser_level():
    mine = Features(
        supported=frozenset(
            {Feature.TEXT_MATCH, Feature.TEXT_SYNONYMS, Feature.RESULTS_COLLAPSE}
        ),
        limits=Limits(max_total_hits=None, max_page_size=500),
    )
    theirs = Features(
        supported=frozenset({Feature.TEXT_MATCH}),
        emulated=frozenset({Feature.TEXT_SYNONYMS}),
        limits=Limits(max_total_hits=1000),
    )
    both = mine.within(theirs)
    assert both.support(Feature.TEXT_MATCH) is Support.NATIVE
    assert both.support(Feature.TEXT_SYNONYMS) is Support.EMULATED
    assert not both.has(Feature.RESULTS_COLLAPSE)
    assert both.limits == Limits(max_total_hits=1000, max_page_size=500)


def handler(**options) -> BackendHandler:
    return BackendHandler({"dev": {"BACKEND": MEMORY, "OPTIONS": options}})


def test_a_backend_behaving_like_another_refuses_what_that_one_cant_do():
    plain = handler()["dev"]
    like = handler(behave_like=MEILISEARCH)["dev"]
    assert plain.features.has(Feature.TEXT_TYPO_PER_SEARCH)
    assert not like.features.has(Feature.TEXT_TYPO_PER_SEARCH)
    own_typos = sift.Fuzzy("x", typos=sift.Typos())
    with pytest.raises(UnsupportedFeature, match="text.typo_per_search") as refused:
        like.validate(Titled.search(own_typos).spec, Titled)
    assert refused.value.like == "MeilisearchBackend"
    assert "not supported by MeilisearchBackend" in str(refused.value)
    assert "'dev' stands in for" in str(refused.value)
    # Options that change what the engine can do: a mapping like a backend's.
    configured = handler(behave_like={"BACKEND": MEILISEARCH, "OPTIONS": {}})["dev"]
    assert configured.like is not None


def test_a_stand_in_refuses_native_hooks_of_the_engine_it_imitates():
    # Meilisearch takes hooks, but memory has no request to run them on.
    like = handler(behave_like=MEILISEARCH)["dev"]
    with pytest.raises(UnsupportedFeature, match="request.hooks") as refused:
        like.validate(Titled.search().native(lambda params: params).spec, Titled)
    assert refused.value.like == ""


def test_behave_like_must_name_a_backend():
    with pytest.raises(InvalidBackend, match="behave_like"):
        handler(behave_like="python_sift.schema.fields.TextField")["dev"]


def test_checks_find_searches_the_engine_would_refuse():
    # Meilisearch keeps typo rules per index: a search can't bring its own.
    def own_typos(index):
        return [("typo search", index.search(sift.Fuzzy("x", typos=sift.Typos())))]

    found = checks.check(
        [Titled], handler(behave_like=MEILISEARCH).__getitem__, searches=(own_typos,)
    )
    errors = [issue for issue in found if issue.id == "sift.E101"]
    assert errors and "typo search" in errors[0].message
    assert "text.typo_per_search" in errors[0].message
    assert all("checks_titled" in issue.message for issue in errors)


def test_checks_report_a_language_only_where_the_backend_ignores_it():
    backend = handler()["dev"]
    found = checks.check([Titled], {"dev": backend}.__getitem__)
    assert not any(issue.id == "sift.W102" for issue in found)
    backend.features = backend.features.within(
        Features(
            supported=frozenset(Feature)
            - {Feature.TEXT_LANGUAGE, Feature.TEXT_STEMMING}
        )
    )
    found = checks.check([Titled], {"dev": backend}.__getitem__)
    assert any(
        issue.id == "sift.W102" and "checks_titled.body" in issue.message
        for issue in found
    )


def test_checks_take_more_searches():
    def own_typo_rules(index):
        own_typos = sift.Fuzzy("x", typos=sift.Typos())
        return [("results page", index.search(own_typos))]

    found = checks.check(
        [Titled],
        handler(behave_like=MEILISEARCH).__getitem__,
        searches=(own_typo_rules,),
    )
    assert [issue.id for issue in found if "results page" in issue.message] == [
        "sift.E101"
    ]


def test_a_stand_in_names_itself_for_what_it_cant_do_on_its_own():
    like = handler(behave_like=MEILISEARCH)["dev"]
    with pytest.raises(UnsupportedFeature) as refused:
        like.require(Feature.PAGINATION_SNAPSHOT)
    assert refused.value.like == ""
    assert "search backend 'dev'" in str(refused.value)


@pytest.mark.parametrize(
    "path",
    [
        MEILISEARCH,
        "python_sift.backends.typesense.TypesenseBackend",
        "python_sift.backends.opensearch.OpenSearchBackend",
    ],
)
def test_engines_with_their_own_hybrid_search_declare_it_native(path):
    backend = BackendHandler({"engine": {"BACKEND": path}})["engine"]
    assert backend.features.support(Feature.VECTOR_HYBRID) is Support.NATIVE


def test_meilisearch_analyses_text_per_language_without_stemming():
    backend = BackendHandler({"dev": {"BACKEND": MEILISEARCH}})["dev"]
    assert backend.features.support(Feature.TEXT_LANGUAGE) is Support.NATIVE
    assert not backend.features.has(Feature.TEXT_STEMMING)
    found = checks.check([Titled], {"dev": backend}.__getitem__)
    assert any(
        issue.id == "sift.W102" and "doesn't stem" in issue.message for issue in found
    )


UNREACHABLE = {
    "python_sift.backends.elasticsearch.ElasticsearchBackend": {
        "hosts": ["http://elastic:secret@127.0.0.1:9"],
        "client": {"max_retries": 0},
    },
    "python_sift.backends.opensearch.OpenSearchBackend": {
        "hosts": ["http://elastic:secret@127.0.0.1:9"],
        "client": {"max_retries": 0},
    },
    "python_sift.backends.postgres.PostgresBackend": {
        "url": "postgresql+psycopg://sift:secret@127.0.0.1:9/sift"
    },
    "python_sift.backends.sqlite.SQLiteBackend": {
        "url": "sqlite:////nonexistent-sift-directory/search.db"
    },
}


@pytest.mark.parametrize("path", list(UNREACHABLE))
def test_a_backend_whose_engine_doesnt_answer_says_so(path):
    configured = {"engine": {"BACKEND": path, "OPTIONS": UNREACHABLE[path]}}
    backend = BackendHandler(configured)["engine"]
    try:
        issues = backend.check()
    finally:
        backend.close()
    assert [issue.id for issue in issues] == ["sift.W010"]
    assert "unreachable" in issues[0].message
    assert "secret" not in issues[0].message, "no credentials in messages"


def test_a_reachable_sql_backend_reports_nothing():
    configured = {
        "engine": {
            "BACKEND": "python_sift.backends.sqlite.SQLiteBackend",
            "OPTIONS": {"url": "sqlite://"},
        }
    }
    assert BackendHandler(configured)["engine"].check() == []


def sqlite(**options) -> BackendHandler:
    return BackendHandler(
        {"dev": {"BACKEND": SQLITE, "OPTIONS": {"url": "sqlite://", **options}}}
    )


def test_a_stand_in_runs_hooks_written_for_requests_it_also_builds():
    # SQLite and PostgreSQL both hand hooks a SqlRequest.
    like = sqlite(behave_like=POSTGRES)["dev"]
    like.validate(Titled.search().native(lambda request: None).spec, Titled)


def test_a_stand_in_refuses_hooks_written_for_another_kind_of_request():
    like = sqlite(behave_like=MEILISEARCH)["dev"]
    with pytest.raises(UnsupportedFeature, match="request.hooks") as refused:
        like.validate(Titled.search().native(lambda params: params).spec, Titled)
    assert "MeilisearchBackend" in str(refused.value)
