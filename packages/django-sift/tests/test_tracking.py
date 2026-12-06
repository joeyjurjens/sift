import logging

from django.core.exceptions import ImproperlyConfigured
from django.db import transaction

import pytest

from tests.testapp.models import Article, Author, Topic
from tests.testapp.sift import ArticleIndex

pytestmark = pytest.mark.django_db


def indexed_titles() -> list[str]:
    return sorted(hit.doc.title for hit in ArticleIndex.search().execute())


def test_changes_index_after_commit_in_one_batch(django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        Article.objects.create(title="Alpha", category="dev")
        Article.objects.create(title="Beta", category="dev")
        assert indexed_titles() == []
    assert indexed_titles() == ["Alpha", "Beta"]
    assert len(callbacks) == 2  # the first flushes both, the second finds nothing


def test_leaving_the_queryset_removes_the_document(django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        article = Article.objects.create(title="Alpha", category="dev")
    with django_capture_on_commit_callbacks(execute=True):
        article.published = False
        article.save()
    assert indexed_titles() == []


def test_delete_removes_the_document(django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        article = Article.objects.create(title="Alpha", category="dev")
    with django_capture_on_commit_callbacks(execute=True):
        article.delete()
    assert indexed_titles() == []


def test_rolled_back_delete_keeps_the_document(django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        article = Article.objects.create(title="Alpha", category="dev")
    with pytest.raises(RuntimeError), transaction.atomic():
        Article.objects.get(pk=article.pk).delete()
        raise RuntimeError("roll back")
    with django_capture_on_commit_callbacks(execute=True):
        Article.objects.create(title="Beta", category="dev")
    assert indexed_titles() == ["Alpha", "Beta"]


def test_inline_mode_indexes_immediately(settings):
    settings.SEARCH_INDEXING = {"mode": "inline"}
    Article.objects.create(title="Alpha", category="dev")
    assert indexed_titles() == ["Alpha"]


def test_off_mode_does_nothing(settings, django_capture_on_commit_callbacks):
    settings.SEARCH_INDEXING = {"mode": "off"}
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        Article.objects.create(title="Alpha", category="dev")
    assert callbacks == []
    assert indexed_titles() == []


def test_search_failures_are_logged_not_raised(settings, caplog):
    settings.SEARCH_INDEXING = {"mode": "inline"}
    settings.SEARCH_BACKENDS = {"default": {"BACKEND": "nowhere.Backend"}}
    with caplog.at_level(logging.ERROR, logger="django_sift.indexing.tracking"):
        Article.objects.create(title="Alpha", category="dev")
    assert "Couldn't update search index testapp.article" in caplog.text


def test_unknown_mode_is_a_configuration_error(settings):
    settings.SEARCH_INDEXING = {"mode": "sometimes"}
    with pytest.raises(ImproperlyConfigured, match="choose one of on_commit"):
        Article.objects.create(title="Alpha", category="dev")


def indexed(**lookups) -> list[str]:
    return sorted(
        hit.doc.title for hit in ArticleIndex.search().filter(**lookups).execute()
    )


def test_related_save_reindexes_dependents(django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        author = Author.objects.create(name="Ada")
        Article.objects.create(title="Alpha", category="dev", author=author)
    with django_capture_on_commit_callbacks(execute=True):
        author.name = "Ada Lovelace"
        author.save()
    assert indexed(author_name="Ada Lovelace") == ["Alpha"]


def test_related_delete_reindexes_set_null_dependents(
    django_capture_on_commit_callbacks,
):
    with django_capture_on_commit_callbacks(execute=True):
        author = Author.objects.create(name="Ada")
        Article.objects.create(title="Alpha", category="dev", author=author)
    with django_capture_on_commit_callbacks(execute=True):
        author.delete()
    assert indexed(author_name__isnull=True) == ["Alpha"]


def test_many_to_many_changes_reindex_both_sides(django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        article = Article.objects.create(title="Alpha", category="dev")
        topic = Topic.objects.create(name="search")
    with django_capture_on_commit_callbacks(execute=True):
        article.topics.add(topic)
    assert indexed(topics="search") == ["Alpha"]
    with django_capture_on_commit_callbacks(execute=True):
        topic.name = "retrieval"
        topic.save()
    assert indexed(topics="retrieval") == ["Alpha"]
    with django_capture_on_commit_callbacks(execute=True):
        article.topics.remove(topic)
    assert indexed(topics="retrieval") == []


def test_task_mode_enqueues_a_task(settings, django_capture_on_commit_callbacks):
    pytest.importorskip("django.tasks")
    settings.SEARCH_INDEXING = {"mode": "task"}
    settings.TASKS = {
        "default": {"BACKEND": "django.tasks.backends.immediate.ImmediateBackend"}
    }
    with django_capture_on_commit_callbacks(execute=True):
        Article.objects.create(title="Alpha", category="dev")
    assert indexed_titles() == ["Alpha"]


def test_task_mode_respects_queue_settings(
    settings, django_capture_on_commit_callbacks
):
    pytest.importorskip("django.tasks")
    from django.tasks import task_backends
    from django.tasks.backends.dummy import DummyBackend

    settings.SEARCH_INDEXING = {"mode": "task", "task_backend": "deferred"}
    settings.TASKS = {
        "default": {"BACKEND": "django.tasks.backends.immediate.ImmediateBackend"},
        "deferred": {"BACKEND": "django.tasks.backends.dummy.DummyBackend"},
    }
    with django_capture_on_commit_callbacks(execute=True):
        Article.objects.create(title="Alpha", category="dev")
    assert indexed_titles() == []
    deferred = task_backends["deferred"]
    assert isinstance(deferred, DummyBackend)
    assert len(deferred.results) == 1
