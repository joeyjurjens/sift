"""The dropdown under a search box: what a search page's code says it
suggests, what the admin changes in the console, and how it's served (HTML,
JSON) with values shown as people read them (labels, prices, pictures)."""

import json
from html.parser import HTMLParser
from typing import Any

from django.contrib.auth.models import Permission, User
from django.db import models
from django.test import Client, RequestFactory

import pytest

from django_sift import configuration, thumbnails
from django_sift.configuration import changes
from django_sift.forms import managed
from django_sift.models import SearchSuggestions, ValueLook
from django_sift.suggestions import Line, Show, Suggestions
from django_sift.suggestions.definition import SuggestionsEntry, suggestions_for
from django_sift.thumbnails import Size
from django_sift.views import AutocompleteView
from python_sift import indexing
from tests.testapp.forms import ManagedArticleForm
from tests.testapp.models import Article
from tests.testapp.sift import ArticleIndex

pytestmark = pytest.mark.django_db

PAGE = "/admin/django_sift/searchindex/testapp.article/forms/testapp.articles/"
SUGGESTIONS = PAGE + "suggestions/"


@pytest.fixture(autouse=True)
def articles(settings):
    settings.SEARCH_INDEXING = {"mode": "off"}
    Article.objects.create(title="Search engines", category="dev", views=50)
    Article.objects.create(title="Search for food", category="food", views=1500)
    Article.objects.create(title="Gardening", category="home", views=10)
    indexing.update(ArticleIndex)
    yield
    configuration.loader.invalidate()


class ManagedSuggestions(AutocompleteView):
    form_class = ManagedArticleForm


def get(view: type[AutocompleteView], text: str, **headers: str) -> Any:
    request = RequestFactory().get("/", {"q": text}, headers=headers)
    response: Any = view.as_view()(request)
    if hasattr(response, "render"):
        response.render()
    return response


def answer(view: type[AutocompleteView], text: str) -> Any:
    return json.loads(get(view, text).content)


def articles_page() -> managed.ManagedForm:
    found = managed.managed_form(ArticleIndex, "testapp.articles")
    assert found is not None
    return found


def save(**values: Any) -> None:
    changes.save_suggestions(articles_page(), SuggestionsEntry(**values))
    configuration.loader.invalidate()


class TestWhatIsSuggested:
    def test_without_code_or_admin_the_dropdown_shows_five_of_each_by_their_title(
        self,
    ):
        default = suggestions_for(managed.default_form(ArticleIndex))
        assert (default.searches, default.items) == (5, 5)
        assert default.lines_for(ArticleIndex) == (Line("title", Show.TITLE),)

    def test_the_admin_changes_only_what_they_set(self):
        code = Suggestions(searches=3, items=4, lines=(Line("title", Show.TITLE),))
        assert SuggestionsEntry(items=8).applied_to(code) == Suggestions(
            searches=3, items=8, lines=code.lines
        )
        assert SuggestionsEntry(searches_shown=False).applied_to(code).searches == 0
        # Turned on where the code had none: the usual number.
        assert (
            SuggestionsEntry(items_shown=True).applied_to(Suggestions(items=0)).items
            == 5
        )
        # A number without turning it on keeps it off.
        assert SuggestionsEntry(items=8).applied_to(Suggestions(items=0)).items == 0

    def test_lines_from_code_and_the_admin_compare_by_field_name(self):
        assert Line(ArticleIndex.title, Show.TITLE) == Line("title", Show("title"))

    def test_saved_changes_reach_the_pages_suggestions(self):
        save(items=2, lines=(Line("title", Show.TITLE), Line("views", Show.PRICE)))
        found = suggestions_for(ManagedArticleForm)
        assert found.items == 2 and found.searches == 5
        assert [line.name for line in found.lines] == ["title", "views"]

    @pytest.mark.parametrize(
        ("entry", "message"),
        [
            (SuggestionsEntry(lines=(Line("nope"),)), "no field 'nope'"),
            (
                SuggestionsEntry(lines=(Line("category", Show.PRICE),)),
                "isn't a number",
            ),
            (SuggestionsEntry(items=50), "between 1 and 20"),
            (SuggestionsEntry(lines=(Line("title", Show.IMAGE, size=500),)), "pixels"),
        ],
    )
    def test_changes_that_cant_show_are_refused(self, entry, message):
        with pytest.raises(changes.ChangeError, match=message):
            changes.save_suggestions(articles_page(), entry)


class TestTheDropdown:
    def test_json_has_each_items_lines_and_its_values(self):
        data = answer(ManagedSuggestions, "search fo")
        assert [item["label"] for item in data["items"]] == ["Search for food"]
        lines = data["items"][0]["lines"]
        assert [(line["field"], line["show"]) for line in lines] == [
            ("title", "title"),
            ("category", "text"),
        ]
        assert data["items"][0]["document"] == {
            "title": "Search for food",
            "category": "food",
        }

    def test_html_is_a_listbox_of_options_in_the_template(self):
        response = get(ManagedSuggestions, "search", Accept="text/html")
        page = response.content.decode()
        assert response["Content-Type"].startswith("text/html")
        assert "Accept" in response["Vary"]
        assert 'class="sift-suggestions" role="listbox"' in page
        assert page.count('role="option"') == 2
        assert 'data-sift-value="Search engines"' in page
        assert "<mark>Search</mark>" in page

    def test_nothing_to_suggest_is_empty_html(self):
        page = get(ManagedSuggestions, "zzz", Accept="text/html").content.decode()
        assert page.strip() == ""

    def test_the_admins_settings_change_the_dropdown_at_once(self):
        save(items=1, lines=(Line("title", Show.TITLE, labelled=True),))
        data = answer(ManagedSuggestions, "search")
        assert len(data["items"]) == 1
        assert data["items"][0]["lines"][0]["name"] == "Title"

    def test_turning_items_off_doesnt_search(self):
        class Unsearched(ManagedSuggestions):
            def get_search(self, text, suggestions):
                raise AssertionError("searched")

        save(items_shown=False)
        assert answer(Unsearched, "search")["items"] == []

    def test_prices_show_as_money(self):
        save(lines=(Line("title", Show.TITLE), Line("views", Show.PRICE, currency="€")))
        page = get(ManagedSuggestions, "search fo", Accept="text/html").content.decode()
        assert (
            '<data class="sift-suggestion__price" value="1500" data-sift-field="views">'
            "€\N{NO-BREAK SPACE}1500.00</data>"
        ) in page

    def test_values_show_with_the_labels_set_in_the_console(self):
        ValueLook.objects.create(
            index_name="testapp.article",
            field="category",
            kind="label",
            value="food",
            data="Food & drink",
        )
        configuration.loader.invalidate()
        lines = answer(ManagedSuggestions, "search fo")["items"][0]["lines"]
        assert lines[1]["text"] == "Food & drink"
        assert lines[1]["html"] == "Food &amp; drink"

    def test_items_go_where_the_view_says(self):
        class Linked(ManagedSuggestions):
            def get_item_url(self, hit):
                return f"/articles/{hit.id}/"

        page = get(Linked, "garden", Accept="text/html").content.decode()
        gardening = Article.objects.get(title="Gardening").pk
        assert f'data-sift-url="/articles/{gardening}/"' in page

    def test_a_view_can_change_what_is_suggested(self):
        import dataclasses

        class Fewer(ManagedSuggestions):
            def get_dropdown(self, text, suggestions, searches, results):
                found = super().get_dropdown(text, suggestions, searches, results)
                return dataclasses.replace(found, items=found.items[:1])

        assert len(answer(Fewer, "search")["items"]) == 1


class CategoryPictures:
    """Pictures for the articles' categories, as a project's adapter would
    give them, counting how often it's asked."""

    def __init__(self) -> None:
        self.calls: list[tuple[list[Any], Size]] = []

    def handles(self, index, field):
        return field.name == "category"

    def urls(self, values, size):
        self.calls.append((list(values), size))
        return {value: f"/pictures/{value}-{size.width}.png" for value in values}


class TestPictures:
    @pytest.fixture
    def adapter(self, monkeypatch):
        adapter = CategoryPictures()
        monkeypatch.setattr(thumbnails, "_adapters", [adapter])
        return adapter

    def test_pictures_come_from_the_fields_adapter_in_one_call(self, adapter):
        save(lines=(Line("category", Show.IMAGE, size=32), Line("title", Show.TITLE)))
        page = get(ManagedSuggestions, "search", Accept="text/html").content.decode()
        assert (
            '<img class="sift-suggestion__picture" src="/pictures/dev-32.png" '
            'width="32" height="32" alt="" loading="lazy" decoding="async">'
        ) in page
        assert len(adapter.calls) == 1
        assert sorted(adapter.calls[0][0]) == ["dev", "food"]
        assert adapter.calls[0][1] == Size(32, 32)

    def test_values_that_arent_addresses_show_no_picture_by_default(self):
        save(lines=(Line("category", Show.IMAGE), Line("title", Show.TITLE)))
        page = get(ManagedSuggestions, "search", Accept="text/html").content.decode()
        assert "<img" not in page
        assert "sift-suggestion__picture--none" in page

    def test_addresses_are_used_as_they_are(self):
        found = thumbnails.Addresses().urls(
            ["https://example.com/a.png", "/media/b.png", "c.png", 3], Size(48, 48)
        )
        assert found == {
            "https://example.com/a.png": "https://example.com/a.png",
            "/media/b.png": "/media/b.png",
        }

    def test_stored_files_are_their_storages_address(self, settings):
        settings.MEDIA_URL = "/media/"

        class Meta:
            @staticmethod
            def get_field(name):
                return models.ImageField(name=name)

        class Model:
            _meta = Meta

        class Index:
            @staticmethod
            def get_model():
                return Model

        field = ArticleIndex.get_field("category")
        stored = thumbnails.StoredFiles()
        assert stored.handles(Index, field)  # ty: ignore[invalid-argument-type]
        assert not stored.handles(ArticleIndex, field)
        assert stored.urls(["products/kettle.png"], Size(48, 48)) == {
            "products/kettle.png": "/media/products/kettle.png"
        }


def admin_client() -> Client:
    client = Client()
    client.force_login(User.objects.create_superuser("admin", "admin@example.com", "x"))
    return client


class FormFields(HTMLParser):
    """A page's form fields as a browser posts them, without the template's
    (``__prefix__``) rows."""

    def __init__(self) -> None:
        super().__init__()
        self.data: dict[str, str] = {}
        self.select: str | None = None
        self.template = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        found = {key: value or "" for key, value in attrs}
        name = found.get("name", "")
        if tag == "template":
            self.template += 1
        if self.template or not name.startswith(("counts-", "lines-")):
            if tag == "option" and self.select and self.select not in self.data:
                if "selected" in found:
                    self.data[self.select] = found.get("value", "")
            return
        if tag == "select":
            self.select = name
        elif tag == "input" and found.get("type") in ("radio", "checkbox"):
            if "checked" in found:
                self.data[name] = found.get("value") or "on"
        elif tag == "input":
            self.data[name] = found.get("value", "")

    def handle_endtag(self, tag: str) -> None:
        if tag == "template":
            self.template -= 1
        if tag == "select":
            self.select = None


def page_data(client: Client, **changed: Any) -> dict[str, Any]:
    """The suggestions page's form as it posts it, with ``changed`` applied."""
    fields = FormFields()
    fields.feed(client.get(SUGGESTIONS).content.decode())
    return {**fields.data, **changed}


class TestTheConsole:
    def test_the_page_shows_the_codes_settings_and_a_preview(self):
        page = admin_client().get(SUGGESTIONS).content.decode()
        assert "Suggest searches" in page and "Suggest items" in page
        assert "How each item looks" in page
        assert 'aria-current="page">Search suggestions' in page
        # The preview types the start of a title, as a visitor would.
        assert 'role="listbox"' in page

    def test_saving_keeps_only_what_differs_from_the_code(self):
        client = admin_client()
        data = page_data(client, **{"counts-items": "3"})
        response = client.post(SUGGESTIONS, data)
        assert response.status_code == 302
        saved = SearchSuggestions.objects.get(form="testapp.articles")
        assert (saved.items, saved.searches, saved.items_shown) == (3, None, None)
        assert not saved.lines.exists(), "the lines are the code's"

    def test_lines_are_saved_in_the_order_given(self):
        client = admin_client()
        data = page_data(
            client,
            **{
                "lines-0-position": "2",
                "lines-1-position": "1",
                "lines-1-labelled": "on",
            },
        )
        client.post(SUGGESTIONS, data)
        found = suggestions_for(ManagedArticleForm)
        assert found.lines == (
            Line("category", Show.TEXT, labelled=True),
            Line("title", Show.TITLE),
        )

    def test_a_removed_line_and_an_added_one(self):
        client = admin_client()
        data = page_data(
            client,
            **{
                "lines-1-delete": "on",
                "lines-TOTAL_FORMS": "3",
                "lines-2-field": "views",
                "lines-2-show": "price",
                "lines-2-size": "48",
                "lines-2-currency": "$",
                "lines-2-position": "3",
            },
        )
        client.post(SUGGESTIONS, data)
        assert suggestions_for(ManagedArticleForm).lines == (
            Line("title", Show.TITLE),
            Line("views", Show.PRICE, currency="$"),
        )

    def test_a_price_on_text_is_explained_and_nothing_saved(self):
        client = admin_client()
        data = page_data(client, **{"lines-1-show": "price"})
        page = client.post(SUGGESTIONS, data).content.decode()
        assert "isn&#x27;t a number" in page
        assert not SearchSuggestions.objects.exists()

    def test_going_back_to_the_code(self):
        save(items=2)
        client = admin_client()
        assert "Back to the default" in client.get(SUGGESTIONS).content.decode()
        client.post(SUGGESTIONS, {"reset": "1"})
        assert not SearchSuggestions.objects.exists()

    def test_the_preview_shows_changes_before_saving(self):
        client = admin_client()
        data = page_data(client, **{"counts-items": "1", "sift_typed": "search"})
        page = client.post(SUGGESTIONS + "preview/", data).content.decode()
        assert page.count('role="option"') == 1
        assert not SearchSuggestions.objects.exists()

    def test_the_search_preview_asks_for_the_saved_dropdown(self):
        client = admin_client()
        page = client.get(SUGGESTIONS + "preview/", {"q": "garden"}).content.decode()
        assert 'data-sift-value="Gardening"' in page
        preview = client.get(
            "/admin/django_sift/searchindex/testapp.article/search/"
        ).content.decode()
        assert 'data-sift-suggestions-url="' + SUGGESTIONS + 'preview/"' in preview

    def test_changing_needs_the_permissions(self):
        user = User.objects.create_user("viewer", is_staff=True)
        user.user_permissions.add(Permission.objects.get(codename="view_indexjob"))
        client = Client()
        client.force_login(user)
        page = client.get(SUGGESTIONS).content.decode()
        assert "changing it needs permission" in page
        assert client.post(SUGGESTIONS, {"counts-items": "2"}).status_code == 403
