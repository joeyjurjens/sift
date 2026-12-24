import json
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


@pytest.mark.usefixtures("articles")
def test_relevance_checks_existing_data_and_compares_backends(tmp_path):
    path = tmp_path / "cases.json"
    article = Article.objects.get(title="Alpha")
    path.write_text(
        json.dumps([{"name": "title", "query": "Alpha", "expected": article.pk}])
    )
    args = (
        "relevance",
        str(path),
        "--index",
        "testapp.article",
        "--backend",
        "default",
    )
    sift("update", "--backend", "default")
    sift("setup", "--backend", "secondary")
    assert "1 of 1" in sift(*args)
    assert "BETTER title" in sift(*args, "--baseline-backend", "secondary")
    sift("update", "--backend", "secondary")
    sift("clear", "--backend", "default")
    with pytest.raises(CommandError, match="failed"):
        sift(*args)
    out = StringIO()
    with pytest.raises(CommandError, match="regressed"):
        call_command("sift", *args, "--baseline-backend", "secondary", stdout=out)
    assert "WORSE title" in out.getvalue()


@pytest.mark.usefixtures("articles")
def test_relevance_compares_a_saved_ranking_after_the_index_changes(tmp_path):
    cases = tmp_path / "cases.json"
    cases.write_text('[{"query":"Alpha","name":"title","has_results":true}]')
    args = (
        "relevance",
        str(cases),
        "--index",
        "testapp.article",
        "--backend",
        "default",
    )
    saved = str(tmp_path / "before.json")
    sift("update", "--backend", "default")
    assert "1 of 1" in sift(*args, "--save-report", saved)
    with pytest.raises(CommandError, match="baseline-file"):
        sift(*args, "--baseline-file", saved, "--baseline-profile", "other")
    sift("clear", "--backend", "default")
    after = str(tmp_path / "after.json")
    with pytest.raises(CommandError, match="regressed"):
        sift(*args, "--baseline-file", saved, "--save-report", after)
    assert "No case changed" in sift(*args, "--baseline-file", after)
    out = StringIO()
    with pytest.raises(CommandError, match="exists"):
        call_command(
            "sift", *args, "--baseline-file", saved, "--save-report", saved, stdout=out
        )
    assert "WORSE title" in out.getvalue()
    with pytest.raises(CommandError, match="regressed"):
        sift(*args, "--baseline-file", saved)


def test_relevance_rejects_bad_cases(tmp_path):
    path = tmp_path / "cases.json"
    path.write_text('[{"query":"missing name"}]')
    with pytest.raises(CommandError, match="Case 1"):
        sift(
            "relevance", str(path), "--index", "testapp.article", "--backend", "default"
        )


def test_status_reports_backend_errors(settings) -> None:
    settings.SEARCH_BACKENDS = {"default": {"BACKEND": "nowhere.Backend"}}
    assert "InvalidBackend" in sift("status")


@pytest.mark.usefixtures("articles")
def test_rebuild_replaces_stale_documents() -> None:
    sift("update")
    Article.objects.filter(title="Beta").delete()
    sift("rebuild")
    assert "default: 1 documents" in sift("status")
