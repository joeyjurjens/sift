import django_sift as sift
from tests.testapp.models import Article, Author, Topic


@sift.register
class ArticleIndex(sift.ModelIndex):
    title = sift.TextField(boost=3, autocomplete=True)
    body = sift.TextField()
    category = sift.KeywordField(filterable=True, facetable=True)
    tags = sift.ListField(sift.KeywordField(), filterable=True, facetable=True)
    views = sift.IntegerField(filterable=True, sortable=True)
    author_name = sift.KeywordField(null=True, source="author.name", filterable=True)
    topics = sift.ListField(sift.KeywordField(), filterable=True, facetable=True)
    meta = sift.Attributes(
        lambda article: {
            "first_tag": article.tags.split(",")[0] if article.tags else None,
            "size": "long" if article.views >= 100 else "short",
        },
        description="Computed from each article, for added fields.",
    )

    class Meta:
        model = Article
        description = "Articles from the test app"
        related = {Author: "author", Topic: "topics"}

    @classmethod
    def get_queryset(cls):
        return (
            Article.objects.filter(published=True)
            .select_related("author")
            .prefetch_related("topics")
        )

    def prepare_tags(self, obj: Article) -> list[str]:
        return [tag for tag in obj.tags.split(",") if tag]

    def prepare_topics(self, obj: Article) -> list[str]:
        return [topic.name for topic in obj.topics.all()]
