"""Searches checked against the backends before production meets them: the
system check and ``manage.py sift check``, over each search form."""

from io import StringIO

from django.core import checks
from django.core.management import CommandError, call_command

import pytest

from django_sift import checks as django_checks
from django_sift import configuration
from python_sift.backends.base.handler import BackendHandler

pytestmark = pytest.mark.django_db

MEILISEARCH = "python_sift.backends.meilisearch.MeilisearchBackend"


@pytest.fixture(autouse=True)
def fresh_settings():
    # Admin settings cached by an earlier test aren't this project's.
    configuration.loader.invalidate()
    yield
    configuration.loader.invalidate()


def like_meilisearch() -> BackendHandler:
    return BackendHandler(
        {
            alias: {
                "BACKEND": "python_sift.backends.memory.MemoryBackend",
                "OPTIONS": {"behave_like": MEILISEARCH},
            }
            for alias in ("default", "secondary")
        }
    )


def test_the_project_passes_on_its_own_backends():
    found = checks.run_checks(tags=["search"])
    assert not [message for message in found if message.is_serious()], found


def test_engines_are_asked_whether_they_answer_only_on_deploy_checks(monkeypatch):
    from python_sift.backends.base.base import BaseBackend
    from python_sift.backends.base.health import Issue, Level

    asked = []

    def unreachable(backend):
        asked.append(backend.alias)
        return [Issue(Level.WARNING, "unreachable", id="sift.W010")]

    monkeypatch.setattr(BaseBackend, "check", unreachable)
    checks.run_checks(tags=["search"])
    assert not asked, "not on every runserver start"
    found = checks.run_checks(tags=["search"], include_deployment_checks=True)
    assert asked and any(message.id == "django_sift.W010" for message in found)


def test_deploy_checks_ask_sql_databases_whether_they_answer(settings):
    from python_sift.backends.base.handler import backends

    settings.SEARCH_BACKENDS = {
        **settings.SEARCH_BACKENDS,
        "on_django": {
            "BACKEND": "django_sift.backends.sqlite.SQLiteBackend",
            "OPTIONS": {"database": "default"},
        },
        "elsewhere": {
            "BACKEND": "python_sift.backends.sqlite.SQLiteBackend",
            "OPTIONS": {"url": "sqlite:////nonexistent-sift-directory/search.db"},
        },
    }
    backends.close_all()
    try:
        found = django_checks.check_backends_reachable()
    finally:
        backends.close_all()
    assert [(m.id, m.msg.split("]")[0]) for m in found] == [
        ("django_sift.W010", "[elsewhere")
    ]


def test_deploy_checks_report_a_django_database_that_doesnt_answer(
    settings, monkeypatch
):
    from django.db import OperationalError

    from django_sift.backends.connection import DjangoConnection
    from python_sift.backends.base.handler import backends

    def down(self, statement):
        raise OperationalError("the database went away")

    settings.SEARCH_BACKENDS = {
        "on_django": {
            "BACKEND": "django_sift.backends.sqlite.SQLiteBackend",
            "OPTIONS": {"database": "default"},
        }
    }
    monkeypatch.setattr(DjangoConnection, "execute", down)
    backends.close_all()
    try:
        found = django_checks.check_backends_reachable()
    finally:
        backends.close_all()
    assert [message.id for message in found] == ["django_sift.W010"]
    assert "went away" in found[0].msg


def test_each_search_form_is_checked():
    names = [what for what, _ in django_checks.search_forms(_article_index())]
    assert "search page 'testapp.articles'" in names
    assert "search page 'testapp.article'" in names, "the default form"
    assert "form tests.testapp.forms.RankedArticleForm" in names
    assert not any("<locals>" in name for name in names), "only forms pages use"
    assert not any("ParamsForm" in name for name in names)


def test_a_form_the_engine_would_refuse_is_an_error():
    issues = django_checks.find_issues([_article_index()], using=like_meilisearch())
    refused = [i for i in issues if i.id == "sift.E101"]
    assert any(
        "RankedArticleForm" in issue.message
        and "relevance before other sort fields" in issue.message
        for issue in refused
    )
    message = django_checks._to_message(refused[0])
    assert message.id == "django_sift.E101" and message.is_serious()


def test_checks_catch_invalid_query_filters_without_typing_the_phrase(monkeypatch):
    from django_sift.forms import QueryField, SearchForm
    from python_sift.interpret import QueryFilters
    from python_sift.testing import ConformancePlaceIndex

    class Misconfigured(SearchForm):
        q = QueryField(
            extract=QueryFilters(
                {"apartments": ConformancePlaceIndex.kind == "apartment"}
            )
        )

        class Meta:
            index = _article_index()

    monkeypatch.setattr(
        django_checks, "search_forms", lambda index, views: [("invalid", Misconfigured)]
    )
    issues = django_checks.find_issues([_article_index()])
    assert any(
        i.id == "sift.E104"
        and "Misconfigured.q" in i.message
        and "apartments" in i.message
        for i in issues
    )


def test_each_extraction_rule_reaches_the_backend_with_its_form_and_phrase(monkeypatch):
    import datetime as dt
    from decimal import Decimal

    import python_sift as sift
    from django_sift.forms import QueryField, SearchForm
    from python_sift.exceptions import UnsupportedFeature
    from python_sift.interpret import Bound, QueryFilters
    from python_sift.query.nodes import Compare, Comparison

    class EventIndex(sift.Index):
        title = sift.TextField()
        kind = sift.KeywordField(filterable=True)
        price = sift.DecimalField(filterable=True)
        day = sift.DateField(filterable=True)
        start = sift.DateTimeField(filterable=True)

        class Meta:
            name = "checked_events"

    class EventForm(SearchForm):
        q = QueryField(
            extract=QueryFilters(
                {
                    "concerts": EventIndex.kind == "concert",
                    "under": Bound(EventIndex.price, "lt"),
                    "since": Bound(EventIndex.day, "gte"),
                    "after": Bound(EventIndex.start, "gt"),
                }
            )
        )

        class Meta:
            index = EventIndex

    class EventView:
        form_class = EventForm

    monkeypatch.setattr(django_checks, "url_views", lambda: [EventView])
    handler = like_meilisearch()
    backend = handler["default"]
    validate = backend.validate
    checked = []

    def refuse_filters(spec, index):
        validate(spec, index)
        if spec.filters:
            (condition,) = spec.filters
            checked.append(condition)
            raise UnsupportedFeature("event filters", backend=backend.alias)

    monkeypatch.setattr(backend, "validate", refuse_filters)
    issues = django_checks.find_issues([EventIndex], using=handler)
    assert checked[0] == (EventIndex.kind == "concert")
    assert [
        (node.field, node.op, type(node.value))
        for node in checked[1:]
        if isinstance(node, Compare)
    ] == [
        ("price", Comparison.LT, Decimal),
        ("day", Comparison.GTE, dt.date),
        ("start", Comparison.GT, dt.datetime),
    ]
    for phrase in ("concerts", "under", "since", "after"):
        assert any(
            issue.id == "sift.E101"
            and "EventForm.q" in issue.message
            and repr(phrase) in issue.message
            and "event filters" in issue.message
            for issue in issues
        )


def test_the_command_fails_ci_when_a_search_would():
    out = StringIO()
    call_command("sift", "check", stdout=out)
    assert "errors" in out.getvalue()
    out = StringIO()
    with pytest.raises(CommandError, match="would fail"):
        call_command("sift", "check", "--like", MEILISEARCH, stdout=out)
    assert "RankedArticleForm" in out.getvalue()


def test_named_fallback_queries_are_checked(monkeypatch):
    from python_sift import Match
    from tests.testapp.views import ArticleSearchView

    monkeypatch.setattr(
        ArticleSearchView, "get_fallbacks", lambda self, form: {"broader": Match("sea")}
    )
    searches = django_checks.views_searches([ArticleSearchView])[_article_index()]
    assert any(
        name.endswith("fallback broader") and search.spec.query == Match("sea")
        for name, search in searches
    )


def test_views_are_checked_as_they_build_their_searches():
    names = [what for what, _ in django_checks.view_searches(_article_index())]
    assert "view tests.testapp.views.ForgivingView" in names
    assert "view tests.testapp.views.ForgivingView, with text" in names
    assert any("ArticleSearchAPI" in name for name in names), "DRF's too"
    issues = django_checks.find_issues([_article_index()], using=like_meilisearch())
    assert any(
        "ForgivingView" in issue.message and "text.typo_per_search" in issue.message
        for issue in issues
        if issue.id == "sift.E101"
    ), "typo rules only the view adds"


def test_the_console_preview_is_checked():
    names = [what for what, _ in django_checks.console_searches(_article_index())]
    assert names == ["the console's search preview"]


def test_a_queryset_filter_passes_on_a_search_engine_without_reading_the_database(
    django_assert_num_queries,
):
    import django_sift as sift
    from python_sift import checks as sift_checks
    from python_sift.backends.base.handler import backends
    from tests.testapp.models import Article

    # Searches resolve it into the queryset's ids when they run; a check
    # only needs to know they will, and may run before the tables exist.
    dev = sift.in_queryset(Article.objects.filter(category="dev"))
    search = _article_index().search().query("climate").filter(dev)
    with django_assert_num_queries(0):
        issues = sift_checks.check_search(search, backends["default"], what="a view")
    assert issues == []


def _article_index():
    from tests.testapp.sift import ArticleIndex

    return ArticleIndex


SHARED = {"BACKEND": "django.core.cache.backends.db.DatabaseCache", "LOCATION": "c"}
LOCAL = {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}
DUMMY = {"BACKEND": "django.core.cache.backends.dummy.DummyCache"}


def _cache_ids(settings, caches, *, debug=False, throttle=None):
    settings.CACHES = caches
    settings.DEBUG = debug
    settings.SEARCH_THROTTLE = throttle or {}
    return [message.id for message in django_checks.check_caches()]


def test_a_coordination_cache_processes_dont_share_is_reported_outside_debug(
    settings,
):
    assert _cache_ids(settings, {"default": LOCAL}) == ["django_sift.W030"]
    assert _cache_ids(settings, {"default": DUMMY}) == ["django_sift.W030"]
    assert _cache_ids(settings, {"default": LOCAL}, debug=True) == []
    assert _cache_ids(settings, {"default": SHARED}) == []
    settings.SEARCH_COORDINATION_CACHE = "shared"
    assert _cache_ids(settings, {"default": LOCAL, "shared": SHARED}) == []


def test_a_throttle_counting_in_a_dummy_or_local_cache_is_reported(settings):
    throttle = {"search": "10/min"}
    caches = {"default": SHARED, "dummy": DUMMY, "local": LOCAL}
    assert _cache_ids(settings, caches, throttle=throttle) == []
    found = _cache_ids(settings, caches, throttle={**throttle, "cache": "dummy"})
    assert found == ["django_sift.E031"]
    found = _cache_ids(settings, caches, throttle={**throttle, "cache": "local"})
    assert found == ["django_sift.W031"]
