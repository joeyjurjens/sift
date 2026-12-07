---
title: Languages and translations
description: Search translated content in each visitor's language, with the right stemming per language.
---

If your project already has translations (django-modeltranslation, django-parler, Wagtail locales, or a column per language), sift picks them up. Indexes don't name languages:

```python
@sift.register
class ProductIndex(sift.ModelIndex):
    title = sift.TextField()  # translated in the model: stored per language
    category = sift.KeywordField(filterable=True, facetable=True)  # likewise
    sku = sift.KeywordField(filterable=True)  # not translated: stored once

    class Meta:
        model = Product
```

```python
# A Dutch visitor (/nl/zoeken/?q=ketel), with Django's LocaleMiddleware:
results = ProductIndex.search("ketel").execute()
results.hits[0].doc.title  # 'Koperen ketel'

ProductIndex.search().filter(ProductIndex.category == "Keuken")  # Dutch values
ProductIndex.search("kessel").language("de")  # another language, explicitly
```

Each language is analysed its own way, so "ketels" finds "ketel" and "kettles" finds "kettle".

## Two ways to store languages

| | Translated fields (default) | An index per language |
|---|---|---|
| Stored | One document per product, with `title_en`, `title_nl`, … | One document per product in an index per language |
| A change to price or stock | One write | One write per language |
| Not translated yet | Found and shown through the default language | Missing unless you fill it in |
| Ranking, synonyms, analytics | Shared, per index | Separate per language |
| Engines | Those with per-field languages: Elasticsearch, OpenSearch, Solr, Meilisearch, Typesense, PostgreSQL | Any |

**Use translated fields** for a few languages over one shared catalogue. That's most shops and sites: prices and facets are the same in every language, and an untranslated product should still be found.

**Use an index per language** when languages are separate catalogues, need their own ranking, or there are many of them (or Chinese and Japanese, which need their own tokenizers).

## Translated fields

A translated field is stored as one field per language: `title_en`, `title_nl`, `title_de`. Code keeps saying `title`. A search reads the fields of one language:

```python
from python_sift.schema import translations

ProductIndex.search("koperen ketel").language("nl")

with translations.using("nl"):
    ProductIndex.search("koperen ketel")  # the same
```

- **Which language a search reads:** `search.language(code)`; else the active language (in Django, the request's, from `LocaleMiddleware`); else the default. Regional codes find their language: "nl-BE" reads Dutch. A language the field doesn't have reads the default.
- **Fallback:** text also matches the default language at half the weight, so a product without a Dutch title is still found by its English one, after the Dutch matches.
- **Results** use the declared names: `hit.doc.title` is the Dutch title, or the English one where there's none. Facets and highlights are keyed `title` and `category` too.
- **Django forms** offer each translated facet in the visitor's language. The search console lists each language's field (`title_nl`) so you can tune it separately.

**Cost:** documents carry every language, so they're larger. Adding a language needs a rebuild. There are no extra requests.

### Choosing which fields are translated

| `translate=` | Meaning |
|---|---|
| `None` (default) | Follow the translation source: translated if the model attribute is |
| `True` | Always, in the source's languages |
| `False` | Never |
| `sift.Translate(languages=("en", "de"), source="{name}__{language}")` | Its own languages and where values come from |

```python
class ProductIndex(sift.ModelIndex):
    title = sift.TextField()
    slogan = sift.TextField(translate=True)
    internal_note = sift.TextField(translate=False)

    class Meta:
        model = Product
```

`sift.Translate` also takes `default` (the fallback language) and `fallback` (the weight of the fallback language's text, `0.5`; `0` turns it off).

## An index per language

```python
class ProductIndex(sift.ModelIndex):
    title = sift.TextField()
    price = sift.DecimalField(filterable=True, sortable=True)

    class Meta:
        model = Product
        translations = sift.Translations("partitions")
```

This stores `shop.product__en`, `shop.product__nl` and so on: each a separate index in the engine, with its own settings and statistics.

- **Indexing:** every write goes to every language's index. While a language's documents are prepared, that language is active, and `prepare_<field>()` methods can read `self.partition`.
- **Searching:** a search reads one language's index: `search.partition("nl")`, else `search.language()`, else the active language, else the first.
- **Cost:** every change is written once per language, and each language is an index to run.

`sift.Translations(...)` also takes `languages=` to limit the languages. `Meta.translations = None` turns translations off for an index.

## Where languages come from: translation sources

A **translation source** tells sift which languages exist and how to read a value in one. django-sift picks one for you:

1. A source an installed package registered with `python_sift.schema.translations.register(...)`.
2. Else the class in `SEARCH_TRANSLATIONS = "path.to.Source"`.
3. Else adapters for installed packages: django-modeltranslation, django-parler, and Wagtail (with `django_sift_wagtail` installed). Several are combined.
4. Else `LANGUAGES` from your settings, with a column per language (`title_nl`), for fields marked `translate=True`.

Without any i18n, nothing changes.

### Writing a source

If your project keeps translations its own way, write a source. It has five methods:

```python
from django.conf import settings
from django.utils import translation


class ColumnPerLanguage:
    def languages(self):
        return [code for code, _name in settings.LANGUAGES]

    def default_language(self):
        return "en"

    def active_language(self):
        return translation.get_language()

    def translated_fields(self, cls):
        return getattr(cls, "translated_fields", ())  # e.g. ("title", "category")

    def value(self, obj, name, language):
        return getattr(obj, f"{name}_{language}", None)
```

Register it once, in an `AppConfig.ready()`:

```python
from python_sift.schema import translations

translations.register(ColumnPerLanguage())
```

Or point `SEARCH_TRANSLATIONS` at it. Every index of a model the source translates is then translated, with no change to the index.

For several sources at once (modeltranslation for products, Wagtail for pages), combine them: `translations.Combined(first, second)` from `python_sift.schema` asks each in turn.

## One object per language (Wagtail)

Wagtail keeps each translation as its own page or snippet, with a locale. A source that knows each object's language also implements `has_object_languages(cls)` and `language_of(obj)`. The index then stores each object's language, and searches only find objects in their language.

With `django_sift_wagtail` installed, its `WagtailLocales` source does this for every model with `TranslatableMixin`. Its languages are `WAGTAIL_CONTENT_LANGUAGES`, else `LANGUAGES`.

## Next

- [Fields and flags](fields.md#text-fields): the `language` option on a single field
- [Multiple indexes](multiple-indexes.md#partitions-one-index-per-value): partitions in general
- [Wagtail and django-modelsearch](wagtail.md)
