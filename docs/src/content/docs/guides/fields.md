---
title: Fields and flags
description: Pick field types, say what each field is used for, and tune how text is analysed.
---

Each field has a type and flags. The type decides which operations the field offers. The flags decide what it may be used for.

```python
class ProductIndex(sift.ModelIndex):
    name = sift.TextField(boost=3, autocomplete=True)
    description = sift.TextField()
    brand = sift.KeywordField(filterable=True, facetable=True)
    tags = sift.ListField(sift.KeywordField(), filterable=True, facetable=True)
    price = sift.DecimalField(filterable=True, facetable=True, sortable=True)
    rating = sift.FloatField(null=True, filterable=True, sortable=True)
    in_stock = sift.BooleanField(filterable=True, facetable=True)
    released = sift.DateField(filterable=True, sortable=True)
    store = sift.GeoPointField(null=True, filterable=True)

    class Meta:
        model = Product
```

## Field types

| Field | Value | Use it for |
|---|---|---|
| `TextField` | `str` | Text people search in: titles, bodies, descriptions. Searchable by default. Not filterable. |
| `KeywordField` | `str` | Exact values: categories, tags, codes, slugs |
| `IntegerField`, `FloatField`, `DecimalField` | numbers | Prices, counts, ratings |
| `DateField`, `DateTimeField` | `date`, `datetime` | Publication dates, availability |
| `BooleanField` | `bool` | Yes/no flags |
| `GeoPointField` | `sift.GeoPoint(lat, lon)` | Locations, for radius filters and distance sorting |
| `VectorField` | a tuple of floats | Embeddings, for [vector search](vectors.md) |
| `ListField(inner)` | a list | Several values of the inner type, such as tags. A filter matches when any element matches. |
| `ObjectField`, `NestedField` | structured values | See [Object and nested fields](nested-fields.md) |

The operations each type offers are listed in the [field types reference](../reference/field-types.md).

Fields only offer what makes sense for them. A type checker rejects `ProductIndex.name > 3` or `ProductIndex.brand.histogram(interval=10)` before anything runs.

Use aware datetimes (Django's `USE_TZ = True`). Aware datetimes are stored in UTC. Naive ones are stored as given, and engines that need a time zone read them as UTC.

## Flags: what a field is used for

| Flag | Allows | Default |
|---|---|---|
| `searchable` | Text queries | `True` for `TextField`, else `False` |
| `filterable` | `filter()`, `exclude()`, `boost()` | `False` |
| `facetable` | `facet()`, `collapse()` | `False` |
| `sortable` | `order_by()`, `boost()` | `False` |

Using a field for something it isn't declared for fails at once:

```
FieldError: 'category' is not sortable on blog.article; declare it with sortable=True.
```

Declare only what you use. Each flag costs index space, and on Meilisearch and Typesense also write time. You can change flags later: run `python manage.py sift setup`, and `sift rebuild` where the engine says it can't change a field in place.

## Options for every field

| Option | Default | Meaning |
|---|---|---|
| `null` | `False` | The field may be empty. Its type becomes `V \| None`. Indexing `None` into a non-null field raises `DocumentError`. |
| `source` | the field's name | A dotted path to read the value from, such as `"author.name"`. Callables on the path are called. |
| `label` | made from the name | The name people see: facet headings, generated forms, the admin. `in_stock` becomes "In stock". |
| `description` | `""` | Shown in the admin |
| `options` | `{}` | Engine settings, keyed by engine: `{"elasticsearch": {...}}`. See [Engine features](engine-features.md#engine-settings-per-field). |
| `variant_of` | `None` | Store another field's value another way. See [Variants](#variants-one-value-stored-several-ways). |
| `translate` | `None` | Store the field per language. See [Languages](languages.md). |
| `per` | `None` | Store the field per customer group, warehouse or other key. See [Customer data](customer-data.md#values-per-customer-group-or-warehouse). |

## Text fields

```python
title = sift.TextField(boost=3, autocomplete=True, language="nl")
```

| Option | Default | Meaning |
|---|---|---|
| `boost` | `1.0` | How much a match in this field counts, relative to other fields |
| `autocomplete` | `False` | Search-as-you-type queries read this field. See [Autocomplete](autocomplete.md). |
| `language` | the backend's | Analyse the text in this language: stemming and stopwords, so "fietsen" finds "fiets" |
| `analyzer` | `None` | A custom analysis recipe, on Elasticsearch, OpenSearch and Solr |

Languages are two-letter codes. `python_sift.text.languages.LANGUAGES` lists them: `ar`, `da`, `de`, `en`, `es`, `fi`, `fr`, `hu`, `it`, `nl`, `no`, `pt`, `ro`, `ru`, `sv`, `tr`. Changing a field's language needs a rebuild.

How each engine applies `language`:

| Backend | Per-field language |
|---|---|
| Elasticsearch, OpenSearch | The language's built-in analyzer |
| Solr | The configset's `text_<language>` field type. These types don't use sift's managed synonyms and stopwords. |
| Typesense | `locale` and `stem` |
| PostgreSQL | The language's text search configuration, per field |
| Meilisearch | Tokenization only (`localizedAttributes`); Meilisearch doesn't stem |
| SQLite, memory | Not available |

### Analyzers

An analyzer is the recipe that turns text into searchable words: split, lowercase, remove accents, stem. On Elasticsearch, OpenSearch and Solr, a text field can have its own:

```python
from python_sift.text.analysis import PRESETS

sku_words = sift.TextField(analyzer=PRESETS["product_codes"])
```

The presets are `standard`, `names`, `language`, `search_as_you_type`, `exact_insensitive` and `product_codes`. You can also build your own `python_sift.text.analysis.Analyzer`. `backend.explain(analyzer, text)` shows the words after each step.

In Django, the search console has an **Analyzers** section where you try, copy and edit analyzers, and pick one per field. See [Search console](search-console.md#analyzers).

## Keyword fields

Keyword fields match whole values exactly: "Copper Kettle" isn't "copper kettle". A normalizer makes matching ignore case, accents or spacing:

```python
brand_exact = sift.KeywordField(
    variant_of="brand",
    filterable=True,
    sortable=True,
    normalizer=sift.Normalizer("lowercase", "asciifolding"),
)
```

The steps are `lowercase`, `asciifolding`, `trim` and `collapse_spaces`. Values are normalized when indexed, and so is every value a search compares with them. Facets then show normalized values, so normalize a variant used for matching and sorting, not the field people see.

## Variants: one value stored several ways

A variant has no value of its own. It stores another field's value in a different way, for a different kind of search:

```python
class ProductIndex(sift.Index):
    title = sift.TextField(boost=3)
    title_typed = sift.TextField(variant_of="title", autocomplete=True)
    title_sorted = sift.KeywordField(
        variant_of="title",
        sortable=True,
        normalizer=sift.Normalizer("lowercase", "asciifolding"),
    )

    class Meta:
        name = "products"
```

Here `title` is searched by whole words, `title_typed` as you type, and `title_sorted` sorts A to Z without caring about case or accents.

Elasticsearch, OpenSearch and Solr store text variants as engine sub-fields, so each document carries the title once. Elsewhere, sift copies the value when indexing. A [search profile](relevance.md#search-profiles) decides which searches read which variant.

## Fields added without code

Sites differ in what they filter on: one shop needs colour and size, another wattage. Declare where such values come from once with `sift.Attributes`. Which keys become fields is then configuration, usually set in the [search console](search-console.md#fields):

```python
class ProductIndex(sift.ModelIndex):
    name = sift.TextField()
    specs = sift.Attributes("specs")  # a JSON field or any mapping
    values = sift.Attributes(
        lambda product: {v.attribute.code: v.value for v in product.values.all()}
    )

    class Meta:
        model = Product
```

A source returns a mapping of keys to values for each object, with lists for several values. Attributes aren't stored themselves. Fields added from them are, with values converted to the field's type: `"40"` becomes `40`. A value that doesn't fit is left out of that document.

Added fields have no class attribute. Reach them by name:

```python
ProductIndex.search().filter(color="red").facet(ProductIndex.field("color").terms())
```

Without Django, `python_sift.configuration.use(provider)` sets where this configuration comes from. `provider(index)` returns an `IndexSettings` with field overrides (`FieldSettings`) and added fields (`AddedField`).

## Next

- [Object and nested fields](nested-fields.md)
- [Searching](searching.md)
- [Field types reference](../reference/field-types.md)
