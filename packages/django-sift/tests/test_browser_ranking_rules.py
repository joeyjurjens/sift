"""The ranking rule editor in a real browser: a rule made with the keyboard
alone, and the preview following it."""

import re

from django.contrib.auth.models import User

import pytest
from playwright.sync_api import Page, expect

from django_sift.models import RankingRule
from python_sift import indexing
from tests.testapp.models import Article
from tests.testapp.sift import ArticleIndex

pytestmark = pytest.mark.browser

BASE = "/admin/django_sift/searchindex/testapp.article/ranking-rules/"


@pytest.fixture
def editor(page: Page, live_server, transactional_db, settings) -> Page:
    settings.SEARCH_INDEXING = {"mode": "off"}
    # Equal matches are listed by id, as text: "10" before "9".
    for pk, title, category, views in (
        (1, "Search engines", "dev", 10),
        (2, "Search basics", "dev", 20),
        (3, "Search for food", "food", 30),
    ):
        Article.objects.create(pk=pk, title=title, category=category, views=views)
    indexing.update(ArticleIndex)
    User.objects.create_superuser("admin", "admin@example.com", "secret")
    page.goto(f"{live_server.url}/admin/login/?next={BASE}new/")
    page.fill("[name=username]", "admin")
    page.fill("[name=password]", "secret")
    page.press("[name=password]", "Enter")
    page.wait_for_url(f"**{BASE}new/")
    return page


def test_a_rule_is_made_with_the_keyboard_and_previewed_as_it_grows(editor: Page):
    page = editor
    page.get_by_label("Search to try it on").fill("search")
    page.get_by_label("Field", exact=True).focus()
    page.keyboard.type("Category")
    page.keyboard.press("Tab")
    page.keyboard.press("Tab")
    values = page.get_by_role("combobox", name="Values")
    expect(values).to_be_focused()
    options = page.get_by_role("listbox").get_by_role("option")
    expect(options).to_have_text(["dev2", "food1"])
    page.keyboard.type("fo")
    expect(options.first).to_have_text("food1")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    expect(page.locator(".sift-tag-chip")).to_have_text(["food×"])
    page.keyboard.press("Escape")
    expect(page.get_by_role("listbox")).to_be_hidden()
    expect(page.get_by_role("radio", name="Higher", exact=True)).to_be_checked()
    page.get_by_role("radio", name="Higher", exact=True).focus()
    page.keyboard.press("ArrowLeft")
    preview = page.locator("[data-sift-ranking-preview]")
    expect(preview).to_contain_text("With the rule")
    ranked = preview.locator("ol").last.locator("li")
    expect(ranked.first).to_contain_text("Search for food")
    expect(ranked.first).to_contain_text("Up 2 places")
    page.get_by_role("button", name="Save").focus()
    page.keyboard.press("Enter")
    page.wait_for_url(re.compile(rf"{BASE}\d+/$"))
    saved = RankingRule.objects.get()
    assert saved.conditions == [{"field": "category", "op": "is", "values": ["food"]}]
    assert saved.factor == 5, "much higher"


def test_each_field_gets_its_own_controls_and_rows_come_and_go(editor: Page):
    page = editor
    field = page.locator("[name$='-field']")
    compared = page.locator("[name$='-op']")
    expect(compared).to_be_hidden()
    field.select_option("views")
    compared.select_option("between")
    page.get_by_label("Lowest").fill("5")
    page.get_by_label("Highest").fill("25")
    add = page.get_by_role("button", name="Add a condition")
    add.click()
    field.nth(1).select_option("category")
    compared.nth(1).select_option("exists")
    expect(page.get_by_role("combobox", name="Values")).to_have_count(0)
    expect(page.locator("[data-sift-ranking-preview]")).to_contain_text(
        "2 items match."
    )
    for _ in range(3):
        add.click()
    expect(add).to_be_hidden()
    for _ in range(4):
        page.locator("[data-sift-condition]:visible .sift-remove").last.click()
    expect(page.locator("[data-sift-condition]:visible")).to_have_count(1)
    page.get_by_text("Advanced").click()
    page.get_by_label("Exact strength").fill("0.3")
    page.get_by_role("button", name="Save").click()
    page.wait_for_url(re.compile(rf"{BASE}\d+/$"))
    saved = RankingRule.objects.get()
    assert saved.conditions == [{"field": "views", "op": "between", "values": [5, 25]}]
    assert saved.factor == 0.3
    expect(page.get_by_label("Highest")).to_have_value("25")


def test_the_tried_search_follows_the_rules_words_until_another_is_tried(editor: Page):
    page = editor
    tried = page.get_by_label("Search to try it on")
    words = page.locator("[name=query]")
    expect(page.get_by_text("Match", exact=True)).to_be_hidden()
    words.fill("engines")
    expect(tried).to_have_value("engines")
    expect(page.locator("[data-sift-match]")).to_be_visible()
    tried.fill("food")
    words.fill("basics")
    expect(tried).to_have_value("food")
    page.locator("[name=when_field]").select_option("category")
    value = page.locator("[data-sift-when-value]").get_by_role("combobox")
    value.fill("dev")
    value.press("Enter")
    expect(page.locator("[name=when_value]")).to_have_value("dev")
    value.press("Backspace")
    expect(page.locator("[name=when_value]")).to_have_value("")


def test_enter_waits_for_values_that_are_still_loading(editor: Page):
    page = editor
    held = []
    page.route("**/values/**", lambda route: held.append(route))
    page.locator("[name=when_field]").select_option("category")
    value = page.locator("[data-sift-when-value]").get_by_role("combobox")
    with page.expect_request("**/values/**"):
        value.fill("DEV")
    value.press("Enter")
    expect(page.locator("[name=when_value]")).to_have_value("")
    for route in held:
        route.continue_()
    expect(page.locator("[name=when_value]")).to_have_value("dev")
