"""sift's console inside Wagtail's admin: its pages in Wagtail's frame, in
the menu for those who may see it, behind Wagtail's login."""

from django.contrib.auth.models import Permission, User
from django.test import Client

import pytest
from wagtail.models import Page

pytestmark = pytest.mark.django_db


@pytest.fixture
def admin_client() -> Client:
    client = Client()
    client.force_login(User.objects.create_superuser("admin", "a@example.com", "x"))
    return client


def test_the_console_is_in_wagtails_admin(admin_client):
    home = admin_client.get("/admin/").content.decode()
    assert '"url": "/admin/sift/"' in home, "in the menu (Wagtail's sidebar data)"
    page = admin_client.get("/admin/sift/").content.decode()
    assert "Search indexes" in page and "wagtailcore.page" in page
    assert "django_sift/console/console.css" in page, "the console's look"
    assert "django_sift/console/variants.js" in page, "the same scripts as the admin"
    fields = admin_client.get("/admin/sift/wagtailcore.page/fields/").content.decode()
    assert "title_filter" in fields and "featured" in fields


def test_the_console_needs_wagtail_and_sift_permissions(client: Client):
    assert client.get("/admin/sift/").status_code == 302, "Wagtail's login"
    editor = User.objects.create_user("editor", password="x")
    editor.user_permissions.add(Permission.objects.get(codename="access_admin"))
    client.force_login(editor)
    refused = client.get("/admin/sift/")
    # Wagtail answers a refused permission by going back to its dashboard.
    assert (refused.status_code, refused["Location"]) == (302, "/admin/")
    assert '"url": "/admin/sift/"' not in client.get("/admin/").content.decode()


def test_a_rebuild_from_wagtails_console_comes_back_to_it(admin_client):
    Page.objects.get(depth=2).add_child(instance=Page(title="Kettle"))
    answer = admin_client.post(
        "/admin/sift/wagtailcore.page/run/",
        {"backend": "default", "action": "rebuild"},
    )
    assert answer.status_code == 302
    assert answer["Location"] == "/admin/sift/wagtailcore.page/"


def test_console_pages_have_wagtails_header_and_breadcrumbs(admin_client):
    page = admin_client.get("/admin/sift/wagtailcore.page/fields/").content.decode()
    assert "w-slim-header" in page, "Wagtail's header, as its own screens have"
    assert 'href="/admin/"' in page and 'href="/admin/sift/"' in page
    assert "data-sift-crumbs" in page, "in-place navigation keeps them current"


def test_the_console_in_wagtail_doesnt_send_editors_to_djangos_admin(admin_client):
    home = admin_client.get("/admin/sift/").content.decode()
    assert "/django-admin/" not in home


def test_previews_and_default_forms_leave_wagtails_bookkeeping_out(admin_client):
    Page.objects.get(depth=2).add_child(instance=Page(title="Kettle"))
    preview = admin_client.get("/admin/sift/wagtailcore.page/search/?q=kettle")
    shown = preview.content.decode()
    assert "Kettle" in shown
    facts = [label for card in preview.context["cards"] for label, _ in card.facts]
    for bookkeeping in ("Path", "Depth", "Locked", "Content type", "Title filter"):
        assert bookkeeping not in facts
    assert "show_in_menus" not in preview.context["form"].fields


def test_wagtails_console_offers_only_what_the_engine_can_do(admin_client):
    home = admin_client.get("/admin/sift/").content.decode()
    assert 'href="/admin/sift/analyzers/"' not in home, "memory applies no analyzers"
    answer = admin_client.get("/admin/sift/analyzers/")
    assert (answer.status_code, answer["Location"]) == (302, "/admin/sift/")
    page = admin_client.get("/admin/sift/wagtailcore.page/fields/title/")
    shown = page.content.decode()
    assert 'name="language"' not in shown and 'name="analyzer"' not in shown
    assert 'name="recipe" value="exact"' in shown
    assert 'name="recipe" value="typing"' not in shown, "needs analyzers"
