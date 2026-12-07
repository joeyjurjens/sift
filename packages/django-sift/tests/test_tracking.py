import logging

from django.core.exceptions import ImproperlyConfigured
from django.db import transaction

import pytest

import django_sift as sift
from tests.testapp.models import (
    Amenity,
    Article,
    Author,
    Listing,
    ListingAmenity,
    Topic,
)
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


def test_clearing_the_reverse_side_reindexes_the_cleared_objects(
    django_capture_on_commit_callbacks,
):
    with django_capture_on_commit_callbacks(execute=True):
        article = Article.objects.create(title="Alpha", category="dev")
        topic = Topic.objects.create(name="search")
        article.topics.add(topic)
    assert indexed(topics="search") == ["Alpha"]
    with django_capture_on_commit_callbacks(execute=True):
        topic.article_set.clear()  # ty: ignore[missing-attribute] - Django's reverse accessor
    assert indexed(topics="search") == []


def test_clearing_reindexes_after_the_clear_in_inline_mode(settings):
    settings.SEARCH_INDEXING = {"mode": "inline", "batch_window": 0}
    article = Article.objects.create(title="Alpha", category="dev")
    topic = Topic.objects.create(name="search")
    article.topics.add(topic)
    assert indexed(topics="search") == ["Alpha"]
    topic.article_set.clear()  # ty: ignore[missing-attribute] - Django's reverse accessor
    assert indexed(topics="search") == []


@pytest.mark.django_db(databases=["default", "other"])
def test_changes_are_read_back_from_the_database_they_were_written_to(
    django_capture_on_commit_callbacks,
):
    with django_capture_on_commit_callbacks(execute=True, using="other"):
        Article.objects.using("other").create(title="Alpha", category="dev")
    assert indexed_titles() == ["Alpha"]


@pytest.mark.django_db(databases=["default", "other"])
def test_related_changes_are_found_in_the_database_they_were_written_to(
    django_capture_on_commit_callbacks,
):
    with django_capture_on_commit_callbacks(execute=True, using="other"):
        author = Author.objects.using("other").create(name="Ada")
        Article.objects.using("other").create(
            title="Alpha", category="dev", author=author
        )
    with django_capture_on_commit_callbacks(execute=True, using="other"):
        author.name = "Ada Lovelace"
        author.save(using="other")
    assert indexed(author_name="Ada Lovelace") == ["Alpha"]


def test_unrelated_models_keep_fast_deletes():
    from django.contrib.sessions.models import Session
    from django.db.models.deletion import Collector

    assert Collector(using="default").can_fast_delete(Session.objects.all())


def test_indexed_and_related_models_send_delete_signals():
    from django.db.models.deletion import Collector

    collector = Collector(using="default")
    assert not collector.can_fast_delete(Article.objects.all())
    assert not collector.can_fast_delete(Author.objects.all())


class ListingIndex(sift.ModelIndex):
    title = sift.TextField()
    amenities = sift.ListField(sift.KeywordField(), filterable=True)

    class Meta:
        model = Listing
        name = "tracking_listings"

    def prepare_amenities(self, obj: Listing) -> list[str]:
        return [amenity.name for amenity in obj.amenities.all()]


@pytest.fixture
def listings():
    from python_sift.registry import registry

    # Registered after startup: tracking follows it without connecting again.
    registry.register(ListingIndex)
    yield
    registry.unregister(ListingIndex)


def test_deleting_a_through_row_reindexes_its_ends(
    listings, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        listing = Listing.objects.create(title="Cabin")
        sauna = Amenity.objects.create(name="sauna")
        ListingAmenity.objects.create(listing=listing, amenity=sauna)
        listing.save()
    found = ListingIndex.search().filter(amenities="sauna")
    assert [hit.doc.title for hit in found.execute()] == ["Cabin"]
    with django_capture_on_commit_callbacks(execute=True):
        ListingAmenity.objects.filter(listing=listing).delete()
    assert not list(found.execute())


class TopicIndex(sift.ModelIndex):
    """Topics with the titles of their articles: reads the relation from
    the other side than ArticleIndex does."""

    name = sift.TextField()
    articles = sift.ListField(sift.KeywordField(), filterable=True)

    class Meta:
        model = Topic
        name = "tracking_topics"
        related = {Article: "article"}

    def prepare_articles(self, obj: Topic) -> list[str]:
        return [article.title for article in obj.article_set.all()]  # ty: ignore[missing-attribute] - Django's reverse accessor


class AuthorIndex(sift.ModelIndex):
    """Authors with the topics they write about: the relation is a step
    further along the path."""

    name = sift.TextField()
    topics = sift.ListField(sift.KeywordField(), filterable=True)

    class Meta:
        model = Author
        name = "tracking_authors"
        related = {Article: "article", Topic: "article__topics"}

    def prepare_topics(self, obj: Author) -> list[str]:
        return sorted(
            {
                topic.name
                for article in obj.article_set.all()  # ty: ignore[missing-attribute] - Django's reverse accessor
                for topic in article.topics.all()
            }
        )


@pytest.fixture
def synced(monkeypatch) -> dict[str, set[str]]:
    """The primary keys each index re-synced, per index name."""
    from django_sift.indexing import tracking

    seen: dict[str, set[str]] = {}
    original = tracking.sync

    def sync(name, changes, *, using):
        seen.setdefault(name, set()).update(changes)
        original(name, changes, using=using)

    monkeypatch.setattr(tracking, "sync", sync)
    return seen


@pytest.fixture
def topics_and_authors():
    from python_sift.registry import registry

    registry.register(TopicIndex)
    registry.register(AuthorIndex)
    yield
    registry.unregister(TopicIndex)
    registry.unregister(AuthorIndex)


def topic_with_articles(count: int) -> Topic:
    topic = Topic.objects.create(name="search")
    for number in range(count):
        Article.objects.create(title=f"Old {number}", category="dev").topics.add(topic)
    return topic


def test_adding_a_link_reindexes_only_the_linked_article(
    synced, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        topic = topic_with_articles(3)
        article = Article.objects.create(title="New", category="dev")
    synced.clear()
    with django_capture_on_commit_callbacks(execute=True):
        article.topics.add(topic)
    assert synced == {"testapp.article": {str(article.pk)}}
    assert indexed(topics="search") == ["New", "Old 0", "Old 1", "Old 2"]


def test_adding_from_the_reverse_side_reindexes_only_the_linked_article(
    synced, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        topic = topic_with_articles(3)
        article = Article.objects.create(title="New", category="dev")
    synced.clear()
    with django_capture_on_commit_callbacks(execute=True):
        topic.article_set.add(article)  # ty: ignore[missing-attribute] - Django's reverse accessor
    assert synced == {"testapp.article": {str(article.pk)}}
    with django_capture_on_commit_callbacks(execute=True):
        topic.article_set.remove(article)  # ty: ignore[missing-attribute] - Django's reverse accessor
    assert indexed(topics="search") == ["Old 0", "Old 1", "Old 2"]


def test_an_index_reading_the_relation_from_the_other_side_follows_both_directions(
    topics_and_authors, synced, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        other = Topic.objects.create(name="other")
        article = Article.objects.create(title="New", category="dev")
        article.topics.add(other)
        topic = Topic.objects.create(name="search")
    synced.clear()
    with django_capture_on_commit_callbacks(execute=True):
        article.topics.add(topic)
    assert synced["tracking_topics"] == {str(topic.pk)}
    found = TopicIndex.search().filter(articles="New").execute()
    assert sorted(hit.doc.name for hit in found) == ["other", "search"]
    with django_capture_on_commit_callbacks(execute=True):
        topic.article_set.remove(article)  # ty: ignore[missing-attribute] - Django's reverse accessor
    found = TopicIndex.search().filter(articles="New").execute()
    assert [hit.doc.name for hit in found] == ["other"]


def test_a_link_further_along_a_related_path_reindexes_who_reaches_it(
    topics_and_authors, synced, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        topic = topic_with_articles(0)
        bystander = Author.objects.create(name="Bea")
        theirs = Article.objects.create(title="Hers", category="dev", author=bystander)
        theirs.topics.add(topic)
        ada = Author.objects.create(name="Ada")
        article = Article.objects.create(title="New", category="dev", author=ada)
    synced.clear()
    with django_capture_on_commit_callbacks(execute=True):
        topic.article_set.add(article)  # ty: ignore[missing-attribute] - Django's reverse accessor
    assert synced["tracking_authors"] == {str(ada.pk)}
    found = AuthorIndex.search().filter(topics="search").execute()
    assert sorted(hit.doc.name for hit in found) == ["Ada", "Bea"]


@pytest.mark.parametrize("mode", ["on_commit", "off"])
def test_many_to_many_changes_no_index_reads_cost_no_queries(settings, mode):
    from django.contrib.auth.models import Group, User
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    user = User.objects.create(username="ada")
    group = Group.objects.create(name="editors")
    settings.SEARCH_INDEXING = {"mode": mode}
    with CaptureQueriesContext(connection) as queries:
        user.groups.add(group)
    tables = " ".join(query["sql"] for query in queries)
    assert '"auth_group"' not in tables and '"auth_user"' not in tables


@pytest.mark.parametrize("mode", ["on_commit", "inline"])
def test_paused_indexing_records_no_change(
    settings, mode, django_capture_on_commit_callbacks
):
    settings.SEARCH_INDEXING = {"mode": mode, "batch_window": 0}
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        with sift.indexing.paused():
            article = Article.objects.create(title="Alpha", category="dev")
            article.topics.add(Topic.objects.create(name="search"))
            Article.objects.create(title="Beta", category="dev").delete()
    assert callbacks == []
    assert indexed_titles() == []
    with django_capture_on_commit_callbacks(execute=True):
        Article.objects.create(title="Gamma", category="dev")
    assert indexed_titles() == ["Gamma"], "tracking resumes after the pause"


def test_pausing_some_indexes_leaves_the_others_tracked(
    topics_and_authors, synced, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        with sift.indexing.paused(TopicIndex):
            topic = Topic.objects.create(name="search")
            Article.objects.create(title="Alpha", category="dev").topics.add(topic)
    assert "tracking_topics" not in synced
    assert indexed_titles() == ["Alpha"]


def test_pauses_nest(django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        with sift.indexing.paused(ArticleIndex):
            with sift.indexing.paused():
                Article.objects.create(title="Alpha", category="dev")
            Article.objects.create(title="Beta", category="dev")
        Article.objects.create(title="Gamma", category="dev")
    assert indexed_titles() == ["Gamma"]


def test_a_pause_holds_in_async_code(django_capture_on_commit_callbacks):
    from asgiref.sync import async_to_sync, sync_to_async

    async def import_articles():
        with sift.indexing.paused():
            await sync_to_async(Article.objects.create)(title="Alpha", category="dev")

    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        async_to_sync(import_articles)()
    assert callbacks == []
    assert indexed_titles() == []


def test_a_pause_holds_only_in_its_own_thread():
    from concurrent.futures import ThreadPoolExecutor

    from django_sift.indexing import pausing

    with sift.indexing.paused(), ThreadPoolExecutor(max_workers=1) as pool:
        assert pausing.is_paused(ArticleIndex)
        assert not pool.submit(pausing.is_paused, ArticleIndex).result()
