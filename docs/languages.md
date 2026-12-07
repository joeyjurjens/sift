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
| Engines | Needs per-field languages: Elasticsearch, OpenSearch, Solr, Meilisearch, Typesense, PostgreSQL | Any engine |

**Use translated fields when** there are a few languages over one shared catalog: most shops, where price, stock and facets are the same in every language and an untranslated product should still be found. This is also what Shopware moved to from an index per language, for the fallback and the number of indexes.

**Use an index per language when** languages are separate catalogs or need their own ranking, there are many languages (or Chinese and Japanese, which need their own tokenizers), the catalog is very large, or analytics and suggestions must be per language. Algolia and Meilisearch recommend this as their default for large or many-language data.

## Where languages come from: translation sources

How a project keeps translations is up to its i18n package: a column per language (`title_nl`, as django-modeltranslation and many in-house packages do), a translations table (django-parler), an object per language (Wagtail). That package tells sift about it once, through a **translation source**, and every index follows it without naming a language.

### Example: an in-house package with a column per language

Say a project's own package, `shop_i18n`, marks which model fields are translated and adds a column per language for them:

```python
# shop_i18n/registry.py: the package's own API
TRANSLATED: dict[type, tuple[str, ...]] = {}


def translatable(*names):
    """@translatable("title", "description") on a model: a column per language."""

    def mark(model):
        TRANSLATED[model] = names
        return model

    return mark
```

```python
# catalogue/models.py: the project's models, columns per language
@translatable("title", "category")
class Product(models.Model):
    sku = models.CharField(max_length=20)
    title_en = models.CharField(max_length=200)
    title_nl = models.CharField(max_length=200, blank=True)
    title_de = models.CharField(max_length=200, blank=True)
    category_en = models.CharField(max_length=100)
    category_nl = models.CharField(max_length=100, blank=True)
    category_de = models.CharField(max_length=100, blank=True)
```

The package tells sift what it knows by implementing a translation source: five methods.

```python
# shop_i18n/search.py
from django.conf import settings
from django.utils import translation

from shop_i18n.registry import TRANSLATED


class ShopI18nSource:
    def languages(self):
        return [code for code, _name in settings.LANGUAGES]  # ["en", "nl", "de"]

    def default_language(self):
        return "en"  # what a missing translation falls back to

    def active_language(self):
        return translation.get_language()  # the request's, from LocaleMiddleware

    def translated_fields(self, cls):
        return TRANSLATED.get(cls, ())  # Product → ("title", "category")

    def value(self, obj, name, language):
        return getattr(obj, f"{name}_{language}", None)  # product.title_nl
```

```python
# shop_i18n/apps.py: registered once, when the package loads
class ShopI18nConfig(AppConfig):
    name = "shop_i18n"

    def ready(self):
        import sift.schema.translations
        from shop_i18n.search import ShopI18nSource

        sift.schema.translations.register(ShopI18nSource())
```

The index says nothing about languages:

```python
# catalogue/sift.py
@sift.register
class ProductIndex(sift.ModelIndex):
    title = sift.TextField(searchable=True)
    category = sift.KeywordField(filterable=True, facetable=True)
    sku = sift.KeywordField(filterable=True)

    class Meta:
        model = Product
```

Because the source says `Product.title` and `Product.category` are translated, the index stores them per language (text analysed in its language), and `sku` once:

```python
>>> list(ProductIndex.get_fields())
['title_en', 'title_nl', 'title_de', 'category_en', 'category_nl', 'category_de', 'sku']
>>> ProductIndex.prepare(product).data
{'title_en': 'Copper kettle', 'title_nl': 'Koperen ketel', 'title_de': '',
 'category_en': 'Kitchen', 'category_nl': 'Keuken', 'category_de': '', 'sku': 'K1'}
```

Code and searches keep saying `title` and `category`; a search reads the request's language, and results carry them in it, falling back to English where a translation is missing:

```python
# In a view, for a Dutch visitor (/nl/zoeken/?q=ketel):
results = ProductIndex.search().query("ketel").execute()
results.hits[0].doc.title  # 'Koperen ketel'

kitchen = ProductIndex.search().filter(ProductIndex.category == "Keuken")  # category_nl
facets = ProductIndex.search().facet(ProductIndex.category.terms()).execute().facets
facets[ProductIndex.category]  # Dutch values: Keuken, Tuin…

ProductIndex.search().language("de").query("kessel")  # another language, explicitly
```

Mark another model `@translatable(...)` and every index of that model is translated too, with no change to sift or the indexes; models the package doesn't mark are indexed as before.

### Other shapes of i18n

The source's five methods fit any way of keeping translations; only `translated_fields` and `value` change:

```python
class JsonTranslations:  # values in a JSON field: product.i18n == {"nl": {"title": "…"}}
    ...

    def translated_fields(self, cls):
        return getattr(cls, "translated", ())  # a class attribute the package sets

    def value(self, obj, name, language):
        return (obj.i18n or {}).get(language, {}).get(name)
```

For an object per language (Wagtail's pages, one per locale), the source also says which classes' objects each have a language and what each object's is (`sift.schema.translations.ObjectLanguages`); the index then stores it, and searches find only their language's objects:

```python
class PerObject:
    ...

    def translated_fields(self, cls):
        return ()  # nothing per language inside one object

    def has_object_languages(self, cls):
        return issubclass(cls, Page)

    def language_of(self, obj):
        return obj.locale.language_code
```

### Which source is used

- **A package registers one** (`sift.schema.translations.register(...)`, as above): that one.
- **Else `SEARCH_TRANSLATIONS = "path.to.Source"`** in Django settings.
- **Else django-sift picks for you:** adapters for the i18n packages installed (`django_sift.translations.ModelTranslation`, `Parler`) and those other packages add with `django_sift.translations.add_adapter()` (django-sift-wagtail adds `WagtailLocales`), combined when there are several, or, with none, `DjangoColumns`: the site's `LANGUAGES` and a column per language, for fields marked `translate=True`.
- **Several packages at once** (modeltranslation for products, Wagtail for pages): `sift.schema.translations.Combined(ModelTranslationSource(), WagtailSource())` asks each in turn which classes it translates.
- **No i18n:** nothing changes; no field is translated unless an index marks it.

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
with sift.schema.translations.using("nl"):
    ProductIndex.search().query("koperen ketel")  # the same
```

- **Which language:** `search.language("nl")`; else the active one (`sift.schema.translations.using()`, or in Django the request's language, from `LocaleMiddleware`); else the default. Regional codes find their language ("nl-BE" reads Dutch); a language the field doesn't have reads the default.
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

Wagtail's localized pages (and similar models) keep each translation as an object of its own with a locale. A source that knows each object's language (`language_of()`; django-sift-wagtail's `WagtailLocales` for `TranslatableMixin` models) makes the index store it in a `language` field, and every search then finds only its language's objects: the request's, `search.language()`'s, else the default's. No fields per language and no partitions: each object is already in one language.

With `django_sift_wagtail` in `INSTALLED_APPS`, `django_sift_wagtail.translations.WagtailLocales` joins the sources by itself. Its languages are `WAGTAIL_CONTENT_LANGUAGES` (else `LANGUAGES`); an object's is its locale's `language_code`. Pages and snippets alike: any model with `TranslatableMixin`. The adapter is tested against Wagtail itself, with a translated snippet (`copy_for_translation()`), so a Wagtail upgrade that changes it shows in sift's suite.
