---
title: Languages and translations
description: Search translated content in each visitor's language, with the right stemming for each language.
---

This page covers indexing content in several languages and searching it in the visitor's language. Each language is analysed its own way, so "ketels" finds "ketel" in Dutch and "kettles" finds "kettle" in English.

## Two ways to store languages

sift can store translations in two ways:

| | Translated fields (the default) | An index per language |
|---|---|---|
| Storage | One document per product, with fields `title_en`, `title_nl` and so on | One document per product in a separate index for each language |
| A change to price or stock | One write | One write per language |
| Content that isn't translated yet | Found and shown in the default language | Missing unless you fill it in |
| Ranking, synonyms, analytics | Shared, per index | Separate for each language |
| Engines | Those with a language per field: Elasticsearch, OpenSearch, Solr, Meilisearch, Typesense, PostgreSQL | Any |

Use translated fields for a few languages over one shared catalogue. Most shops and sites fit this case. Prices and facets are the same in every language, and a product that isn't translated yet should still be found.

Use an index per language when the languages are separate catalogues or need their own ranking. It's also the better choice for many languages, and for Chinese and Japanese, which need their own tokenizers.

## Translated fields

A translated field is stored as one field per language, such as `title_en`, `title_nl` and `title_de`. In your code you keep using `title`.

Translated fields need a translation source, which tells sift which languages exist and where to read each language's value. The simplest source is `Columns`, which reads a value per language from attributes or keys named `<field>_<language>`:

```python
import python_sift as sift
from python_sift.schema import translations

translations.register(translations.Columns(["en", "nl", "de"], default="en"))


class ProductIndex(sift.Index):
    title = sift.TextField(translate=True)
    category = sift.KeywordField(filterable=True, facetable=True, translate=True)
    sku = sift.KeywordField(filterable=True)  # not translated: stored once

    class Meta:
        name = "products"
```

The documents you index then provide `title_en`, `title_nl`, `category_en` and so on. In Django, a source is picked for you. See [Where languages come from](#where-languages-come-from-translation-sources).

### Searching in a language

A search reads the fields of one language. Choose it with `language()`, or make a language active around your code with `translations.using()`:

```python
ProductIndex.search("koperen ketel").language("nl")

with translations.using("nl"):
    ProductIndex.search("koperen ketel")  # the same
```

A search uses the language given to `language()`. Without one, it uses the active language, and after that the default language. In Django, the active language is the request's language from `LocaleMiddleware`.

Regional codes find their language, so "nl-BE" reads the Dutch fields. A language the field doesn't have reads the default language.

Filters compare against the values of the search's language:

```python
ProductIndex.search().language("nl").filter(ProductIndex.category == "Keuken")
```

### Fallback to the default language

Text also matches the default language's fields, at half the weight. A product without a Dutch title is still found by its English title, after the products that match in Dutch.

Results use the field names you declared. `hit.doc.title` is the Dutch title, or the English one when there is no Dutch title. Facets and highlights are also keyed by `title` and `category`.

### Cost

Documents carry every language, so they are larger. Adding a language needs a rebuild. Searches need no extra requests.

### Choosing which fields are translated

The `translate` argument of a field decides whether it's translated:

| `translate=` | Meaning |
|---|---|
| `None` (the default) | Follow the translation source. The field is translated if the source says the attribute is. |
| `True` | Always translated, in the source's languages |
| `False` | Never translated |
| `sift.Translate(...)` | Translated with its own settings |

`sift.Translate` takes these arguments:

| Argument | Meaning |
|---|---|
| `languages` | The field's languages. Defaults to the source's languages. |
| `default` | The fallback language. Defaults to the source's default language. |
| `source` | Where values come from: a pattern such as `"{name}__{language}"`, or a function of the object and the language. Defaults to the translation source. |
| `fallback` | The weight of the default language's text. Defaults to `0.5`. `0` turns the fallback off. |

A field with `sift.Translate(languages=...)` works without a translation source. Its values are then read from `<field>_<language>`, here `title_en` and `title_nl`:

```python
class PageIndex(sift.Index):
    title = sift.TextField(translate=sift.Translate(languages=("en", "nl")))

    class Meta:
        name = "pages"
```

### Translated fields in Django

django-sift finds the translated attributes of your models through the translation source, so indexes don't need to name languages:

```python
import django_sift as sift


@sift.register
class ProductIndex(sift.ModelIndex):
    title = sift.TextField()  # translated in the model: stored per language
    category = sift.KeywordField(filterable=True, facetable=True)  # likewise
    sku = sift.KeywordField(filterable=True)  # not translated: stored once
    slogan = sift.TextField(translate=True)
    internal_note = sift.TextField(translate=False)

    class Meta:
        model = Product
```

```python
# A Dutch visitor on /nl/zoeken/?q=ketel, with LocaleMiddleware
results = ProductIndex.search("ketel").execute()
results.hits[0].doc.title  # 'Koperen ketel'

ProductIndex.search("kessel").language("de")  # another language, explicitly
```

Django search forms show each translated facet in the visitor's language. The search console lists each language's field, such as `title_nl`, so you can tune each one separately.

## An index per language

Set `Meta.translations` to store a separate index for each language:

```python
class ProductIndex(sift.Index):
    title = sift.TextField(translate=True)
    price = sift.DecimalField(filterable=True, sortable=True)

    class Meta:
        name = "products"
        translations = sift.Translations("partitions")
```

This stores indexes named `products__en`, `products__nl` and so on. Each one is a separate index in the engine, with its own settings and statistics.

Every write goes to every language's index. While the documents for a language are prepared, that language is active. `prepare_<field>()` methods can read the language as `self.partition`.

A search reads one language's index. It uses the value given to `search.partition()`. Without one, it uses `search.language()`, then the active language, then the first language.

Every change is written once per language, and each language is an extra index to run.

`sift.Translations` also takes `languages` to limit the languages, and `fallback` for the default language's weight. `Meta.translations = None` turns translations off for an index.

Indexes per language are a kind of [partition](multiple-indexes.md#partitions-one-index-per-value).

## Where languages come from: translation sources

A translation source tells sift which languages exist and how to read a value in each language. Register one with `python_sift.schema.translations.register()`.

Without a source, only fields that give their own languages with `sift.Translate(languages=...)` are translated. A field with `translate=True` and no source raises `ConfigurationError`, because sift doesn't know the languages.

django-sift picks a source for you, in this order:

1. A source that an installed package registered with `python_sift.schema.translations.register()`.
2. The class named in the `SEARCH_TRANSLATIONS` setting, such as `"path.to.Source"`.
3. Adapters for installed packages: django-modeltranslation, django-parler, and Wagtail when `django_sift_wagtail` is installed. If several are installed, they are combined.
4. `LANGUAGES` from your settings, with a column per language (`title_nl`), for fields marked `translate=True`.

### Writing a source

If your project stores translations in its own way, write a source. A source has five methods:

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

`translated_fields()` receives the class of the indexed objects. For model indexes this is the model. Plain `sift.Index` classes have no such class, so their fields are only translated when they set `translate=True` or `sift.Translate`.

Register the source once. In Django, do this in an `AppConfig.ready()` method:

```python
from python_sift.schema import translations

translations.register(ColumnPerLanguage())
```

In Django you can instead point `SEARCH_TRANSLATIONS` at the class. Every index of a model that the source translates is then translated, without changes to the index.

To use several sources at once, for example django-modeltranslation for products and Wagtail for pages, combine them with `translations.Combined(first, second)`. It asks each source in turn.

## One object per language (Wagtail)

Wagtail stores each translation as its own page or snippet, with a locale. A source for this kind of content also implements `has_object_languages(cls)` and `language_of(obj)`. The index then stores each object's language, and a search only finds objects in its language.

With `django_sift_wagtail` installed, its `WagtailLocales` source does this for every model with `TranslatableMixin`. Its languages are `WAGTAIL_CONTENT_LANGUAGES`, or `LANGUAGES` if that isn't set.

## See also

- [Fields and flags](fields.md#text-fields), for the `language` option on a single field
- [Multiple indexes](multiple-indexes.md#partitions-one-index-per-value), for partitions in general
- [Wagtail and django-modelsearch](wagtail.md)
