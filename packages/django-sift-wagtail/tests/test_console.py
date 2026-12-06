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
