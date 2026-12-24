"""The search console's pages pass axe's automated accessibility checks, in
light and dark mode. Automated checks catch only part of what matters; the
browser tests cover keyboard use of the flows."""

from django.contrib.auth.models import User
from django.utils import timezone

import pytest
from axe_playwright_python.sync_playwright import Axe
from playwright.sync_api import Page

from django_sift import configuration
from django_sift.contrib.analytics.models import SearchQueryDay, SearchResultDay
from django_sift.models import RankingRule
from python_sift import indexing
from python_sift.backends.base.handler import backends
from tests.helpers import added_field
from tests.testapp.models import Article
from tests.testapp.sift import ArticleIndex

pytestmark = pytest.mark.browser

INDEX = "/admin/django_sift/searchindex/testapp.article/"
PAGES = [
    "",
    "search/?q=search",
    "search/?q=nothing-matches-this",
    "fields/",
    "fields/title/",
    "fields/category/",
    "fields/category/?variant=whole",
    "fields/size/",
    "fields/size_words/",
    "add-field/",
    "forms/",
    "forms/testapp.article/",
    "forms/testapp.articles/",
    "forms/testapp.articles/suggestions/",
    "forms/testapp.article/suggestions/",
    "insights/",
    "merchandising/",
    "merchandising/new/?q=search",
    "ranking-rules/",
    "ranking-rules/new/",
    "ranking-rules/1/",
    "relevance/?try=search",
    "relevance/?tab=synonyms",
    "relevance/?tab=stopwords",
    "relevance/?tab=advanced",
    "relevance/profiles/main/",
    "relevance/profiles/new/",
    "../analyzers/?text=Desk+Lamp&q=desk",
    "../analyzers/new/?preset=names",
]


@pytest.fixture
def site(live_server, transactional_db, settings) -> str:
    settings.SEARCH_INDEXING = {"mode": "off"}
    # An engine that applies analyzers, so their try-outs render.
    settings.SEARCH_BACKENDS = {
        **settings.SEARCH_BACKENDS,
        "explaining": {"BACKEND": "tests.test_analyzers.ExplainingBackend"},
    }
    backends.close_all()
    Article.objects.create(title="Django search", category="dev", views=500)
    Article.objects.create(title="Gardening", category="home", views=10)
    added_field(
        index_name="testapp.article",
        name="size",
        source="meta",
        key="size",
        facetable=True,
    )
    added_field(
        index_name="testapp.article",
        name="size_words",
        origin="variant",
        variant_of="size",
        type="text",
        searchable=True,
        filterable=False,
        facetable=False,
    )
    RankingRule.objects.create(
        pk=1,
        index_name="testapp.article",
        conditions=[{"field": "category", "op": "is", "values": ["home"]}],
    )
    configuration.loader.invalidate()
    indexing.update(ArticleIndex)
    # So Insights shows its lists, not only its empty state.
    today = timezone.localdate()
    recorded = {"index_name": "testapp.article", "day": today}
    SearchQueryDay.objects.create(**recorded, query="search", searches=5)
    for kind, count in (("", 40), ("purchase", 3)):
        SearchResultDay.objects.create(
            **recorded,
            document_id=str(Article.objects.earliest("pk").pk),
            kind=kind,
            count=count,
            weight=count,
        )
    User.objects.create_superuser("admin", "admin@example.com", "secret")
    return live_server.url


def log_in(page: Page, site: str) -> None:
    page.goto(f"{site}/admin/login/?next={INDEX}fields/")
    page.fill("[name=username]", "admin")
    page.fill("[name=password]", "secret")
    page.press("[name=password]", "Enter")
    page.wait_for_url(f"**{INDEX}fields/")


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_console_pages_have_no_axe_violations(browser, site: str, scheme: str) -> None:
    context = browser.new_context(color_scheme=scheme)
    page = context.new_page()
    log_in(page, site)
    axe = Axe()
    found = {}
    for path in ["..", *PAGES]:
        page.goto(f"{site}{INDEX}{path}")
        page.wait_for_load_state("networkidle")
        # Only the console's own content: the admin's frame isn't ours to fix.
        results = axe.run(page, context=".sift-console")
        violations = results.response["violations"]
        if violations:
            found[path] = [
                f"{v['id']}: {v['help']} ({len(v['nodes'])}) e.g. {v['nodes'][0]['html'][:120]}"
                for v in violations
            ]
    context.close()
    assert not found, "\n".join(f"{path}: {issues}" for path, issues in found.items())


def test_a_public_search_page_with_every_widget_has_no_axe_violations(
    page: Page, live_server, transactional_db
) -> None:
    from tests.testapp.every_widget import RentalIndex

    indexing.rebuild(RentalIndex)
    try:
        page.goto(f"{live_server.url}/every-widget/?rating=4..")
        html = page.content()
        for shown in (
            "sift-facet-toggle",
            "sift-facet-stars",
            "<select",
            'type="checkbox"',
        ):
            assert shown in html, f"{shown} is on the page"
        violations = [
            f"{v['id']}: {v['help']} e.g. {v['nodes'][0]['html'][:160]}"
            for v in Axe().run(page).response["violations"]
        ]
        assert not violations, "\n".join(violations)
    finally:
        indexing.clear(RentalIndex)
