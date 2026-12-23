"""The console offers only what the engines behind a page can do: sections,
settings and choices that would change nothing there aren't shown."""

import dataclasses

from django.test import Client

import pytest

from django_sift.console import capabilities
from python_sift.backends.base.features import Feature, Features
from python_sift.backends.base.handler import backends
from python_sift.backends.memory import MemoryBackend
from tests.testapp.sift import ArticleIndex

pytestmark = pytest.mark.django_db

INDEX = "/admin/django_sift/searchindex/testapp.article/"


class ForgivingBackend(MemoryBackend):
    """Stands in for an engine that matches despite typos and reads text by language."""

    features = MemoryBackend.features.within(
        Features(
            supported=frozenset(Feature)
            - {Feature.TEXT_STEMMING, Feature.TEXT_ANALYZERS}
        )
    )


class ExactBackend(MemoryBackend):
    """Stands in for an engine that matches words only as typed."""

    features = dataclasses.replace(
        MemoryBackend.features,
        supported=MemoryBackend.features.supported
        - {
            Feature.TEXT_FUZZY,
            Feature.TEXT_TYPO_RULES,
            Feature.TEXT_TYPO_PER_SEARCH,
            Feature.TEXT_TYPO_EXACT_WORDS,
        },
    )


@pytest.fixture
def exact(settings):
    settings.SEARCH_BACKENDS = {
        **settings.SEARCH_BACKENDS,
        "default": {"BACKEND": "tests.test_console_capabilities.ExactBackend"},
    }
    backends.close_all()
    yield
    backends.close_all()


@pytest.fixture
def forgiving(settings):
    settings.SEARCH_BACKENDS = {
        **settings.SEARCH_BACKENDS,
        "default": {"BACKEND": "tests.test_console_capabilities.ForgivingBackend"},
    }
    backends.close_all()
    yield
    backends.close_all()


def test_what_any_of_an_index_s_backends_can_do_counts():
    can = capabilities.of_index(ArticleIndex)
    assert can.analyzers and can.languages and can.stemming and can.fuzzy
    assert can.can(Feature.RANKING_PINNED)
    assert can.engine_names == "the memory backend"


def test_a_backend_that_cant_be_created_can_do_nothing(settings):
    settings.SEARCH_BACKENDS = {
        **settings.SEARCH_BACKENDS,
        "broken": {"BACKEND": "no.such.Backend"},
    }
    backends.close_all()
    try:
        assert capabilities.of_backends(["broken"]) == capabilities.Capabilities()
    finally:
        backends.close_all()


def test_engines_read_as_a_sentence():
    assert capabilities.listed(["SQLite", "SQLite"]) == "SQLite"
    assert capabilities.listed(["SQLite", "Solr", "Typesense"]) == (
        "SQLite, Solr and Typesense"
    )


def test_a_section_the_engines_cant_do_leaves_the_sidebar(
    admin_client: Client, monkeypatch
):
    monkeypatch.setitem(capabilities.SECTIONS, "relevance", Feature.REQUEST_HOOKS)
    overview = admin_client.get(INDEX).content.decode()
    assert f'href="{INDEX}relevance/"' not in overview
    answer = admin_client.get(INDEX + "relevance/", follow=True)
    assert answer.redirect_chain == [(INDEX, 302)]
    assert (
        "available: the memory backend doesn&#x27;t support it"
        in answer.content.decode()
    )


def test_typo_tolerant_matching_is_offered_only_where_an_engine_forgives_typos(
    exact, admin_client: Client
):
    page = admin_client.get(INDEX + "relevance/profiles/new/").content.decode()
    assert 'value="fuzzy"' not in page and 'value="phrase"' in page
    relevance = admin_client.get(INDEX + "relevance/").content.decode()
    assert "?tab=typos" not in relevance, "no typo rules where nothing forgives typos"


def test_typo_tolerant_matching_where_an_engine_forgives_typos(
    forgiving, admin_client: Client
):
    page = admin_client.get(INDEX + "relevance/profiles/new/").content.decode()
    assert 'value="fuzzy"' in page


def test_the_language_control_shows_where_an_engine_reads_text_by_language(
    forgiving, admin_client: Client
):
    page = admin_client.get(INDEX + "fields/title/").content.decode()
    assert 'name="language"' in page
    assert "How its words are split" in page, "no stemming: said plainly"
    assert 'name="analyzer"' not in page
