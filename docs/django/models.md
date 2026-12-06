# Model indexes

`sift.ModelIndex` is an [index](../indexes.md) fed by a Django model. On top of what every index does, it:

- reads documents from the model, through `get_queryset()`;
- uses the primary key as the document id;
- loads model instances for results (`results.objects()`);
- stays in sync when objects are saved or deleted (see [Keeping model indexes in sync](syncing.md)).

```python
# blog/sift.py
import django_sift as sift

from .models import Article, Author, Topic


@sift.register
class ArticleIndex(sift.ModelIndex):
    title = sift.TextField(boost=3, autocomplete=True)
    body = sift.TextField()
    category = sift.KeywordField(filterable=True, facetable=True)
    topics = sift.ListField(sift.KeywordField(), filterable=True, facetable=True)
    author_name = sift.KeywordField(null=True, source="author.name", filterable=True)
    published_at = sift.DateTimeField(filterable=True, sortable=True)

    class Meta:
        model = Article
        related = {Author: "author", Topic: "topics"}

    @classmethod
    def get_queryset(cls):
        return (
            Article.objects.filter(status="published")
            .select_related("author")
            .prefetch_related("topics")
        )

    def prepare_topics(self, obj: Article) -> list[str]:
        return [topic.name for topic in obj.topics.all()]
```

## Which objects are indexed: `get_queryset()`

`get_queryset()` decides which objects belong in the index, and is how rebuilds read them. Default: `Meta.model._default_manager.all()`.

- **Leaving the queryset.** An object that stops matching it, e.g. an article that's unpublished, is removed from the index on its next save.
- **Query counts.** Use `select_related()` and `prefetch_related()` for what your fields read, so indexing a batch costs a fixed number of queries.

## Field values

- **By name.** Fields read the model attribute with the same name.
- **Elsewhere:** `source="author.name"` follows a dotted path, and calls callables on the way.
- **Computed:** a `prepare_<field>(self, obj)` method computes the value. It runs in field order and can use fields prepared before it (`self.title`).
- **Related objects as structured values:** `author = sift.ObjectField(Author)` reads `obj.author`'s fields; `variants = sift.NestedField(Variant, source="variants.all")` reads every related variant. See [object and nested fields](../indexes.md#object-and-nested-fields). Add the models to `Meta.related` so changes to them re-index, and prefetch them in `get_queryset()`.

## Related models: `Meta.related`

When a document includes data from other models (the author's name, topic names), changes to those models should update it. `Meta.related` maps each model to the lookup from your model to it:

```python
class Meta:
    model = Article
    related = {Author: "author", Topic: "topics"}
```

- **What it re-indexes.** Saving an `Author` re-indexes that author's articles. Adding or removing a topic does the same for many-to-many changes.
- **Other relations.** For relations a lookup can't express, override `get_related_objects(cls, instance)` to return the affected objects.

## Results as model instances

```python
results = ArticleIndex.search("climate").execute()
articles = results.objects()  # Article instances, in hit order; missing ones skipped
articles = await results.aobjects()  # async, through Django's async ORM
```

`objects()` loads with `get_queryset()` in one query, so its `select_related()` applies. Objects deleted since they were indexed are skipped.

## Starting from a queryset: `search_in()`

Django scopes data well: managers, `published()`, a section's articles, a user's own. `search_in()` starts the index's search from such a queryset, with its filters and ordering applied by the engine, and the same typed API from there:

```python
search = ArticleIndex.search_in(Article.objects.published().filter(section=section))
results = (
    search.query("climate")
    .filter(ArticleIndex.views > 100)
    .facet(ArticleIndex.category.terms())
    .execute()
)
```

It translates what means exactly the same in the engine: `exact`, `in`, comparisons, `range`, `startswith` and `isnull` on the index's filterable fields (a field reads the model field of its name, or its `source`), the primary key (by document id), `and`, `or` and `not`, and `order_by()` on sortable fields. Anything else, a join to another model, a subquery, `icontains`, raises `django_sift.querysets.Untranslatable`, naming the filter, rather than dropping it: give the index a filterable field for it, or filter in sift.

An index decides how model fields and subclasses map to it, by overriding `queryset_field(model_field)` and `queryset_types(model)`; [django-sift-modelsearch](modelsearch-and-wagtail.md)'s indexes, which hold a model and its subclasses, do.

## Meta options for model indexes

| Option | Default |
|---|---|
| `model` | required |
| `name` | the model label, e.g. `"blog.article"` |
| `related` | `{}` |

All other options (`description`, `backends`, `abstract`) are the same as for [any index](../indexes.md#meta-options).

## Registering

Decorate model indexes with `@sift.register` in your app's `sift.py`. django-sift imports those modules at startup. Unregistered indexes still search, but aren't synced, listed in the admin, or handled by `manage.py sift`.
