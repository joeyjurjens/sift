"""Search suggestions in a real browser: the console's page builds the
items' lines with a live preview, and the search preview drops down what
visitors get while typing."""

from collections.abc import Iterator

from django.contrib.auth.models import User

import pytest
from axe_playwright_python.sync_playwright import Axe
from playwright.sync_api import Page, expect

from django_sift import configuration
from django_sift.suggestions.definition import Line, Show, suggestions_for
from python_sift import indexing
from tests.testapp.forms import ManagedArticleForm
from tests.testapp.models import Article
from tests.testapp.sift import ArticleIndex

pytestmark = pytest.mark.browser

INDEX = "/admin/django_sift/searchindex/testapp.article/"
SUGGESTIONS = INDEX + "forms/testapp.articles/suggestions/"


@pytest.fixture
def site(live_server, transactional_db, settings) -> Iterator[str]:
    settings.SEARCH_INDEXING = {"mode": "off"}
    Article.objects.create(title="Search engines", category="dev", views=50)
    Article.objects.create(title="Search for food", category="food", views=150)
    Article.objects.create(title="Gardening", category="home", views=10)
    indexing.update(ArticleIndex)
    User.objects.create_superuser("admin", "admin@example.com", "secret")
    yield live_server.url
    configuration.loader.invalidate()


def log_in(page: Page, site: str, path: str) -> None:
    page.goto(f"{site}/admin/login/?next={path}")
    page.fill("[name=username]", "admin")
    page.fill("[name=password]", "secret")
    page.press("[name=password]", "Enter")
    page.wait_for_url(f"**{path}")


def test_lines_are_added_moved_previewed_and_saved(page: Page, site: str) -> None:
    log_in(page, site, SUGGESTIONS)
    preview = page.locator("[data-sift-suggest-preview]")
    page.fill("#sift-suggest-typed", "search")
    expect(preview.get_by_role("option")).to_have_count(2)
    # A price line on the views, added and moved first.
    page.get_by_role("button", name="Add a line").click()
    line = page.locator("[data-sift-line]").last
    line.get_by_label("Field").select_option("views")
    line.get_by_label("Shown as").select_option("price")
    line.get_by_label("Before the amount").fill("€")
    expect(line.get_by_label("Size")).to_be_hidden()
    expect(preview.locator(".sift-suggestion__price").first).to_contain_text("€")
    lines = page.locator("[data-sift-line]")
    lines.nth(2).get_by_role("button", name="Move this line up").click()
    lines.nth(1).get_by_role("button", name="Move this line up").click()
    expect(page.locator("[data-sift-line]").first.get_by_label("Field")).to_have_value(
        "views"
    )
    # A price needs a number: text fields don't offer it.
    first = page.locator("[data-sift-line]").nth(1)
    expect(first.locator("option[value=price]")).to_be_disabled()
    page.get_by_role("button", name="Save").click()
    expect(page.get_by_text("Saved the suggestions")).to_be_visible()
    assert [line.name for line in suggestions_for(ManagedArticleForm).lines] == [
        "views",
        "title",
        "category",
    ]


def test_turning_items_off_hides_their_number_and_empties_the_preview(
    page: Page, site: str
) -> None:
    log_in(page, site, SUGGESTIONS)
    items = page.get_by_role("radiogroup", name="Suggest items")
    count = page.get_by_label("How many items")
    expect(count).to_be_visible()
    items.get_by_role("radio", name="No").check()
    expect(count).to_be_hidden()
    page.fill("#sift-suggest-typed", "search")
    expect(page.locator("[data-sift-suggest-preview]")).to_contain_text(
        "Nothing to suggest"
    )


def test_the_search_preview_drops_down_the_pages_suggestions(
    page: Page, site: str
) -> None:
    configuration.loader.invalidate()
    log_in(page, site, INDEX + "search/?sift_form=testapp.articles")
    box = page.locator("#sift-preview-q")
    box.press_sequentially("garde", delay=30)
    option = page.get_by_role("listbox").get_by_role("option")
    expect(option).to_have_count(1)
    expect(box).to_have_attribute("aria-expanded", "true")
    results = Axe().run(page, context=".sift-console")
    assert not results.response["violations"], results.generate_report()
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    expect(box).to_have_value("Gardening")
    expect(page.locator(".sift-result-title").first).to_have_text("Gardening")


def test_the_search_previews_plan_follows_the_search(page: Page, site: str) -> None:
    log_in(page, site, INDEX + "search/?q=search")
    plan = page.locator(".sift-plan")
    summary = plan.locator("summary")
    expect(plan.get_by_role("table")).to_be_hidden()
    summary.press("Enter")
    expect(plan.get_by_role("row", name="Order")).to_contain_text("score desc")
    results = Axe().run(page, context=".sift-console")
    assert not results.response["violations"], results.generate_report()
    page.fill("#sift-preview-q", "")
    expect(plan).to_contain_text("all")
    expect(plan.get_by_text("Order", exact=True)).to_have_count(0)


def test_a_line_can_show_its_fields_name(page: Page, site: str) -> None:
    from django_sift.configuration import changes
    from django_sift.forms import managed
    from django_sift.suggestions.definition import SuggestionsEntry

    form = managed.managed_form(ArticleIndex, "testapp.articles")
    assert form is not None
    changes.save_suggestions(
        form,
        SuggestionsEntry(lines=(Line("title", Show.TITLE, labelled=True),)),
    )
    log_in(page, site, SUGGESTIONS)
    page.fill("#sift-suggest-typed", "garden")
    expect(page.locator("[data-sift-suggest-preview] [role=option]")).to_have_count(1)
    title = page.locator("[data-sift-suggest-preview] .sift-suggestion__title")
    expect(title).to_have_text("Title: Gardening")
