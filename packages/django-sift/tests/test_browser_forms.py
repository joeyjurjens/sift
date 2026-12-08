"""Search forms in a real browser: plain forms, sift.js in both modes, the admin."""

import re

from django.contrib.auth.models import User

import pytest
from playwright.sync_api import Locator, Page, Route, expect

from python_sift import indexing
from tests.testapp.models import Article, Topic
from tests.testapp.sift import ArticleIndex

pytestmark = pytest.mark.browser


# Delays the response for one query, to stand in for a slow network.
SLOW_FETCH = """
const original = window.fetch;
window.fetch = (input, init) => {
  const slow = String(input).includes("q=search");
  return new Promise((resolve) => setTimeout(resolve, slow ? 1500 : 0))
    .then(() => original(input, init));
};
"""


@pytest.fixture
def site(live_server, transactional_db, settings) -> str:
    settings.SEARCH_INDEXING = {"mode": "off"}
    # Facets without values stay off pages, so tags and topics get some.
    django = Article.objects.create(
        title="Django search", category="dev", tags="python", views=500
    )
    django.topics.add(Topic.objects.create(name="web"))
    Article.objects.create(title="Search engines", category="dev", views=50)
    Article.objects.create(title="Search for food", category="food", views=150)
    Article.objects.create(title="Gardening", category="home", views=10)
    indexing.update(ArticleIndex)
    return live_server.url


def not_reloaded(page: Page) -> None:
    page.evaluate("window.notReloaded = true")


def still_same_page(page: Page) -> bool:
    return bool(page.evaluate("window.notReloaded === true"))


def test_plain_form_submits_and_keeps_its_values(page: Page, site: str) -> None:
    page.goto(f"{site}/search/")
    page.get_by_label("Development (2)").check()
    page.fill("[name=q]", "search")
    page.press("[name=q]", "Enter")
    expect(page.get_by_text("2 results")).to_be_visible()
    assert "q=search" in page.url and "category=dev" in page.url
    expect(page.locator("[name=q]")).to_have_value("search")
    expect(page.get_by_label("Development (2)")).to_be_checked()


def test_plain_form_shows_errors_and_still_searches(page: Page, site: str) -> None:
    page.goto(f"{site}/search/?views_min=lots")
    expect(page.locator(".errorlist")).to_be_visible()
    expect(page.get_by_text("4 results")).to_be_visible()


def test_sort_reorders_in_place(page: Page, site: str) -> None:
    page.goto(f"{site}/live/")
    not_reloaded(page)
    page.select_option("[name=sort]", "popular")
    expect(page).to_have_url(re.compile(r"sort=popular"))
    expect(page.locator("[data-sift-results] li")).to_have_text(
        ["Django search", "Search for food"]
    )
    assert still_same_page(page)


def test_ranges_and_checkboxes_filter_in_place(page: Page, site: str) -> None:
    page.goto(f"{site}/live/")
    not_reloaded(page)
    page.fill("[name=views_min]", "100")
    page.press("[name=views_min]", "Tab")
    expect(page.locator("#total")).to_have_text("2 results")
    page.fill("[name=views_min]", "")
    page.press("[name=views_min]", "Tab")
    expect(page.locator("#total")).to_have_text("4 results")
    page.get_by_label("popular").check()
    expect(page.locator("#total")).to_have_text("2 results")
    assert still_same_page(page)


def test_errors_come_and_go_in_place(page: Page, site: str) -> None:
    # Browsers won't type letters into number inputs; a link can carry them.
    page.goto(f"{site}/live/?views_min=lots")
    expect(page.locator("#errors .errorlist")).to_be_visible()
    expect(page.locator("#total")).to_have_text("4 results")
    not_reloaded(page)
    page.fill("[name=views_min]", "100")
    page.press("[name=views_min]", "Tab")
    expect(page.locator("#total")).to_have_text("2 results")
    expect(page.locator("#errors .errorlist")).to_have_count(0)
    assert still_same_page(page)


def test_unchecking_a_facet_brings_everything_back(page: Page, site: str) -> None:
    page.goto(f"{site}/live/")
    page.get_by_label("food (1)").check()
    expect(page.locator("#total")).to_have_text("1 results")
    page.get_by_label("food (1)").uncheck()
    expect(page.locator("#total")).to_have_text("4 results")


def test_a_slow_outdated_response_never_wins(page: Page, site: str) -> None:
    page.add_init_script(SLOW_FETCH)
    page.goto(f"{site}/live/")
    page.fill("[name=q]", "search")
    page.wait_for_timeout(500)  # its request is under way, and slow
    expect(page.locator("form")).to_have_class("sift-loading")
    page.fill("[name=q]", "gardening")
    expect(page.locator("#total")).to_have_text("1 results")
    page.wait_for_timeout(1800)  # long after the slow one would have come back
    expect(page.locator("#total")).to_have_text("1 results")
    expect(page.locator("form")).not_to_have_class("sift-loading")


def test_events_announce_each_search(page: Page, site: str) -> None:
    page.goto(f"{site}/live/")
    page.evaluate(
        """window.loaded = [];
        document.querySelector("form").addEventListener("sift:loaded",
          (event) => window.loaded.push(String(event.detail.url)))"""
    )
    page.get_by_label("food (1)").check()
    expect(page.locator("#total")).to_have_text("1 results")
    assert page.evaluate("window.loaded.length") == 1
    assert "category=food" in page.evaluate("window.loaded[0]")


def test_json_form_is_built_from_the_description(page: Page, site: str) -> None:
    page.goto(f"{site}/live-form-json/")
    expect(page.locator("#facet-category legend")).to_have_text("Category")
    expect(page.get_by_label("Development (2)")).to_be_visible()
    expect(page.locator("#sort option")).to_have_text(["Relevance", "Most viewed"])
    expect(page.locator("[name=views_min]")).to_be_visible()


def test_json_form_starts_from_the_address(page: Page, site: str) -> None:
    # The facets only exist after the first answer; a shared link keeps them.
    page.goto(f"{site}/live-form-json/?category=food&views_min=100")
    expect(page.locator("#total")).to_have_text("1 results")
    expect(page.get_by_label("food (1)")).to_be_checked()
    expect(page.locator("[name=views_min]")).to_have_value("100")
    assert "category=food" in page.url and "views_min=100" in page.url


def test_json_multi_select_facets_keep_their_alternatives(
    page: Page, site: str
) -> None:
    page.goto(f"{site}/live-form-json/")
    page.get_by_label("Development (2)").check()
    expect(page.locator("#total")).to_have_text("2 results")
    # Still offered, with their own counts: the facet is multi-select.
    page.get_by_label("food (1)").check()
    expect(page.locator("#total")).to_have_text("3 results")
    expect(page.get_by_label("Development (2)")).to_be_checked()


def test_json_pages_load_in_place_and_back_returns(page: Page, site: str) -> None:
    page.goto(f"{site}/live-form-json/")
    not_reloaded(page)
    page.select_option("#sort", "popular")
    expect(page.locator("#hits li")).to_have_text(["Django search", "Search for food"])
    page.locator("#pages").get_by_role("link", name="2").click()
    expect(page.locator("#hits li")).to_have_text(["Search engines", "Gardening"])
    assert "page=2" in page.url and still_same_page(page)
    page.go_back()
    expect(page.locator("#hits li")).to_have_text(["Django search", "Search for food"])
    expect(page.locator("#sort")).to_have_value("popular")


def test_a_range_filters_a_json_rendered_page(page: Page, site: str) -> None:
    page.goto(f"{site}/live-form-json/")
    page.fill("[name=views_max]", "100")
    page.press("[name=views_max]", "Tab")
    expect(page.locator("#total")).to_have_text("2 results")


def test_autocomplete_closes_with_escape_and_selects_with_the_mouse(
    page: Page, site: str
) -> None:
    page.goto(f"{site}/live/")
    box = page.locator("[name=q]")
    box.press_sequentially("s", delay=30)
    page.wait_for_timeout(400)
    expect(page.get_by_role("listbox")).to_be_hidden(), "one letter: too short"
    box.press_sequentially("ea", delay=30)
    options = page.get_by_role("listbox").get_by_role("option")
    expect(options).to_have_count(3)
    box.press("Escape")
    expect(page.get_by_role("listbox")).to_be_hidden()
    box.press_sequentially("r", delay=30)
    options.filter(has_text="Search for food").click()
    expect(box).to_have_value("Search for food")
    expect(page.locator("[data-sift-results] li").first).to_have_text("Search for food")


def test_admin_preview_searches_as_you_type_and_pins(page: Page, site: str) -> None:
    User.objects.create_superuser("admin", "admin@example.com", "secret")
    preview = "/admin/django_sift/searchindex/testapp.article/search/"
    page.goto(f"{site}/admin/login/?next={preview}")
    page.fill("[name=username]", "admin")
    page.fill("[name=password]", "secret")
    page.press("[name=password]", "Enter")
    not_reloaded(page)
    # A combobox: it drops down the page's suggestions as visitors get them.
    # Exact, so the "Search page" picker beside it doesn't match too.
    box = page.get_by_role("combobox", name="Search", exact=True)
    box.press_sequentially("search", delay=40)
    expect(page.locator(".sift-results-head")).to_contain_text("3 results")
    expect(box).to_be_focused()
    box.press("Escape")
    page.get_by_label("dev (2)").check()
    expect(page.locator(".sift-results-head")).to_contain_text("2 results")
    assert "category=dev" in page.url and still_same_page(page)
    page.locator(".sift-result").nth(1).get_by_role("button", name="Pin to top").click()
    expect(page.get_by_text("to the top for “search”")).to_be_visible()
    expect(page.locator(".sift-result").first).to_have_class(
        re.compile("sift-result-pinned")
    )


def test_a_console_post_whose_answer_cant_be_swapped_in_is_sent_once(
    page: Page, site: str
) -> None:
    User.objects.create_superuser("admin", "admin@example.com", "secret")
    preview = "/admin/django_sift/searchindex/testapp.article/search/"
    page.goto(f"{site}/admin/login/?next={preview}%3Fq%3Dsearch")
    page.fill("[name=username]", "admin")
    page.fill("[name=password]", "secret")
    page.press("[name=password]", "Enter")
    posts = []

    def broken(route: Route) -> None:
        posts.append(route.request.method)
        route.fulfill(
            status=500,
            content_type="text/html",
            body="<html><body><h1>Server error</h1></body></html>",
        )

    page.route("**/preview/curate/", broken)
    page.locator(".sift-result").first.get_by_role("button", name="Pin to top").click()
    expect(page.get_by_role("heading", name="Server error")).to_be_visible()
    assert posts == ["POST"], "posting again would pin twice, or charge twice"


def test_console_menus_close_on_a_click_elsewhere_after_moving_around(
    page: Page, site: str
) -> None:
    User.objects.create_superuser("admin", "admin@example.com", "secret")
    overview = "/admin/django_sift/searchindex/testapp.article/"
    page.goto(f"{site}/admin/login/?next={overview}")
    page.fill("[name=username]", "admin")
    page.fill("[name=password]", "secret")
    page.press("[name=password]", "Enter")
    page.get_by_role("link", name="Fields").first.click()
    page.get_by_role("link", name="Overview").first.click()
    menu = page.locator("details[data-sift-menu]").first
    menu.locator("summary").click()
    expect(menu).to_have_attribute("open", "")
    page.locator("h1").first.click()
    expect(menu).not_to_have_attribute("open", "")


def test_admin_adds_a_facet_that_appears_on_the_configured_page(
    page: Page, site: str
) -> None:
    from django_sift import configuration
    from django_sift.configuration import drift

    drift.record_applied(ArticleIndex, "default")
    User.objects.create_superuser("admin", "admin@example.com", "secret")
    fields = "/admin/django_sift/searchindex/testapp.article/fields/"
    page.goto(f"{site}/admin/login/?next={fields}")
    page.fill("[name=username]", "admin")
    page.fill("[name=password]", "secret")
    page.press("[name=password]", "Enter")
    # Add a field from the documents' attributes, relabelled.
    page.get_by_role("link", name="Add a field").click()
    page.get_by_role("checkbox", name="Size", exact=True).check()
    page.fill("[name=n-meta-size-label]", "Length")
    page.get_by_role("button", name="Add the ticked fields").click()
    expect(page.get_by_text("Added size. A rebuild fills them in.")).to_be_visible()
    expect(page.locator("h1", has_text="Length")).to_be_visible()
    # Turn another field's facet off, on its own page.
    page.get_by_role("link", name="All fields").click()
    page.get_by_role("link", name="Category", exact=True).click()
    yes_no(page, "Show as a filter list with counts").get_by_role(
        "radio", name="No"
    ).check()
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text("Saved category.")).to_be_visible()
    configuration.loader.invalidate()  # this process's cache; others poll
    page.reload()
    page.locator(".sift-btn-attention").click()  # "N changes waiting"
    page.once("dialog", lambda dialog: dialog.accept())  # "Rebuild …?"
    page.get_by_role("button", name="Rebuild now").click()
    expect(page.locator(".sift-btn-attention")).to_have_count(0)  # rebuilt
    page.goto(f"{site}/configured/")
    legends = page.locator("legend")
    expect(legends.first).to_have_text(re.compile(r"^Tags"))
    expect(page.get_by_text("Length")).to_be_visible()
    expect(page.locator("legend", has_text="Category")).to_have_count(0)
    page.get_by_label("long (2)").check()
    page.locator("form").evaluate("form => form.submit()")
    expect(page.get_by_text("2 results")).to_be_visible()


def test_admin_buckets_with_live_counts_reach_the_configured_page(
    page: Page, site: str
) -> None:
    from django_sift import configuration
    from django_sift.models import FieldConfig

    # Buckets count values: views is made a facet (data), then shown as
    # buckets on the index's default form (presentation).
    FieldConfig.objects.create(
        index_name="testapp.article", name="views", facetable=True
    )
    configuration.loader.invalidate()
    User.objects.create_superuser("admin", "admin@example.com", "secret")
    forms = "/admin/django_sift/searchindex/testapp.article/forms/testapp.article/"
    page.goto(f"{site}/admin/login/?next={forms}")
    page.fill("[name=username]", "admin")
    page.fill("[name=password]", "secret")
    page.press("[name=password]", "Enter")
    page.locator("[data-sift-entry=views] summary").click()
    page.locator(".sift-buckets-toggle[data-field=views]").click()
    editor = page.locator("#sift-buckets-views")
    editor.get_by_role("button", name="+ Add a range").click()
    editor.locator("input.sift-be-bound").nth(0).fill("100")
    expect(editor.locator("input.sift-be-label")).to_have_attribute(
        "placeholder", "100 & up"
    )
    # Live counts from the engine, and the documents below the threshold.
    expect(editor.locator(".sift-be-count")).to_have_text("2")
    expect(editor.get_by_text("2 of 4 items are below every threshold")).to_be_visible()
    editor.get_by_role("button", name="+ Add a range").click()
    editor.locator("input.sift-be-bound").nth(3).fill("100")
    expect(editor.get_by_text("Every item with a value is in")).to_be_visible()
    page.get_by_role("button", name="Save").click()
    expect(page.get_by_text("Saved Standard search page.")).to_be_visible()
    configuration.loader.invalidate()  # this process's cache; others poll
    page.goto(f"{site}/configured/")
    page.get_by_label("100 & up (2)").check()
    page.locator("form").evaluate("form => form.submit()")
    expect(page.get_by_text("2 results")).to_be_visible()
    expect(page.get_by_label("Under 100 (2)")).to_be_visible()


def test_admin_groups_values_into_one_facet_value(page: Page, site: str) -> None:
    from django_sift import configuration
    from django_sift.configuration import drift

    Article.objects.create(title="Navy one", category="navy", views=5)
    Article.objects.create(title="Sky one", category="sky blue", views=5)
    indexing.update(ArticleIndex)
    drift.record_applied(ArticleIndex, "default")
    User.objects.create_superuser("admin", "admin@example.com", "secret")
    field = "/admin/django_sift/searchindex/testapp.article/fields/category/"
    page.goto(f"{site}/admin/login/?next={field}")
    page.fill("[name=username]", "admin")
    page.fill("[name=password]", "secret")
    page.press("[name=password]", "Enter")
    editor = page.locator(".sift-value-groups")
    # Every raw value is listed with its count; none grouped yet.
    expect(editor.locator(".sift-vg-values li", has_text="sky blue")).to_be_visible()
    editor.get_by_role("button", name="✨ Suggest groups").click()
    expect(editor.locator(".sift-vg-label").first).to_have_value("Blue")
    expect(editor.locator(".sift-vg-card").first).to_contain_text("2 values")
    # Put an ungrouped value in a new group from the values list.
    editor.locator(".sift-vg-values li", has_text="food").locator(
        "select"
    ).select_option(label="New group")
    expect(editor.locator(".sift-vg-label").last).to_have_value("Food")
    expect(editor.locator(".sift-vg-facet")).to_contain_text("Blue")
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text("Saved category.")).to_be_visible()
    page.locator(".sift-btn-attention").click()  # "N changes waiting"
    page.once("dialog", lambda dialog: dialog.accept())  # "Rebuild …?"
    page.get_by_role("button", name="Rebuild now").click()
    expect(page.locator(".sift-btn-attention")).to_have_count(0)  # rebuilt
    configuration.loader.invalidate()
    page.goto(f"{site}/configured/")
    page.get_by_label("Blue (2)").check()
    page.locator("form").evaluate("form => form.submit()")
    expect(page.get_by_text("2 results")).to_be_visible()


def test_admin_adjusts_a_form_defined_in_code(page: Page, site: str) -> None:
    User.objects.create_superuser("admin", "admin@example.com", "secret")
    forms = "/admin/django_sift/searchindex/testapp.article/forms/"
    page.goto(f"{site}/admin/login/?next={forms}")
    page.fill("[name=username]", "admin")
    page.fill("[name=password]", "secret")
    page.press("[name=password]", "Enter")
    page.get_by_role("link", name="Article search").click()
    expect(page.get_by_text("Set up by your developer")).to_be_visible()
    preview = page.locator("[data-sift-builder-preview]")
    expect(preview.locator("legend", has_text="Category")).to_be_visible()
    # The search box is locked by the code; the rest can be adjusted.
    expect(page.locator("[data-sift-entry=q]")).to_contain_text(
        "Fixed by your developer"
    )
    page.locator("[data-sift-entry=category] summary").click()
    page.fill("[name=e-category-label]", "Section")
    # The preview follows before saving.
    expect(preview.locator("legend", has_text="Section")).to_be_visible()
    page.locator(
        "[data-sift-entry=category] .sift-widget-choice", has_text="Dropdown"
    ).click()
    expect(preview.locator("select[name=category]")).to_be_visible()
    page.locator("[data-sift-entry=tags] summary").click()
    page.locator("[name=e-tags-shown][value=no]").check()
    expect(preview.locator("legend", has_text="Tags")).to_have_count(0)
    views = page.locator("[data-sift-entry=views]")
    views.get_by_role("button", name="Move views up").click()
    views.get_by_role("button", name="Move views up").click()
    expect(page.locator("[data-sift-entry]").nth(1)).to_have_attribute(
        "data-sift-entry", "views"
    )
    page.locator(".sift-add-card summary").click()
    page.select_option("[name=add-field]", "topics")
    expect(preview.locator("legend", has_text="Topics")).to_be_visible()
    # The preview can be tried: ticking a value narrows the counts.
    expect(preview.get_by_text("4 items before filtering")).to_be_visible()
    preview.locator("fieldset", has_text="Popular").get_by_label("Yes").check()
    expect(preview.get_by_text("2 items match")).to_be_visible()
    # The entry's heading follows its label.
    expect(page.locator("[data-sift-entry=category] summary strong")).to_have_text(
        "Section"
    )
    page.get_by_role("button", name="Save").click()
    expect(page.get_by_text("Saved Article search. Added: topics.")).to_be_visible()
    from django_sift import configuration
    from django_sift.models import FormSetting

    assert FormSetting.objects.get(name="category").widget == "dropdown"
    configuration.loader.invalidate()
    page.goto(f"{site}/managed/")
    expect(page.get_by_text("Section")).to_be_visible()
    expect(page.locator("legend", has_text="Tags")).to_have_count(0)
    expect(page.locator("legend", has_text="Topics")).to_have_count(1)


def test_admin_sets_a_widgets_options(page: Page, site: str) -> None:
    User.objects.create_superuser("admin", "admin@example.com", "secret")
    builder = "/admin/django_sift/searchindex/testapp.article/forms/testapp.articles/"
    page.goto(f"{site}/admin/login/?next={builder}")
    page.fill("[name=username]", "admin")
    page.fill("[name=password]", "secret")
    page.press("[name=password]", "Enter")
    entry = page.locator("[data-sift-entry=category]")
    entry.locator("summary").click()
    # Only the chosen widget's options show.
    expect(entry.get_by_label("Shown at first")).to_be_visible()
    entry.locator(".sift-widget-choice", has_text="Dropdown").click()
    expect(entry.get_by_label("Shown at first")).to_be_hidden()
    entry.locator(".sift-widget-choice", has_text="Checkboxes").click()
    entry.get_by_label("Shown at first").fill("1")
    preview = page.locator("[data-sift-builder-preview]")
    expect(preview.get_by_text("Show 2 more")).to_be_visible()
    page.get_by_role("button", name="Save").click()
    expect(page.get_by_text("Saved Article search.")).to_be_visible()
    from django_sift.models import FormSetting

    saved = FormSetting.objects.get(name="category")
    assert (saved.widget, saved.widget_options) == ("", {"visible": 1})


def test_a_long_facet_finds_the_values_it_left_out(page: Page, site: str) -> None:
    page.goto(f"{site}/live/widgets/")
    not_reloaded(page)
    box = page.get_by_label("Find a value of Category")
    expect(page.get_by_label("dev (2)")).to_be_visible()
    expect(page.get_by_label("food (1)")).to_be_hidden()
    expect(page.locator("summary")).to_have_text("Show 1 more")
    expect(page.get_by_label("home (1)")).to_have_count(0)
    box.fill("ho")
    expect(page.get_by_label("home (1)")).to_be_visible()
    expect(page.get_by_label("dev (2)")).to_be_hidden()
    box.press("Enter")
    page.get_by_label("home (1)").check()
    expect(page.locator("#total")).to_have_text("1 results")
    expect(page.get_by_label("home (1)")).to_be_checked()
    assert page.locator("input[name=category][value=home]").count() == 1
    box = page.get_by_label("Find a value of Category")
    box.fill("zz")
    expect(page.get_by_text("No values match.")).to_be_visible()
    box.fill("")
    expect(page.get_by_label("dev (2)")).to_be_visible()
    assert still_same_page(page)
    assert "sift_facet" not in page.url


def test_without_javascript_the_box_stays_hidden(browser, site: str) -> None:
    context = browser.new_context(java_script_enabled=False)
    page = context.new_page()
    page.goto(f"{site}/live/widgets/")
    expect(page.get_by_label("Find a value of Category")).to_be_hidden()
    page.locator("summary").click()
    expect(page.get_by_label("food (1)")).to_be_visible()
    context.close()


def test_the_console_preview_runs_facet_search_boxes(page: Page, site: str) -> None:
    from django_sift import configuration
    from django_sift.models import FormSetting

    FormSetting.objects.create(
        form="testapp.articles", name="category", widget_options={"search": "always"}
    )
    configuration.loader.invalidate()
    User.objects.create_superuser("admin", "admin@example.com", "secret")
    preview = "/admin/django_sift/searchindex/testapp.article/search/?sift_form=testapp.articles"
    page.goto(
        f"{site}/admin/login/?next={preview.replace('?', '%3F').replace('=', '%3D')}"
    )
    page.fill("[name=username]", "admin")
    page.fill("[name=password]", "secret")
    page.press("[name=password]", "Enter")
    page.goto(f"{site}{preview}")
    box = page.get_by_label("Find a value of Category")
    box.fill("ho")
    expect(page.get_by_label("home (1)")).to_be_visible()
    expect(page.get_by_label("Development (2)")).to_be_hidden()
    page.get_by_label("home (1)").check()
    expect(page.locator(".sift-result")).to_have_count(1)
    # After the swap, the box runs again.
    page.get_by_label("Find a value of Category").fill("fo")
    expect(page.get_by_label("food (1)")).to_be_visible()


def test_admin_curates_a_search_by_finding_documents(page: Page, site: str) -> None:
    from django_sift.models import Curation

    User.objects.create_superuser("admin", "admin@example.com", "secret")
    new = "/admin/django_sift/searchindex/testapp.article/merchandising/new/"
    page.goto(f"{site}/admin/login/?next={new}")
    page.fill("[name=username]", "admin")
    page.fill("[name=password]", "secret")
    page.press("[name=password]", "Enter")
    # The finder shows once the page's script runs; type after that.
    expect(page.get_by_label("Find items to pin or hide")).to_be_visible()
    page.fill("[name=query]", "search")
    preview = page.locator("[data-sift-curation-preview]")
    expect(preview).to_contain_text("3 results for “search”")
    page.get_by_label("Find items to pin or hide").fill("gardening")
    found = page.locator("[data-sift-found] li", has_text="Gardening")
    found.get_by_role("button", name="Pin").click()
    expect(page.locator("[data-sift-list=pinned]")).to_contain_text("Gardening")
    # Pinned on top in the preview, before saving.
    expect(preview.locator("li").first).to_contain_text("Gardening")
    page.get_by_label("Find items to pin or hide").fill("engines")
    page.locator("[data-sift-found] li", has_text="Search engines").get_by_role(
        "button", name="Hide"
    ).click()
    expect(preview).to_contain_text("1 hidden")
    page.get_by_role("button", name="Save").click()
    expect(page.get_by_text("Saved the pinned results for “search”.")).to_be_visible()
    saved = Curation.objects.get()
    assert len(saved.pinned) == 1 and len(saved.hidden) == 1


def test_admin_tunes_what_text_search_reads(page: Page, site: str) -> None:
    from django_sift.models import SearchProfile

    User.objects.create_superuser("admin", "admin@example.com", "secret")
    main = "/admin/django_sift/searchindex/testapp.article/relevance/profiles/main/"
    page.goto(f"{site}/admin/login/?next={main}")
    page.fill("[name=username]", "admin")
    page.fill("[name=password]", "secret")
    page.press("[name=password]", "Enter")
    add = page.get_by_role("button", name="Add a field")
    expect(add).to_be_visible()
    preview = page.locator("[data-sift-profile-preview]")
    # It compares at once, with a word from the documents.
    expect(preview).to_contain_text("With your changes")
    page.get_by_label("Text to try").fill("food")
    expect(preview).to_contain_text("Search for food")
    # Read only the body: "food" is in the title, so nothing matches.
    rows = page.locator("[data-sift-entries] tr")
    rows.nth(0).locator(".sift-remove").click()
    rows.nth(1).locator(".sift-remove").click()
    add.click()
    rows.last.locator("select").first.select_option("body")
    expect(preview.locator(".sift-compare > div").last).to_contain_text("0 results")
    page.get_by_role("button", name="Save").click()
    expect(page.get_by_text("Saved “The search box”.")).to_be_visible()
    assert [f.field for f in SearchProfile.objects.get().fields.all()] == ["body"]


def test_admin_adds_a_rule_and_tries_it_in_the_preview(page: Page, site: str) -> None:
    User.objects.create_superuser("admin", "admin@example.com", "secret")
    builder = "/admin/django_sift/searchindex/testapp.article/forms/testapp.articles/"
    page.goto(f"{site}/admin/login/?next={builder}")
    page.fill("[name=username]", "admin")
    page.fill("[name=password]", "secret")
    page.press("[name=password]", "Enter")
    preview = page.locator("[data-sift-builder-preview]")
    expect(preview.locator("legend", has_text="Tags")).to_have_count(1)
    page.get_by_role("button", name="Add a rule").click()
    page.fill("[name=rules-0-when]", "category")
    page.fill("[name=rules-0-equals]", "food")
    page.select_option("[name=rules-0-name]", "tags")
    page.select_option("[name=rules-0-show]", "hide")
    # Elsewhere the page stays; on a page about food, tags go.
    expect(preview.locator("legend", has_text="Tags")).to_have_count(1)
    page.fill("#sift-about-name", "category")
    page.fill("#sift-about-value", "food")
    expect(preview.locator("legend", has_text="Tags")).to_have_count(0)
    page.get_by_role("button", name="Save").click()
    expect(page.get_by_text("Saved Article search.")).to_be_visible()
    from django_sift import configuration

    configuration.loader.invalidate()
    page.goto(f"{site}/managed/c/food/")
    expect(page.locator("legend", has_text="Tags")).to_have_count(0)
    page.goto(f"{site}/managed/c/dev/")
    expect(page.locator("legend", has_text="Tags")).to_have_count(1)


def log_in_to(page: Page, site: str, path: str) -> None:
    User.objects.create_superuser("admin", "admin@example.com", "secret")
    page.goto(f"{site}/admin/login/?next={path}")
    page.fill("[name=username]", "admin")
    page.fill("[name=password]", "secret")
    page.press("[name=password]", "Enter")


def yes_no(page: Page, label: str) -> Locator:
    """The Yes | No pair of the setting labelled ``label``."""
    return page.get_by_role("radiogroup", name=label, exact=True)


def test_yes_no_is_a_pair_of_radios_the_keyboard_moves_between(
    page: Page, site: str
) -> None:
    log_in_to(
        page, site, "/admin/django_sift/searchindex/testapp.article/fields/title/"
    )
    facet = yes_no(page, "Show as a filter list with counts")
    no = facet.get_by_role("radio", name="No")
    expect(no).to_be_checked()
    no.focus()
    page.keyboard.press("ArrowLeft")
    expect(facet.get_by_role("radio", name="Yes")).to_be_checked()
    expect(page.locator("[data-sift-savebar]")).to_be_visible()


def test_the_save_bar_shows_only_while_there_are_unsaved_changes(
    page: Page, site: str
) -> None:
    log_in_to(
        page, site, "/admin/django_sift/searchindex/testapp.article/fields/title/"
    )
    bar = page.locator("[data-sift-savebar]")
    expect(bar).to_be_hidden()
    facet = yes_no(page, "Show as a filter list with counts")
    facet_row = page.locator(".sift-row", has=facet)
    expect(facet_row.get_by_text("Default", exact=True)).to_be_visible()
    facet.get_by_role("radio", name="Yes").check()
    expect(bar).to_be_visible()
    expect(bar).to_contain_text("Unsaved changes")
    expect(facet_row.get_by_text("Changed here (default: No)")).to_be_visible()
    expect(facet_row.get_by_role("button", name="Undo")).to_be_visible()
    # Discarding brings the page back as saved, with no bar.
    bar.get_by_role("button", name="Discard").click()
    expect(bar).to_be_hidden()
    expect(facet.get_by_role("radio", name="No")).to_be_checked()
    # Undone by hand, the setting keeps the default again.
    facet.get_by_role("radio", name="Yes").check()
    facet_row.get_by_role("button", name="Undo").click()
    expect(facet.get_by_role("radio", name="No")).to_be_checked()
    expect(facet.get_by_role("radio", name="No")).to_be_focused()
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text("Saved title.")).to_be_visible()
    from django_sift.models import FieldConfig

    assert not FieldConfig.objects.filter(facetable__isnull=False).exists()


def test_synonyms_typed_as_chips_post_the_rule_as_text(page: Page, site: str) -> None:
    from django_sift.models import SynonymRule

    relevance = "/admin/django_sift/searchindex/testapp.article/relevance/"
    log_in_to(page, site, f"{relevance}?tab=synonyms")
    both = page.get_by_role("textbox", name="Words that mean the same")
    both.fill("tv")
    both.press("Enter")
    both.press_sequentially("television, telly")
    page.get_by_role("button", name="Add", exact=True).click()
    expect(page.locator(".sift-rule", has_text="telly")).to_have_count(1)
    page.get_by_role("button", name="Only one way?").click()
    searched = page.get_by_role("textbox", name="When someone searches")
    searched.fill("film")
    searched.press("Enter")
    page.get_by_role("textbox", name="also find").fill("movie")
    page.get_by_role("button", name="Add", exact=True).click()
    expect(page.locator(".sift-rule")).to_have_count(2)
    assert sorted(SynonymRule.objects.values_list("rule", flat=True)) == [
        "film => movie",
        "tv, television, telly",
    ]
    # Editing opens the rule's words as chips; a chip's × takes one out.
    rule = page.locator(".sift-rule", has_text="telly")
    rule.get_by_role("button", name="Edit “tv, television, telly”").click()
    rule.get_by_role("button", name="Remove telly").click()
    rule.get_by_role("button", name="Save").click()
    expect(page.locator(".sift-rule", has_text="telly")).to_have_count(0)
    assert SynonymRule.objects.filter(rule="tv, television").exists()


def test_stopwords_typed_as_chips_are_saved(page: Page, site: str) -> None:
    from django_sift.models import StopwordList

    relevance = "/admin/django_sift/searchindex/testapp.article/relevance/"
    log_in_to(page, site, f"{relevance}?tab=stopwords")
    words = page.get_by_role("textbox", name="Ignored in every search")
    words.press_sequentially("the a of")
    page.get_by_role("button", name="Save ignored words").click()
    expect(page.get_by_text("Saved the ignored words.")).to_be_visible()
    assert StopwordList.objects.get().words == "the, a, of"


def test_a_code_variant_previews_its_cleaning_and_joins_the_text_search(
    page: Page, site: str
) -> None:
    from django_sift.models import FieldConfig, SearchProfile

    Article.objects.create(title="Desk lamp", category="AB-12/3")
    indexing.update(ArticleIndex)
    User.objects.create_superuser("admin", "admin@example.com", "secret")
    field = "/admin/django_sift/searchindex/testapp.article/fields/category/"
    page.goto(f"{site}/admin/login/?next={field}")
    page.fill("[name=username]", "admin")
    page.fill("[name=password]", "secret")
    page.press("[name=password]", "Enter")
    page.get_by_role("link", name="Set up").click()
    form = page.locator("form.sift-variant-add")
    expect(form.get_by_text("In the search box", exact=True)).to_be_visible()
    form.get_by_placeholder("Try what a visitor types").fill("ab 12")
    expect(form.get_by_text("“ab 12” is compared as")).to_be_visible()
    expect(form.locator(".sift-token-met", has_text="ab123")).to_be_visible()
    form.locator("input[name=recipe][value=exact]").check()
    expect(form.get_by_text("In the search box", exact=True)).to_be_hidden()
    expect(form.get_by_text("Ignore when comparing")).to_be_visible()
    form.locator("input[name=recipe][value=whole]").check()
    form.get_by_role("button", name="Add this way to match").click()
    expect(page.get_by_text("Added category_match, and the search box")).to_be_visible()
    assert FieldConfig.objects.get(name="category_match").normalizer[-2:] == [
        "trim",
        "collapse_spaces",
    ]
    assert (
        SearchProfile.objects.get(key="main")
        .fields.filter(field="category_match", match="prefix")
        .exists()
    )


def test_a_keyword_field_added_to_the_weights_offers_its_own_matching(
    page: Page, site: str
) -> None:
    from django_sift import configuration
    from django_sift.configuration import changes

    changes.add_variant(ArticleIndex, "category", "whole")
    configuration.loader.invalidate()
    User.objects.create_superuser("admin", "admin@example.com", "secret")
    relevance = "/admin/django_sift/searchindex/testapp.article/relevance/"
    page.goto(f"{site}/admin/login/?next={relevance}")
    page.fill("[name=username]", "admin")
    page.fill("[name=password]", "secret")
    page.press("[name=password]", "Enter")
    page.get_by_role("button", name="Add a field").click()
    row = page.locator("[data-sift-entries] tr").last
    match = row.get_by_label("How it matches")
    expect(match).to_be_hidden()
    row.get_by_label("Field", exact=True).select_option("category_match")
    expect(match).to_be_visible()
    expect(match.locator("option")).to_have_text(["Exact value", "Start of the value"])
    row.get_by_label("Field", exact=True).select_option("body")
    expect(match).to_be_hidden()
    configuration.loader.invalidate()
