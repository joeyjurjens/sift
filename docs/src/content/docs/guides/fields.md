---
title: Fields and flags
description: Choose field types, declare what each field is used for, and configure how text is analysed.
---

Every field of an index has a type and a set of flags. The type decides which operations the field offers, such as range filters on numbers. The flags decide which of those operations you may use. This page covers both, along with the options for text and keyword fields.

```python
import python_sift as sift


class ProductIndex(sift.Index):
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
        name = "products"
```

## Field types

| Field | Value | Use it for |
|---|---|---|
| `TextField` | `str` | Text that people search in, such as titles, bodies and descriptions. Searchable by default. Not filterable. |
| `KeywordField` | `str` | Exact values, such as categories, tags, codes and slugs |
| `IntegerField`, `FloatField`, `DecimalField` | numbers | Prices, counts, ratings |
| `DateField`, `DateTimeField` | `date`, `datetime` | Publication dates, availability |
| `BooleanField` | `bool` | Yes/no values |
| `GeoPointField` | `sift.GeoPoint(lat, lon)` | Locations, for radius filters and sorting by distance |
| `VectorField` | a tuple of floats | Embeddings, for [vector search](vectors.md) |
| `ListField(inner)` | a list | Several values of the inner type, such as tags. A filter matches when any element matches. |
| `PhoneticField(variant_of=...)` | a list of keys | How another field's words sound. See [Matching by sound](#matching-by-sound). |
| `ObjectField`, `NestedField` | structured values | See [Object and nested fields](nested-fields.md). |

The [field types reference](../reference/field-types.md) lists the operations each type offers.

A field only has the methods that make sense for its type. A type checker rejects `ProductIndex.name > 3` and `ProductIndex.brand.histogram(interval=10)` before the code runs.

Use timezone-aware datetimes. Aware datetimes are stored in UTC. Naive datetimes are stored as given, and every backend reads them as UTC, both in documents and in filters. A filter can compare naive and aware datetimes, and gives the same results on every backend.

## Flags

The flags declare what a field is used for:

| Flag | Allows | Default |
|---|---|---|
| `searchable` | Text queries | `True` for `TextField`, `False` for other types |
| `filterable` | `filter()`, `exclude()`, `boost()` | `False` |
| `facetable` | `facet()`, `collapse()` | `False` |
| `sortable` | `order_by()`, `boost()` | `False` |

Using a field for something it isn't declared for raises an error straight away:

```
FieldError: 'category' is not sortable on blog.article; declare it with sortable=True.
```

Only declare the flags you use. Each flag takes index space, and on Meilisearch and Typesense it also adds write time.

You can change flags later. Apply the change with `python_sift.indexing.setup()`, as described in [Applying changes to an index](defining-an-index.md#applying-changes-to-an-index). When the engine can't change a field in place, it tells you to rebuild the index.

## Options for every field

| Option | Default | Meaning |
|---|---|---|
| `null` | `False` | The field may be empty, and its type becomes `V \| None`. Indexing `None` into a field without `null=True` raises `DocumentError`. |
| `source` | the field's name | A dotted path to read the value from, such as `"author.name"`. Callables on the path are called. |
| `label` | made from the name | The name people see in facet headings, generated forms and the admin. `in_stock` becomes "In stock". |
| `description` | `""` | Shown in the admin |
| `options` | `{}` | Engine settings, keyed by engine, such as `{"elasticsearch": {...}}`. See [Engine features](engine-features.md#engine-settings-per-field). |
| `variant_of` | `None` | Store another field's value in a different way. See [Variants](#variants-one-value-stored-several-ways). |
| `translate` | `None` | Store the field once per language. See [Languages](languages.md). |
| `per` | `None` | Store the field once per customer group, warehouse or other key. See [Customer data](customer-data.md#values-per-customer-group-or-warehouse). |

## Text fields

```python
import python_sift as sift

title = sift.TextField(boost=3, autocomplete=True, language="nl")
```

| Option | Default | Meaning |
|---|---|---|
| `boost` | `1.0` | How much a match in this field counts, relative to other fields |
| `autocomplete` | `False` | Search-as-you-type queries read this field. See [Autocomplete](autocomplete.md). |
| `language` | the backend's | The language to analyse the text in. Depending on the engine, it controls word splitting, stemming (so "katten" finds "kat") and stopwords. |
| `analyzer` | `None` | A custom analyzer. Rebuild after adding or changing one. |

Languages are two-letter codes. sift supports `ar`, `da`, `de`, `en`, `es`, `fi`, `fr`, `hu`, `it`, `nl`, `no`, `pt`, `ro`, `ru`, `sv` and `tr`, which are listed in `python_sift.text.languages.LANGUAGES`. Changing a field's language requires a rebuild.

Each engine applies `language` in its own way:

| Backend | Per-field language |
|---|---|
| Elasticsearch, OpenSearch | The language's built-in analyzer |
| Solr | The configset's `text_<language>` field type. These field types don't use sift's managed synonyms and stopwords. |
| Typesense | `locale` and `stem` |
| PostgreSQL | The language's text search configuration, per field |
| Meilisearch | Tokenization only, through `localizedAttributes`. Meilisearch doesn't stem. |
| SQLite, memory | sift uses Snowball to match word forms in the field's language |

### Analyzers

An analyzer turns text into the words that are searched. It splits the text, and can lowercase it, remove accents and stem words. Each text field can have its own analyzer:

```python
import python_sift as sift
from python_sift.text.analysis import PRESETS

title_typed = sift.TextField(analyzer=PRESETS["search_as_you_type"])
```

The presets are `standard`, `names`, `language`, `search_as_you_type` and `exact_insensitive`. You can also build your own `python_sift.text.analysis.Analyzer`. To see the words an analyzer produces at each step, call `backend.explain(analyzer, text)`.

Elasticsearch, OpenSearch and Solr run the recipe themselves. On the other backends sift runs it in Python. Word boundaries, stopword lists and stems can differ between engines. The `prefixes` step runs only when indexing, so searching for "lamp" doesn't also search for "la".

On Meilisearch and Typesense, sift stores tokens separately from the original text and finds them with a filter. This is simpler than on the other engines:

- Documents with all the words come before the matches in other fields. They have no order among themselves. If nothing has all the words, a search for any word also accepts documents with one of them.
- A filter knows which tokens a document has, not where they are. A phrase of several words raises `UnsupportedFeature`, and "40W" also finds a text with "40" and "W" apart.
- Each analyzed field matches separately, so all required words must be in that field.
- These matches have no highlights. `collapse()`, `Fuzzy` and search box syntax use the engine's own analysis of the original text.

### Match inside words

For compound words, store pieces of each word on a variant. This lets "kast" find "boekenkast" and "fiets" find "bakfiets". The original field can still give whole words more weight.

```python
from python_sift.text.analysis import Analyzer, Step


class ProductIndex(sift.Index):
    name = sift.TextField(boost=3)
    parts = sift.TextField(
        variant_of="name",
        analyzer=Analyzer("inside", filters=(Step("lowercase"), Step("infixes"))),
    )
```

`infixes` stores every substring from 3 to 8 characters long and keeps the original word. It doesn't split the search text into substrings. Set the range with `Step("infixes", {"min": 4, "max": 10})` (1 to 32). Use a separate variant for `prefixes`.

This is off by default. A ten-letter word adds 33 pieces at the default sizes, increasing indexing time and storage. Prefer short fields, and rebuild after changing the recipe. Elasticsearch, OpenSearch and Solr use native n-gram filters. Other backends generate the pieces in Python.

## Keyword fields

A keyword field matches whole values exactly, so "Copper Kettle" doesn't match "copper kettle". A normalizer makes matching ignore differences in case, accents or spacing:

```python
import python_sift as sift

brand_exact = sift.KeywordField(
    variant_of="brand",
    filterable=True,
    sortable=True,
    normalizer=sift.Normalizer("lowercase", "asciifolding"),
)
```

The named steps are `lowercase`, `asciifolding`, `trim` and `collapse_spaces`. `sift.Remove(characters)` is a step that leaves out each of the characters you give it. It suits codes that people type with or without their separators:

```python
import python_sift as sift

reference_match = sift.KeywordField(
    variant_of="reference",
    searchable=True,
    normalizer=sift.Normalizer("lowercase", sift.Remove(" -/.")),
)
```

With this normalizer, "AB-12/3", "ab 12 3" and "AB123" are all stored and compared as "ab123". The steps run in the order you give them.

Values are normalized in Python when they are indexed, and so is every value a search compares them with, on every backend. That includes filters, selected facet values and text searches that read the field.

Facets show the normalized values. For that reason, normalize a variant that is used for matching and sorting, and leave the field that people see as it is.

### Keyword fields in text searches

A searchable keyword field matches the whole text someone types, after the field's normalizer, not its single words. In a [search profile](relevance.md#search-profiles), `Matching.WORDS` matches the exact value, and `Matching.PREFIX` also matches values that start with the text. An equal value ranks above one that only starts with the text. `prefix_last=True` doesn't change how a keyword field matches: with `WORDS`, it matches complete values only.

On Meilisearch and Typesense, a search for the exact value runs beside the text search, and what it finds comes first. A value that only starts with the text comes after the documents that contain all the words in a field with an analyzer, and before the other text matches. This takes one extra request, however many documents match. With `collapse()`, these engines read keyword fields as words. Run setup on existing Meilisearch indexes to make searchable keywords filterable. See [Searching codes](../django/searching-codes.md) for a full example.

## Variants: one value stored several ways

A variant has no value of its own. It stores another field's value in a different way, for a different kind of search:

```python
import python_sift as sift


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

In this example, `title` is searched by whole words and `title_typed` as you type. `title_sorted` sorts from A to Z, ignoring case and accents.

Elasticsearch, OpenSearch and Solr store text variants as sub-fields in the engine, so each document carries the title only once. On other backends, sift copies the value when indexing. A [search profile](relevance.md#search-profiles) decides which searches read which variant.

### Matching by sound

People often know how a name sounds, but not how it's spelled. A `PhoneticField` is a variant that stores how the words of another field sound. Its `sounds_like()` finds "John Smith" when someone types "Jon Smyth":

```python
import python_sift as sift


class PersonIndex(sift.Index):
    name = sift.TextField()
    name_sounds = sift.PhoneticField(variant_of="name")

    class Meta:
        name = "people"


PersonIndex.search().filter(PersonIndex.name_sounds.sounds_like("Jon Smyth"))
```

Every typed word must sound like a word in the field, in any order. With `sounds_like(text, operator=sift.Operator.OR)`, one word is enough. Text without words matches nothing. The field that `variant_of` names can hold one value or a list. For a list, the words may come from different values. For a [translated](languages.md) field, the search compares the sounds of its own language only.

`sounds_like()` is a filter, so it works in `filter()` and `exclude()`, and combines with other filters. It doesn't rank results or highlight words, and a plain text search doesn't read the field. To rank results, add a text query or an order. A text query also narrows the results to documents that match it.

sift turns words into keys in Python, both when indexing and when searching. That's why it works the same on every backend, without engine plugins. The rules are based on Metaphone and follow English pronunciation. Case and accents don't matter. Names from other languages in Latin script work too, but less precisely. Words in other scripts, and words with digits, match only as they are spelled, ignoring case.

Matching by sound finds more than people mean, especially for short words: "Lee", "Leigh" and "Lou" share a key. Offer it as a separate option, or use it when a normal search finds nothing.

Adding a `PhoneticField` to an existing index needs a rebuild. Its values are keys such as `SM0`, so don't show them to people.

## Fields added without code

Different sites filter on different attributes. One shop needs colour and size, another needs wattage. With `sift.Attributes`, you declare once where such values come from. Which keys become fields is then configuration:

```python
import python_sift as sift


class ProductIndex(sift.Index):
    name = sift.TextField()
    specs = sift.Attributes("specs")  # a key or attribute holding a mapping
    values = sift.Attributes(
        lambda product: {value["code"]: value["value"] for value in product["values"]}
    )

    class Meta:
        name = "products"
```

A source returns a mapping of keys to values for each object. Use a list for a key with several values.

`python_sift.configuration.use(provider)` sets where the configuration comes from. `provider(index)` returns an `IndexSettings` with field overrides (`FieldSettings`) and added fields (`AddedField`), or `None` to leave the index as the code declares it:

```python
from python_sift import configuration
from python_sift.configuration import AddedField, FieldSettings, IndexSettings

colour = AddedField(
    "color", "keyword", source="specs", key="color", filterable=True, facetable=True
)
configuration.use(
    lambda index: (
        IndexSettings(added=(colour,), fields={"name": FieldSettings(boost=2)})
        if index is ProductIndex
        else None
    )
)
```

An `AddedField` names its type (`"text"`, `"keyword"`, `"integer"`, `"float"`, `"decimal"`, `"boolean"`, `"date"` or `"datetime"`), the attribute source and the key to read, and the same flags as a field. A `FieldSettings` overrides the flags, boost, language, label, analyzer or engine options of a field from code. Values left as `None` keep what the code says.

The attributes themselves aren't stored. The fields added from them are, and their values are converted to the field's type, so `"40"` becomes `40`. A value that can't be converted is left out of that document. Added fields are stored, so adding one needs a rebuild. Changes to boosts and labels apply at once.

Added fields have no class attribute, so you refer to them by name:

```python
ProductIndex.search().filter(color="red").facet(ProductIndex.field("color").terms())
```

In Django, admins add fields and override flags, boosts and analyzers in the search console. See [Search console](../django/search-console.md#fields).

## See also

- [Object and nested fields](nested-fields.md)
- [Field types reference](../reference/field-types.md)
