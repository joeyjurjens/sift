from io import StringIO

from django.core.management import CommandError, call_command

import pytest

from tests.testapp.models import Article

pytestmark = pytest.mark.django_db


def sift(*args: str) -> str:
    out = StringIO()
    call_command("sift", *args, stdout=out)
    return out.getvalue()


@pytest.fixture
def articles(settings) -> None:
    settings.SEARCH_INDEXING = {"mode": "off"}
    Article.objects.create(title="Alpha", category="dev")
    Article.objects.create(title="Beta", category="dev")
    Article.objects.create(title="Draft", category="dev", published=False)


@pytest.mark.usefixtures("articles")
def test_rebuild_fills_the_index_and_status_counts_it() -> None:
    output = sift("rebuild")
    assert (
        "Rebuilt testapp.article on default with 2 documents (swapped in at once)."
        in output
    )
    assert "default: 2 documents" in sift("status")


@pytest.mark.usefixtures("articles")
def test_clear_removes_every_document() -> None:
    sift("update")
    assert "Removed 2 testapp.article documents from default." in sift("clear")
    assert "default: 0 documents" in sift("status")


@pytest.mark.usefixtures("articles")
def test_backend_and_index_selection() -> None:
    output = sift("update", "--index", "testapp.article", "--backend", "secondary")
    assert "on secondary" in output
    assert "default:" not in sift("status", "--backend", "secondary")


def test_an_unknown_index_lists_the_registered_ones() -> None:
    with pytest.raises(CommandError, match="Registered: testapp.article"):
        sift("status", "--index", "nope")


def test_status_reports_backend_errors(settings) -> None:
    settings.SEARCH_BACKENDS = {"default": {"BACKEND": "nowhere.Backend"}}
    assert "InvalidBackend" in sift("status")


@pytest.mark.usefixtures("articles")
def test_rebuild_replaces_stale_documents() -> None:
    sift("update")
    Article.objects.filter(title="Beta").delete()
    sift("rebuild")
    assert "default: 1 documents" in sift("status")
