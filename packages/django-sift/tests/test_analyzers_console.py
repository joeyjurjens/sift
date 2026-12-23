"""The console's Analyzers: offered only where an engine applies them; the
built-in and the project's own with the fields using each, try-outs side
by side, and an editor that tries unsaved steps."""

from django.contrib.auth.models import Permission, User
from django.test import Client

import pytest

from django_sift import configuration
from django_sift.models import Analyzer, AnalyzerStep, FieldConfig
from python_sift.backends.base.handler import backends
from tests.test_analyzers import prefixes

pytestmark = pytest.mark.django_db

BASE = "/admin/django_sift/searchindex/analyzers/"


@pytest.fixture
def explaining(settings):
    settings.SEARCH_BACKENDS = {
        **settings.SEARCH_BACKENDS,
        "explaining": {"BACKEND": "tests.test_analyzers.ExplainingBackend"},
    }
    backends.close_all()
    yield
    backends.close_all()
    configuration.loader.invalidate()


def test_the_page_lists_analyzers_and_names_engines_that_ignore_them(
    explaining, without_analyzers, admin_client: Client
):
    prefixes()
    FieldConfig.objects.create(
        index_name="testapp.article", name="title", analyzer=Analyzer.objects.get()
    )
    configuration.loader.invalidate()
    page = admin_client.get(BASE).content.decode()
    assert "The memory backend can't apply these" in page
    assert "Typing" in page and "Articles › Title" in page
    assert "Cut into words" in page and "Stemming (English)" in page, (
        "the steps, in words"
    )
    assert f"{BASE}new/?preset=names" in page, "built-ins are copied to edit"
    assert (
        f'href="{BASE}"'
        in admin_client.get("/admin/django_sift/searchindex/").content.decode()
    )


def test_try_outs_compare_analyzers_side_by_side(explaining, admin_client: Client):
    prefixes()
    page = admin_client.get(
        BASE, {"text": "Desk Lamp", "q": "DESK", "analyzer": ["standard", "typing"]}
    ).content.decode()
    assert page.count('class="sift-trial"') == 2
    assert '<code class="sift-token sift-token-met">desk' in page
    assert "The search finds the text" in page
    fragment = admin_client.post(
        BASE + "try/",
        {"text": "Desk", "analyzer": ["standard", "names", "typing", "x"]},
    ).content.decode()
    assert fragment.count('class="sift-trial"') == 3, "three at most"


def test_the_try_out_compares_two_built_in_analyzers_until_others_are_picked(
    explaining, admin_client: Client
):
    page = admin_client.get(BASE, {"text": "Running lamps"}).content.decode()
    assert page.count('class="sift-trial"') == 2


def test_without_an_analyzing_engine_analyzers_arent_offered(
    without_analyzers, admin_client: Client
):
    home = admin_client.get("/admin/django_sift/searchindex/").content.decode()
    assert f'href="{BASE}"' not in home, "no Analyzers in the sidebar"
    for page in (BASE, BASE + "new/"):
        answer = admin_client.get(page, follow=True)
        assert answer.redirect_chain[0] == ("/admin/django_sift/searchindex/", 302)
        assert (
            "available: the memory backend doesn&#x27;t support it"
            in answer.content.decode()
        )
    assert admin_client.post(BASE + "try/", {"text": "Desk"}).status_code == 302
    admin = admin_client.get("/admin/").content.decode()
    assert "/admin/django_sift/analyzer/" not in admin, "nor in the admin's index"


def test_the_editor_saves_steps_in_order_and_tries_them_unsaved(
    explaining, admin_client: Client
):
    preset = admin_client.get(BASE + "new/", {"preset": "names"}).content.decode()
    assert 'value="my_names"' in preset
    data = {
        "name": "codes",
        "label": "Codes",
        "description": "",
        "tokenizer": "whitespace",
        "steps-count": "3",
        "step-0-kind": "lowercase",
        "step-1-kind": "prefixes",
        "step-1-minimum": "2",
        "step-1-maximum": "8",
        "step-2-kind": "",
        "action": "save",
    }
    tried = admin_client.post(
        BASE + "try/", {**data, "draft": "1", "text": "AB-12 Lamp", "q": "ab-12"}
    ).content.decode()
    assert "This analyzer" in tried or "Codes" in tried
    assert '<code class="sift-token sift-token-met">ab-12' in tried
    assert not Analyzer.objects.exists(), "trying saves nothing"
    admin_client.post(BASE + "new/", data)
    saved = Analyzer.objects.get(name="codes")
    assert saved.tokenizer == "whitespace"
    assert [(s.kind, s.minimum) for s in saved.steps.all()] == [
        ("lowercase", None),
        ("prefixes", 2),
    ]
    page = admin_client.get(BASE + "codes/").content.decode()
    assert 'name="step-1-kind"' in page and "Then, word by word" in page
    removed = {**data, "step-0-delete": "on"}
    admin_client.post(BASE + "codes/", removed)
    assert [s.kind for s in saved.steps.all()] == ["prefixes"]
    admin_client.post(BASE + "codes/", {"action": "delete"})
    assert not Analyzer.objects.exists()


def test_editing_needs_its_permissions(explaining, client: Client):
    viewer = User.objects.create_user("viewer", is_staff=True, password="x")
    viewer.user_permissions.add(
        *Permission.objects.filter(codename__in=["view_indexjob", "view_analyzer"])
    )
    client.force_login(viewer)
    AnalyzerStep.objects.create(
        analyzer=Analyzer.objects.create(name="mine"), kind="lowercase"
    )
    assert "Changing it needs permission" in client.get(BASE + "mine/").content.decode()
    assert client.post(BASE + "mine/", {"action": "delete"}).status_code == 403


def test_the_try_out_starts_from_an_example(explaining, admin_client: Client):
    page = admin_client.get(BASE).content.decode()
    assert 'value="Running shoes for the winter"' in page
    assert page.count('class="sift-trial"') == 2, "tried before anything is typed"
