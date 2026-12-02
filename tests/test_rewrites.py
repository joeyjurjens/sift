import pytest

import django_sift as sift
from django_sift.core import indexing
from django_sift.core.query import curation, rewrite
from django_sift.core.query.curation import Curation, MatchType
from django_sift.core.query.nodes import (
    And,
    DocumentIds,
    Match,
    Not,
    Operator,
    Or,
    Pinned,
)
from django_sift.core.query.synonyms import InvalidRule, expand, parse
from django_sift.core.testing import PLACES, ConformancePlaceIndex
from django_sift.models import Curation as DjangoCuration
from django_sift.models import SynonymRule
from tests.testapp.search import ArticleIndex

PlaceIndex = ConformancePlaceIndex


class TestSynonyms:
    rules = parse(["tv, television, telly", "ipod, i-pod => ipod", "new york, nyc"])

    def test_equivalents_expand_both_ways(self):
        assert expand(Match("telly"), self.rules) == Match("tv television telly")
        assert expand(Match("cheap tv"), self.rules) == Match(
            "cheap tv television telly"
        )

    def test_one_way_rules_replace(self):
        assert expand(Match("i-pod"), self.rules) == Match("ipod")
        assert expand(Match("ipod"), self.rules) == Match("ipod")

    def test_multi_word_terms(self):
        assert expand(Match("hotels nyc"), self.rules) == Match("hotels new york nyc")
        assert expand(Match("new york"), self.rules) == Match("new york nyc")

    def test_and_queries_keep_every_term_required(self):
        node = expand(Match("cheap tv", operator=Operator.AND), self.rules)
        assert node == And(
            (
                Match("cheap", operator=Operator.AND),
                Or(
                    tuple(
                        Match(term, operator=Operator.AND)
                        for term in ("tv", "television", "telly")
                    )
                ),
            )
        )

    def test_other_text_queries_are_left_alone(self):
        assert expand(sift.Phrase("tv stand"), self.rules) == sift.Phrase("tv stand")
        unchanged = Match("radio")
        assert expand(unchanged, self.rules) is unchanged

    def test_bad_rules(self):
        with pytest.raises(InvalidRule):
            parse(["=> tv"])


class TestCurations:
    def test_exact_and_contains(self):
        pin = Curation("cheap tv", pinned=("7",))
        assert pin.matches(("cheap", "tv")) and not pin.matches(
            ("cheap", "tv", "stand")
        )
        contains = Curation("tv", MatchType.CONTAINS, hidden=("9",))
        assert contains.matches(("cheap", "tv", "stand"))

    def test_apply_pins_and_hides(self):
        spec = PlaceIndex.search("sea").spec
        assert spec.query is not None
        applied = curation.apply(spec, [Curation("sea", pinned=("3",), hidden=("1",))])
        assert applied.query == Pinned(("3",), spec.query)
        assert applied.filters[-1] == Not(DocumentIds(("1",)))


class TestPipeline:
    @pytest.fixture(autouse=True)
    def rules(self):
        synonyms = parse(["cabin, hut"])
        curations = [Curation("seaside", pinned=("3",), hidden=("2",))]

        def apply(index, spec):
            spec = curation.apply(spec, curations)
            from dataclasses import replace

            return replace(spec, query=expand(spec.query, synonyms))

        sift.register_rewriter(apply)
        indexing.update(PlaceIndex, PLACES)
        yield
        rewrite.rewriters.remove(apply)

    def test_rewriters_apply_on_every_search(self):
        assert [hit.id for hit in PlaceIndex.search("hut").execute()] == ["3"]
        results = PlaceIndex.search("seaside").execute()
        assert [hit.id for hit in results][:2] == ["3", "1"]
        assert "2" not in [hit.id for hit in results]

    def test_without_rewrites(self):
        assert PlaceIndex.search("hut").without_rewrites().execute().total == 0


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
            pinned_ids=f"{self.radio.pk}\n",
            hidden_ids=f"{self.tv.pk}",
        )
        assert self.ids("guide") == [str(self.radio.pk)]
        assert str(self.tv.pk) in self.ids("television guide")

    def test_curation_schedule(self):
        from datetime import timedelta

        from django.utils import timezone

        DjangoCuration.objects.create(
            index_name="testapp.article",
            query="guide",
            hidden_ids=f"{self.tv.pk}",
            active_from=timezone.now() + timedelta(days=1),
        )
        assert str(self.tv.pk) in self.ids("guide")

    def test_saving_reloads_rules(self, django_capture_on_commit_callbacks):
        assert self.ids("tv") == []
        with django_capture_on_commit_callbacks(execute=True):
            SynonymRule.objects.create(rule="tv, television")
        assert len(self.ids("tv")) == 2
        with django_capture_on_commit_callbacks(execute=True):
            SynonymRule.objects.all().delete()
        assert self.ids("tv") == []

    def test_validation(self):
        from django.core.exceptions import ValidationError

        with pytest.raises(ValidationError):
            SynonymRule(rule="=> tv").full_clean()
        with pytest.raises(ValidationError) as caught:
            DjangoCuration(
                index_name="testapp.article", query="?", pinned_ids="1", hidden_ids="1"
            ).full_clean()
        assert {"query", "hidden_ids"} <= caught.value.message_dict.keys()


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
            pinned_ids=f"{article.pk}\n999",
        )
        content = client.get(
            f"/admin/django_sift/curation/{curation.pk}/change/"
        ).content.decode()
        assert "Pinned piece" in content and "not found" in content
        assert "sandbox=1&amp;f-q=news" in content

    def test_sandbox_shows_rewritten_query(self, client):
        SynonymRule.objects.create(rule="tv, television")
        content = client.get(
            "/admin/django_sift/searchindex/testapp.article/?sandbox=1&f-q=tv"
        ).content.decode()
        assert "Rewritten by synonyms and curations" in content
        assert "tv television" in content
