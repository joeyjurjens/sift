"""sift.js in a real browser (Playwright, headless Chromium)."""

from email.message import EmailMessage
from email.parser import BytesParser
from email.policy import default
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import Page, Request, expect

from python_sift import indexing
from tests.testapp.models import Article
from tests.testapp.sift import ArticleIndex

pytestmark = pytest.mark.browser


@pytest.fixture
def browser_context_args(browser_context_args):
    # Headless Chromium says so in its User-Agent; analytics skips those.
    return {**browser_context_args, "user_agent": "Mozilla/5.0 Chrome/140.0"}


@pytest.fixture
def site(live_server, transactional_db, settings) -> str:
    settings.SEARCH_INDEXING = {"mode": "off"}
    Article.objects.create(title="Django search", category="dev", views=500)
    Article.objects.create(title="Search engines", category="dev", views=50)
    Article.objects.create(title="Search for food", category="food", views=150)
    Article.objects.create(title="Gardening", category="home", views=10)
    indexing.update(ArticleIndex)
    return live_server.url


def test_html_mode_updates_results_and_facets_in_place(page: Page, site: str) -> None:
    page.goto(f"{site}/live/")
    page.evaluate("window.notReloaded = true")
    page.fill("[name=q]", "search")
    expect(page.locator("#total")).to_have_text("3 results")
    expect(page.locator("label", has_text="food (1)")).to_be_visible()
    page.get_by_label("food (1)").check()
    expect(page.locator("#total")).to_have_text("1 results")
    assert page.evaluate("window.notReloaded")
    assert "category=food" in page.url and "q=search" in page.url


def test_pagination_links_and_the_back_button(page: Page, site: str) -> None:
    page.goto(f"{site}/live/?q=search")
    page.evaluate("window.notReloaded = true")
    page.click("#next")
    expect(page.locator("[data-sift-results] li")).to_have_count(1)
    assert "page=2" in page.url
    page.go_back()
    expect(page.locator("[data-sift-results] li")).to_have_count(2)
    assert page.evaluate("window.notReloaded")


def test_a_shift_click_on_a_page_link_is_left_to_the_browser(
    page: Page, site: str
) -> None:
    page.goto(f"{site}/live/?q=search")
    with page.context.expect_page() as opened:
        page.click("#next", modifiers=["Shift"])
    opened.value.close()
    expect(page.locator("[data-sift-results] li")).to_have_count(2)
    assert "page=2" not in page.url


def test_autocomplete_suggests_highlights_and_selects_with_the_keyboard(
    page: Page, site: str
) -> None:
    page.goto(f"{site}/live/")
    page.locator("[name=q]").press_sequentially("search eng", delay=20)
    option = page.get_by_role("listbox").get_by_role("option")
    expect(option).to_have_count(1)
    expect(option.locator("mark").first).to_have_text("Search")
    expect(option.locator("mark").nth(1)).to_have_text("eng")
    expect(page.locator("[name=q]")).to_have_attribute("aria-expanded", "true")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    expect(page.locator("[name=q]")).to_have_value("Search engines")
    # The form was submitted: the selected text now ranks first.
    expect(page.locator("[data-sift-results] li").first).to_have_text("Search engines")
    expect(page.get_by_role("listbox")).to_be_hidden()


def test_json_mode_renders_with_the_callback(page: Page, site: str) -> None:
    page.goto(f"{site}/live-json/")
    page.fill("[name=q]", "gardening")
    expect(page.locator("#total")).to_have_text("1 results")
    expect(page.locator("#hits li")).to_have_text("Gardening")


def test_typing_is_one_history_entry_and_back_restores_the_form(
    page: Page, site: str
) -> None:
    page.goto(f"{site}/live/")
    start = page.evaluate("history.length")
    page.locator("[name=q]").press_sequentially("search", delay=120)
    expect(page.locator("#total")).to_have_text("3 results")
    assert page.evaluate("history.length") == start + 1, "one entry for the typed text"
    page.get_by_label("food (1)").check()
    expect(page.locator("#total")).to_have_text("1 results")
    assert page.evaluate("history.length") == start + 2
    page.go_back()
    expect(page.locator("#total")).to_have_text("3 results")
    expect(page.locator("[name=q]")).to_have_value("search")
    page.go_back()
    expect(page.locator("[name=q]")).to_have_value("")
    expect(page.locator("#total")).to_have_text("4 results")


def test_json_mode_starts_from_the_url_and_back_restores(page: Page, site: str) -> None:
    page.goto(f"{site}/live-json/?q=gardening")
    expect(page.locator("[name=q]")).to_have_value("gardening")
    expect(page.locator("#total")).to_have_text("1 results")
    page.fill("[name=q]", "food")
    expect(page.locator("#total")).to_have_text("1 results")
    expect(page.locator("#hits li")).to_have_text("Search for food")
    page.go_back()
    expect(page.locator("[name=q]")).to_have_value("gardening")
    expect(page.locator("#hits li")).to_have_text("Gardening")


def test_searches_settle_suggest_and_count_what_came_before(
    page: Page, site: str, settings
) -> None:
    from django.utils import timezone

    from django_sift.contrib.analytics.models import (
        SearchQueryDay,
        SearchReformulation,
    )

    settings.SEARCH_ANALYTICS = {"suggest_min_visitors": 2}
    SearchQueryDay.objects.create(
        index_name="testapp.article",
        query="search tips",
        day=timezone.localdate(),
        searches=4,
        visitors=2,
    )
    page.goto(f"{site}/live/")
    # Popular searches come first in the suggestions, as searches.
    page.locator("[name=q]").press_sequentially("sea", delay=20)
    first = page.get_by_role("listbox").get_by_role("option").first
    expect(first).to_have_class(
        "sift-autocomplete__option sift-autocomplete__option--search"
    )
    expect(first).to_contain_text("search tips")
    page.locator("[name=q]").fill("")
    # Typing live: counted once it stays put, not per keystroke.
    page.locator("[name=q]").press_sequentially("gardening", delay=20)
    expect(page.locator("#total")).to_have_text("1 results")
    page.wait_for_timeout(2000)
    assert list(
        SearchQueryDay.objects.exclude(query="search tips").values_list(
            "query", flat=True
        )
    ) == ["gardening"]
    # The next search, settled too, sends the one before.
    page.locator("[name=q]").fill("food")
    expect(page.locator("#total")).to_have_text("1 results")
    page.wait_for_timeout(2000)
    pair = SearchReformulation.objects.get()
    assert (pair.from_query, pair.to_query) == ("gardening", "food")


def beacon(request: Request) -> dict[str, str]:
    """The fields of a beacon sift.js posted (a multipart form)."""
    head = f"Content-Type: {request.headers['content-type']}\r\n\r\n".encode()
    message = BytesParser(policy=default).parsebytes(
        head + (request.post_data_buffer or b"")
    )
    assert isinstance(message, EmailMessage)
    return {
        str(part.get_param("name", header="content-disposition")): part.get_content()
        for part in message.iter_parts()
    }


def is_beacon(request: Request) -> bool:
    return request.method == "POST" and urlparse(request.url).path == "/live/"


def test_clicking_a_result_posts_its_position_and_id(page: Page, site: str) -> None:
    page.goto(f"{site}/live/?q=search")
    first = page.locator("[data-sift-hit]").first
    with page.expect_request(is_beacon) as posted:
        first.click(position={"x": 5, "y": 5})
    assert beacon(posted.value) == {
        "sift_click": "1",
        "sift_hit": first.get_attribute("data-sift-hit"),
    }
    assert parse_qs(urlparse(posted.value.url).query)["q"] == ["search"]


def test_a_convert_button_in_a_result_posts_the_conversion(
    page: Page, site: str
) -> None:
    page.goto(f"{site}/live/?q=search")
    second = page.locator("[data-sift-hit]").nth(1)
    with page.expect_request(is_beacon) as posted:
        second.locator("[data-sift-convert]").click()
    assert beacon(posted.value) == {
        "sift_click": "2",
        "sift_hit": second.get_attribute("data-sift-hit"),
        "sift_convert": "add_to_cart",
    }


def test_a_live_search_that_settles_posts_that_it_settled(
    page: Page, site: str
) -> None:
    page.goto(f"{site}/live/")
    with page.expect_request(is_beacon, timeout=5000) as posted:
        page.locator("[name=q]").press_sequentially("gardening", delay=20)
        expect(page.locator("#total")).to_have_text("1 results")
    assert beacon(posted.value) == {"sift_settled": "1"}
    assert parse_qs(urlparse(posted.value.url).query)["q"] == ["gardening"]
