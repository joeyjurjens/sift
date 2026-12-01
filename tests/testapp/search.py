import django_sift as sift

from .models import Article


@sift.register
class ArticleIndex(sift.ModelIndex):
    title = sift.TextField(boost=3)
    body = sift.TextField()
    category = sift.KeywordField(filterable=True, facetable=True)
    tags = sift.ListField(sift.KeywordField(), filterable=True, facetable=True)
    views = sift.IntegerField(filterable=True, sortable=True)

    class Meta:
        model = Article
        description = "Articles from the test app"

    @classmethod
    def get_queryset(cls):
        return Article.objects.filter(published=True)

    def prepare_tags(self, obj: Article) -> list[str]:
        return [tag for tag in obj.tags.split(",") if tag]
