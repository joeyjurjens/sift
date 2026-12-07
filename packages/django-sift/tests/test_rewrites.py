from dataclasses import replace
from typing import Any, ClassVar

import pytest

from django_sift.models import Curation as DjangoCuration
from django_sift.models import SynonymRule
from python_sift import indexing
from python_sift.backends.base.features import Feature
from python_sift.backends.memory import MemoryBackend
from tests.testapp.sift import ArticleIndex


@pytest.mark.django_db
class TestAdminManagedRewrites:
    @pytest.fixture(autouse=True)
    def articles(self, settings):
        from tests.testapp.models import Article

        settings.SEARCH_INDEXING = {"mode": "off"}
        self.tv = Article.objects.create(title="Television guide", category="dev")
        self.radio = Article.objects.create(title="Radio guide", category="dev")
        self.old = Article.objects.create(title="Old television", category="home")
        indexing.update(ArticleIndex)

    def ids(self, query: str) -> list[str]:
        return [hit.id for hit in ArticleIndex.search(query).execute()]

    def test_synonyms_for_one_index_or_all(self):
        SynonymRule.objects.create(index_name="testapp.article", rule="tv, television")
        SynonymRule.objects.create(rule="wireless => radio")
        assert set(self.ids("tv")) == {str(self.tv.pk), str(self.old.pk)}
        assert self.ids("wireless") == [str(self.radio.pk)]

    def test_disabled_and_other_index_rules_are_ignored(self):
        SynonymRule.objects.create(rule="tv, television", enabled=False)
        SynonymRule.objects.create(index_name="elsewhere", rule="tv, television")
        assert self.ids("tv") == []

    def test_curation_pins_and_hides(self):
        DjangoCuration.objects.create(
            index_name="testapp.article",
            query="guide",
            pinned=[str(self.radio.pk)],
            hidden=[str(self.tv.pk)],
        )
        assert self.ids("guide") == [str(self.radio.pk)]
        assert str(self.tv.pk) in self.ids("television guide")

    def test_a_curation_waits_for_its_start(self):
        from datetime import timedelta

        from django.utils import timezone

        DjangoCuration.objects.create(
            index_name="testapp.article",
            query="guide",
            hidden=[str(self.tv.pk)],
            active_from=timezone.now() + timedelta(days=1),
        )
        assert str(self.tv.pk) in self.ids("guide")

    def test_saving_and_deleting_rules_reloads_them(
        self, django_capture_on_commit_callbacks
    ):
        assert self.ids("tv") == []
        with django_capture_on_commit_callbacks(execute=True):
            SynonymRule.objects.create(rule="tv, television")
        assert len(self.ids("tv")) == 2
        with django_capture_on_commit_callbacks(execute=True):
            SynonymRule.objects.all().delete()
        assert self.ids("tv") == []

    def test_rules_apply_before_the_transaction_commits(self):
        assert self.ids("tv") == []
        SynonymRule.objects.create(rule="tv, television")
        assert len(self.ids("tv")) == 2

    def test_a_rolled_back_rule_does_not_stay_loaded(self):
        from django.db import transaction

        assert self.ids("tv") == []
        with pytest.raises(RuntimeError), transaction.atomic():
            SynonymRule.objects.create(rule="tv, television")
            assert len(self.ids("tv")) == 2
            raise RuntimeError
        assert self.ids("tv") == []

    def test_invalid_rules_and_curations_fail_validation(self):
        from django.core.exceptions import ValidationError

        with pytest.raises(ValidationError):
            SynonymRule(rule="=> tv").full_clean()
        with pytest.raises(ValidationError) as caught:
            DjangoCuration(
                index_name="testapp.article", query="?", pinned=["1"], hidden=["1"]
            ).full_clean()
        assert {"query", "hidden"} <= caught.value.message_dict.keys()


@pytest.mark.django_db(transaction=True)
def test_async_search_uses_admin_rewrites(settings):
    import asyncio

    from tests.testapp.models import Article

    settings.SEARCH_INDEXING = {"mode": "off"}
    Article.objects.create(title="Television guide", category="dev")
    indexing.update(ArticleIndex)
    SynonymRule.objects.create(rule="tv, television")

    async def run():
        return await ArticleIndex.search("tv").aexecute()

    assert asyncio.run(run()).total == 1


@pytest.mark.django_db
def test_async_search_reads_admin_rewrites_inside_the_tests_transaction(settings):
    from asgiref.sync import async_to_sync

    from tests.testapp.models import Article

    settings.SEARCH_INDEXING = {"mode": "off"}
    Article.objects.create(title="Television guide", category="dev")
    indexing.update(ArticleIndex)
    SynonymRule.objects.create(rule="tv, television")

    async def run():
        return await ArticleIndex.search("tv").aexecute()

    assert async_to_sync(run)().total == 1


@pytest.mark.django_db
class TestRewriteAdmin:
    @pytest.fixture
    def client(self):
        from django.contrib.auth.models import User
        from django.test import Client

        client = Client()
        client.force_login(User.objects.create_superuser("admin", "a@example.com", "x"))
        return client

    def test_synonym_form_offers_indexes_and_previews(self, client):
        content = client.get("/admin/django_sift/synonymrule/add/").content.decode()
        assert "testapp.article" in content and "All indexes" in content
        rule = SynonymRule.objects.create(rule="tv, telly")
        content = client.get(
            f"/admin/django_sift/synonymrule/{rule.pk}/change/"
        ).content.decode()
        assert "“telly” → “tv”, “telly”" in content

    def test_curation_preview_names_documents(self, client, settings):
        from tests.testapp.models import Article

        settings.SEARCH_INDEXING = {"mode": "off"}
        article = Article.objects.create(title="Pinned piece", category="dev")
        curation = DjangoCuration.objects.create(
            index_name="testapp.article",
            query="news",
            pinned=[str(article.pk), "999"],
        )
        content = client.get(
            f"/admin/django_sift/curation/{curation.pk}/change/"
        ).content.decode()
        assert "Pinned piece" in content and "not found" in content
        assert "search/?q=news" in content, "a link to try it in the preview"

    def test_preview_shows_rewritten_query(self, client):
        SynonymRule.objects.create(rule="tv, television")
        content = client.get(
            "/admin/django_sift/searchindex/testapp.article/search/?q=tv"
        ).content.decode()
        assert "Your rules changed this search" in content
        assert "“tv” also finds" in content and "television" in content


class NativeSynonymsBackend(MemoryBackend):
    """A memory backend that claims native synonyms and records what it gets."""

    received: ClassVar[dict[str, Any]] = {}
    features = replace(
        MemoryBackend.features,
        supported=MemoryBackend.features.supported
        | {Feature.TEXT_SYNONYMS, Feature.TEXT_STOPWORDS},
    )

    def set_synonyms(self, index, rules):
        type(self).received[index._meta.name] = rules

    def set_stopwords(self, index, words):
        type(self).received[f"stopwords:{index._meta.name}"] = words


@pytest.mark.django_db
def test_rules_are_pushed_to_native_engines_not_expanded(
    settings, django_capture_on_commit_callbacks
):
    import python_sift as sift

    settings.SEARCH_BACKENDS = {
        "default": {"BACKEND": f"{__name__}.NativeSynonymsBackend"}
    }
    sift.search_backends.close_all()
    with django_capture_on_commit_callbacks(execute=True):
        SynonymRule.objects.create(rule="tv, television")
    pushed = NativeSynonymsBackend.received["testapp.article"]
    assert pushed.mapping[("tv",)] == (("tv",), ("television",))
    rewritten = ArticleIndex.search("tv").rewritten()
    assert rewritten.query == sift.Match("tv")


@pytest.mark.django_db
def test_stopwords_are_left_out_or_pushed(settings, django_capture_on_commit_callbacks):
    import python_sift as sift
    from django_sift.models import StopwordList

    StopwordList.objects.create(words="the, of")
    assert ArticleIndex.search("the guide").rewritten().query == sift.Match("guide")

    settings.SEARCH_BACKENDS = {
        "default": {"BACKEND": f"{__name__}.NativeSynonymsBackend"}
    }
    sift.search_backends.close_all()
    with django_capture_on_commit_callbacks(execute=True):
        StopwordList.objects.create(index_name="testapp.article", words="a")
    assert NativeSynonymsBackend.received["stopwords:testapp.article"] == frozenset(
        {"the", "of", "a"}
    )
    assert ArticleIndex.search("the guide").rewritten().query == sift.Match("the guide")


@pytest.mark.django_db
def test_the_stopword_admin_explains_the_list(client):
    from django.contrib.auth.models import User

    client.force_login(User.objects.create_superuser("admin", "a@example.com", "x"))
    from django_sift.models import StopwordList

    words = StopwordList.objects.create(words="the, of")
    page = client.get(f"/admin/django_sift/stopwordlist/{words.pk}/change/")
    assert page.status_code == 200
    assert "Left out of searches" in page.content.decode()
