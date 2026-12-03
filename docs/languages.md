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

## Where languages come from: translation sources

How a project keeps translations is up to its i18n package: a column per language (`title_nl`, as django-modeltranslation and many in-house packages do), a translations table (django-parler), an object per language (Wagtail). That package tells sift, once, through a **translation source**, and indexes follow it without naming a language:

```python
class TranslationSource(Protocol):  # sift.translations
    def languages(self) -> Sequence[str]: ...  # the site's
    def default_language(self) -> str: ...  # what others fall back to
    def active_language(self) -> str | None: ...  # the request's
    def translated_fields(
        self, cls: type
    ) -> Collection[str]: ...  # attributes per language
    def value(self, obj, name: str, language: str): ...  # one language's value
    # Optional, for an object per language (Wagtail):
    def language_of(self, obj) -> str | None: ...
```

- **Registering:** `sift.translations.register(MySource())`, e.g. in the i18n package's `AppConfig.ready()`. An in-house package ships its source with itself; nothing in sift changes.
- **Django picks one by itself:** `SEARCH_TRANSLATIONS = "path.to.Source"` if set; else an adapter for each package installed, combined (`django_sift.translations.ModelTranslation`, `Parler`, `WagtailLocales`); else the plain source, `django_sift.translations.DjangoColumns`: the site's `LANGUAGES`, the request's language and a column per language.
- **Several packages at once** (modeltranslation for products, Wagtail for pages): `sift.translations.Combined(...)` asks each in turn; Django combines the installed ones.
- **Without i18n** nothing changes: no field is translated unless marked.

## Translated fields

```python
class ProductIndex(sift.ModelIndex):
    title = sift.TextField(searchable=True)  # per language when the source says so
    category = sift.KeywordField(filterable=True, facetable=True)
    price = sift.DecimalField(filterable=True, sortable=True)
    slogan = sift.TextField(translate=True)  # always, in the source's languages
    internal = sift.TextField(translate=False)  # never
    code = sift.TextField(
        translate=sift.Translate(languages=("en", "de"), source="{name}__{language}")
    )
```

- **Which fields:** a model index asks the source which of its model's attributes are translated (`translated_class()`; other indexes override it, or mark fields). `translate=None` (the default) follows the source, `True` always, `False` never; `sift.Translate(...)` sets the field's own languages, `default`, `source` (a pattern such as `"{name}__{language}"`, or a function of object and language) and `fallback`.
- **What's stored:** `title_en`, `title_nl`…, each a field of its own with its language set, so engines stem and stop each language its own way. Other fields (`price`) are stored once.
- **Where values come from:** the source reads them (`value()`); a field's own `source` pattern or function wins. A value missing in a language is normal: those fields may be empty.
- **Per index:** `Meta.translations = sift.Translations("fields")` is the default; `sift.Translations("partitions")` stores an index per language instead ([below](#an-index-per-language)); `languages=` limits them; `None` turns translations off for the index.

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
    price = sift.DecimalField(filterable=True, sortable=True)

    class Meta:
        translations = sift.Translations("partitions")  # the source's languages
```

- **What's stored:** `shop.product__en`, `shop.product__nl`…, each with the same fields, its text analysed in its language. Each partition is an index of its own in the engine: its own settings, statistics and storage.
- **Where values come from:** each partition reads its language's value of the translated fields through the source; while its documents are prepared, its language is active (in Django, `translation.override`), and `prepare_<field>(self, obj)` methods see `self.partition`.
- **Without a source:** `Meta.partitions = sift.Partitions(("en", "nl"), language=True)` with `Field(source="title_{partition}")`.
- **Searching:** a search reads one partition: `search.partition("nl")`, else the search's language (`search.language()`), else the active one (in Django, the request's), else the first. `ProductIndex.in_partition("nl")` is that partition's index class.
- **Writing:** `sift.indexing.update`, `rebuild`, `delete` and `clear`, Django's automatic syncing, jobs and `manage.py sift` write every partition; each object is prepared once per partition.
- **The console** counts every partition's documents. Admin settings (fields, profiles, synonyms) apply to all partitions alike.

**Costs.** Every change is written once per language, and each partition is an index to run: shards and memory on Elasticsearch and OpenSearch, an index on Meilisearch and Typesense. A value not translated yet isn't there unless your preparation fills it in.

## Wagtail and other one-object-per-language models

Wagtail's localized pages (and similar models) keep each translation as an object of its own with a locale. A source that knows each object's language (`language_of()`; Django's `WagtailLocales` for `TranslatableMixin` models) makes the index store it in a `language` field, and every search then finds only its language's objects: the request's, `search.language()`'s, else the default's. No fields per language and no partitions: each object is already in one language.
