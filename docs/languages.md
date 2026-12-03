# Several languages

A shop in English and Dutch, a news site in five languages: each language needs its own analysis (stemming, stopwords: "ketels" should find "ketel"), and visitors should search in theirs. There are two ways to store it, and sift supports both:

| | **Translated fields**: every language in one document | **An index per language** |
|---|---|---|
| What's stored | One document per product, with `title_en`, `title_nl`… | One document per product per language, in an index per language |
| Writes | A change (price, stock) is one write | One write per language |
| Rebuilds | One | One per language; a language can be rebuilt alone |
| A value not translated yet | Found and shown through the default language (built in) | Missing in that language unless you copy it in |
| Search across languages | One search | Several searches merged |
| Ranking, synonyms, suggestions, analytics per language | Shared index settings; synonyms and curations per index | Fully separate per language |
| Size | Documents grow with each language | Each index stays the size of one language |
| Engines | Needs per-field languages: Elasticsearch, OpenSearch, Solr, Meilisearch, Typesense; PostgreSQL uses one configuration for the whole table | Any engine |

**Use translated fields when** there are a few languages over one shared catalog: most shops, where price, stock and facets are the same in every language and an untranslated product should still be found. This is also what Shopware moved to from an index per language, for the fallback and the number of indexes.

**Use an index per language when** languages are separate catalogs or need their own ranking, there are many languages (or Chinese and Japanese, which need their own tokenizers), the catalog is very large, or analytics and suggestions must be per language. Algolia and Meilisearch recommend this as their default for large or many-language data.

## Translated fields

```python
class ProductIndex(sift.ModelIndex):
    title = sift.translated(
        sift.TextField(searchable=True), languages=("en", "nl", "de")
    )
    category = sift.translated(
        sift.KeywordField(filterable=True, facetable=True), languages=("en", "nl", "de")
    )
    price = sift.DecimalField(filterable=True, sortable=True)
```

- **What's stored:** `title_en`, `title_nl` and `title_de`, each a field of its own with its language set, so engines stem and stop each language its own way. Other fields (`price`) are stored once.
- **Where values come from:** the object's `title_en`, `title_nl`… by default: columns per language, as django-modeltranslation and similar packages make them. `source="{name}__{language}"` takes another pattern (an attribute path); `source=lambda obj, language: obj.translations[language].title` reads them any way.
- **The default language** (`default=`, else the first) is what other languages fall back to. A value missing in another language is normal: those fields may be empty.

**Searching.** Code keeps naming the field as declared: `ProductIndex.title`, `ProductIndex.category == "Keuken"`, `ProductIndex.category.terms()`, `order_by(ProductIndex.category.asc())`. A search runs in one language, and everything naming a translated field reads that language's:

```python
ProductIndex.search().language("nl").query("koperen ketel")
with sift.translations.using("nl"):
    ProductIndex.search().query("koperen ketel")  # the same
```

- **Which language:** `search.language("nl")`; else the active one (`sift.translations.using()`, or in Django the request's language, from `LocaleMiddleware`); else the default. Regional codes find their language ("nl-BE" reads Dutch); a language the field doesn't have reads the default.
- **Fallback:** text also reads the default language at half the weight (`fallback=0.5`; `0` turns it off), so a product without a Dutch title is still found by its English one, after the Dutch matches.
- **Results** name the field as declared: `hit.doc.title` is the Dutch title, or the English one where there's none; facets are keyed `category`; highlights `title`.
- **Profiles** name it as declared too: `sift.Profile(sift.Searched(title, boost=3))` reads the search's language. Naming one language's field (`title_de`) reads only that.
- **Django:** searches in views, forms and the API follow the request's language. Generated forms offer one facet per translated field, in the visitor's language. The console lists each language's field (`title_nl`), so each can be tuned on its own page.

**Costs.** One extra rename of field names per search, in Python, no extra requests. Documents carry every language, so they're larger, and adding a language means a rebuild.

## An index per language

One index class, stored as an index per language: **partitions**.

```python
class ProductIndex(sift.ModelIndex):
    title = sift.TextField(searchable=True)
    description = sift.TextField(searchable=True)
    price = sift.DecimalField(filterable=True, sortable=True)

    class Meta:
        partitions = sift.Partitions(("en", "nl", "de"), language=True)
```

- **What's stored:** `shop.product__en`, `shop.product__nl` and `shop.product__de`, each with the same fields, its text analysed in its language. Each partition is an index of its own in the engine: its own settings, statistics and storage.
- **Where values come from:** each partition's documents are prepared with its language active, so fields read the value for it:
  - In Django the language is activated (`translation.override`), so django-modeltranslation and similar packages' fields (`product.title`) give that language's value.
  - `Field(source="title_{partition}")` reads a column per language.
  - `prepare_<field>(self, obj)` methods see `self.partition`.
- **Searching:** a search reads one partition: `search.partition("nl")`, else the search's language (`search.language()`), else the active one (in Django, the request's), else the first. `ProductIndex.in_partition("nl")` is that partition's index class.
- **Writing:** `sift.indexing.update`, `rebuild`, `delete` and `clear`, Django's automatic syncing, jobs and `manage.py sift` write every partition; each object is prepared once per partition.
- **The console** counts every partition's documents. Admin settings (fields, profiles, synonyms) apply to all partitions alike.

**Costs.** Every change is written once per language, and each partition is an index to run: shards and memory on Elasticsearch and OpenSearch, an index on Meilisearch and Typesense. A value not translated yet isn't there unless your preparation fills it in.

## Wagtail and other one-object-per-language models

Wagtail's localized pages (and similar models) keep each translation as an object of its own with a `locale`. Index them as they are, with the locale as a field, and filter searches by it (`search.filter(PageIndex.locale == "nl")`, in `restrict()` for the request's language); or partition by language and give each partition only its locale's objects.
