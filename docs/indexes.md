# Defining indexes

An index describes **what** gets indexed and **what each field is used for**, independent of any engine. Backends build their storage from it: PostgreSQL expression indexes, an Elasticsearch mapping, Meilisearch settings, a Typesense schema.

An index is its own class, separate from your model: one model can feed several indexes, and an index can be fed by something that isn't a model at all.

- [Two kinds of index](#two-kinds-of-index)
- [Fields](#fields)
- [What a field is used for: flags](#what-a-field-is-used-for-flags)
- [Field options](#field-options)
- [Computing values: `prepare_<field>`](#computing-values-prepare_field)
- [Document ids](#document-ids)
- [Meta options](#meta-options)
- [Registering indexes](#registering-indexes)
- [Reusable apps and overriding indexes](#reusable-apps-and-overriding-indexes)

## Two kinds of index

**`sift.Index`** (py-sift) gets its documents from you: dicts or objects with attributes named like the fields.

```python
import sift


class PlaceIndex(sift.Index):
    title = sift.TextField(boost=3)
    kind = sift.KeywordField(filterable=True, facetable=True)
    price = sift.IntegerField(filterable=True, sortable=True)

    class Meta:
        name = "places"

    @classmethod
    def get_documents(cls):
        """What a full rebuild indexes."""
        return fetch_places()
```

**`sift.ModelIndex`** (django-sift) gets them from a Django model: it reads `Meta.model` and `get_queryset()`, loads model instances for results, and stays in sync on save and delete. See [Model indexes](django/models.md). Everything else on this page applies to both.

## Fields

| Field | Value type | Operations it offers |
|---|---|---|
| `TextField(boost=1.0, autocomplete=False)` | `str` | Full-text matching; searchable by default. `autocomplete=True` makes it the default for [autocomplete](searching.md#text). Not filterable: use a `KeywordField` for exact values. |
| `KeywordField` | `str` | `==`, `!=`, `.any_of([...])`, `.startswith()`, `.terms()` facet, `.asc()`/`.desc()` |
| `IntegerField`, `FloatField`, `DecimalField` | `int`, `float`, `Decimal` | the above plus `<`, `<=`, `>`, `>=`, `.range(lo, hi)`, `.histogram(interval=)`, `.ranges([...])`, `.stats()` |
| `DateField`, `DateTimeField` | `date`, `datetime` | comparisons, `.range()`, `.histogram(interval=CalendarInterval.MONTH)`, `.ranges()`, `.stats()` |
| `BooleanField` | `bool` | `==`, `!=`, `.terms()` |
| `GeoPointField` | `GeoPoint(lat, lon)` | `.within(point, km=)`, `.within_box(top_left, bottom_right)`, `.within_polygon([...])`, `.by_distance(point)` sort |
| `VectorField(dims=, similarity=)` | `tuple[float, ...]` | `.nearest(vector, k=)`; see [vectors](vectors.md) |
| `ListField(inner)` | `list[...]` | the inner field's filters, matching when *any* element matches. Never null: a missing value becomes `[]`. |

Every field has `.boosted(n)`, for weighting it in one query; see [Searching](searching.md#text). Filterable fields have `.exists()`.

Fields only offer the operations that make sense for them, so the type checker rejects `ArticleIndex.title > 3` or `ArticleIndex.category.histogram(...)` before anything runs.

**Datetimes:** aware datetimes are stored in UTC. Naive ones are stored as given, and the engines that need a zone take them as UTC, so use aware datetimes (Django's `USE_TZ = True`).

## Object and nested fields

For structured values, declare their fields on a `sift.Object` and attach it with `ObjectField` (one value) or `NestedField` (a list of values):

```python
class Author(sift.Object):
    name = sift.KeywordField(filterable=True, sortable=True)
    country = sift.KeywordField(filterable=True, facetable=True)
    bio = sift.TextField(null=True)


class Variant(sift.Object):
    color = sift.KeywordField(filterable=True, facetable=True)
    size = sift.KeywordField(filterable=True, facetable=True)
    stock = sift.IntegerField(filterable=True, sortable=True)


class ProductIndex(sift.Index):
    title = sift.TextField()
    author = sift.ObjectField(Author, null=True)
    variants = sift.NestedField(Variant)
```

**Sub-fields are fields of the index**, named by their path: `ProductIndex.author.country` is the field `author.country`. They're searched, filtered, faceted and sorted like any other field, on every backend, and keep their types: `ProductIndex.variants.stock > 0` type-checks, `ProductIndex.author.nmae` doesn't.

- **A nested field's sub-fields hold every element's values**, like a `ListField`: `ProductIndex.variants.color == "red"` finds products with any red variant, and the `variants.color` facet counts products per color.
- **Sorting by the smallest or largest value:** a sortable number or date on a nested field's `Object` also stores each document's smallest and largest value, `min()` and `max()`, to sort and filter by. `.order_by(ProductIndex.variants.stock.max().desc())` puts the product with the most stock in one variant first, and `ProductIndex.variants.stock.min() > 0` finds products with every variant in stock. They are typed as the sub-field (`IntegerField` here) and work on every backend. Adding `sortable=True` later needs a rebuild to fill them.
- **One element matching several conditions:** `ProductIndex.variants.match(...)`. Two filters, `color == "red"` and `size == "M"`, also match a product with a red small variant and a blue medium one; `match()` needs one variant that is both:

  ```python
  variants = ProductIndex.variants
  .filter(variants.match((variants.color == "red") & (variants.size == "M")))
  .filter(variants.match((variants.color == "blue") & (variants.stock > 0)))
  ```

  It takes filters on that field's own sub-fields, combined with `&`, `|` and `~`. Support differs per backend: see [below](#how-backends-store-them).
- **Which element matched:** with a `match()` filter, `hit.matched["variants"]` lists the matching variants, as the same `Variant` objects `hit.doc.variants` holds, so a result can show the red M variant's image and price. `hit.matched_positions["variants"]` has their positions, and `hit.to_json()` includes them as `"matched": {"variants": [0]}`. sift checks the conditions on the hit's own elements, alike on every backend. Only a `match()` every hit meets counts: one at the top of the filters or inside an `&`, not under `|` or `~`.
- **Facets that pick within one element:** a shop's color and size facets should find a red M variant, not a red S next to a blue M. `.pick_within(ProductIndex.variants)` makes the selections on that field's facets one `match()`, and counts each of its facets on the elements that fit the other facets' selections: with "M" ticked, the color facet counts products with an M variant of that color.

  ```python
  ProductIndex.search("shirt").pick_within(ProductIndex.variants).facet(
      ProductIndex.variants.color.terms(multi=True).select("red"),
      ProductIndex.variants.size.terms(multi=True).select("M"),
  )
  ```

  Search forms and `sift.params` do this by default where they have facets on two or more of a nested field's sub-fields: that's what a shopper ticking "red" and "M" means. Where the elements aren't one thing to pick (the rooms of a house, with a sea view from one and a balcony on another), `Meta.pick_within = []` lets each facet stand on its own, or list the nested fields that pick. In the console, a search page with such facets has a "Facets on one element" choice per nested field, previewed before saving. Each grouped facet with a selection costs one extra request; its counts are exact over the first 1,000 products it finds (fewer where a backend pages less).
- **On documents**, `hit.doc.author` is an `Author` (or `None`) and `hit.doc.variants` a list of `Variant`, with typed attributes: `hit.doc.author.name`. In JSON (`hit.to_json()`), objects are nested: `{"author": {"name": ...}, "variants": [{...}]}`. `to_json(["author.name"])` picks one sub-field.
- **Values** come from the attribute with the field's name (`obj.author`) or from `source=`; each sub-field reads from the object by its own name or `source`. A callable at the end of a path is called, so `NestedField(Variant, source="variants.all")` reads a Django related manager. `prepare_author(self, obj)` can return the value instead (a dict or any object).
- **Missing values:** a missing object needs `ObjectField(..., null=True)`, which leaves its sub-fields empty. A missing nested value becomes `[]`. Inside, sub-fields follow their own `null`.
- **Limits:** objects contain plain fields (no objects within objects), and sub-field names can't be used as `prepare_<field>` hooks; prepare the whole object instead.

### Periods: availability and date spans

`sift.Period` is a ready `Object` with a `start` and an `end` date, both inclusive, for when a cottage is free, an event runs or an offer holds. Its questions are filters:

```python
class ListingIndex(sift.Index):
    title = sift.TextField()
    available = sift.NestedField(sift.Period)


stay = ListingIndex.available.covers(dt.date(2027, 7, 1), dt.date(2027, 7, 14))
ListingIndex.search("sea view").filter(stay)
```

- `covers(start, end)`: one period holds every day of it, a stay. Two periods with a gap don't add up, and `hit.matched["available"]` names the one that does. For nights, pass the last night (the day before departure).
- `overlaps(start, end)`: a period with a day in it, an exhibition open some day of a visit.
- `within(start, end)`: a period inside it, a course that starts and ends this summer.

As a `NestedField`, a document has any number of periods, and each question is one `match()` (so it needs a backend that filters within one element; [below](#how-backends-store-them)). As an `ObjectField` it is one span and works everywhere. Subclass it for more per period (a price per night) or for times (`start = sift.DateTimeField(filterable=True, sortable=True)`). `available.start.min()` sorts by the earliest. Forms take it with `PeriodField` (Django) or `sift.params.PeriodFilter`.

### How backends store them

| Backend | Objects | Nested sub-fields | `match()` |
|---|---|---|---|
| Elasticsearch, OpenSearch | `object` mapping | `nested` mapping with `include_in_root`, so plain filters and facets work without `match()` | ✓ `nested` query |
| Meilisearch | nested attributes | the elements, flattened by Meilisearch | unsupported: Meilisearch can't filter within one array element |
| Typesense | dotted fields | flat lists, plus the elements as an `object[]` field (collections get `enable_nested_fields`) | ✓ `field.{...}` filters; negation inside `match()`, and excluding a `match()`, are unsupported |
| Solr | flat fields (`author__name`) | flat lists, plus a child document per element | ✓ block join |
| PostgreSQL, SQLite | JSON keys | JSON arrays | ✓ `EXISTS` over the elements |
| Memory | ✓ | ✓ | ✓ |

Turning a field into a `NestedField` on an existing Elasticsearch index, or adding the first one to a Typesense collection, needs a rebuild (`sift rebuild` in Django). sift reports it rather than mapping it wrongly.

## What a field is used for: flags

You declare what each field is used for, and both sift and the backends rely on it:

| Flag | Allows | What backends do with it |
|---|---|---|
| `searchable=True` (default for `TextField`) | text queries | Included in the full-text index: the PostgreSQL `tsvector`, the SQLite FTS5 table, the Meilisearch `searchableAttributes`, Typesense's `query_by`. |
| `filterable=True` | `filter()`, `exclude()`, `boost()` | PostgreSQL: expression indexes for ranges. Meilisearch `filterableAttributes`; indexed fields in Typesense. |
| `facetable=True` | `facet()`, `collapse()` | Meilisearch filterable; Typesense `facet: true`. |
| `sortable=True` | `order_by()`, `boost()` | PostgreSQL: expression indexes for sorting. Meilisearch `sortableAttributes`; Typesense `sort: true` for strings. |

Using a field for something it isn't declared for fails at once, with a hint:

```
FieldError: 'category' is not sortable on blog.article; declare it with sortable=True.
```

Declare only what you use: each flag costs index space, and on Meilisearch and Typesense, write time too. Changing flags later is fine. Run `backend.setup(index)` (with Django, `manage.py sift setup`) to apply them; where an engine can't change a field in place, `setup` tells you to rebuild.

## Labels and languages

```python
title = sift.TextField(label="Headline", language="nl")
```

- **`label`** names a field for people: facet headings, generated forms, the admin. Without one, the name is made readable (`in_stock` → "In stock").
- **`language`** (`"en"`, `"nl"`, `"de"`, … see `sift.text.languages`) analyses a text field in that language: stemming and stopwords, so "fietsen" finds "fiets". Changing it needs a rebuild.
- **`analyzer`** sets the whole analysis recipe, on engines with custom analysis (Elasticsearch, OpenSearch, Solr): `TextField(analyzer=sift.text.analysis.PRESETS["search_as_you_type"])`, or your own `sift.text.analysis.Analyzer(name, tokenizer=Step(...), filters=(Step(...), ...))`. Its steps are explained in `sift.text.analysis`, and `backend.explain(analyzer, text)` shows the tokens after each step. Django's admin edits them under [Analyzers](django/admin.md#analyzers).

| Backend | Per-field language |
|---|---|
| Elasticsearch, OpenSearch | the language's built-in analyzer, unless `options` name another |
| Solr | the configset's `text_<language>` type (these don't use sift's managed synonyms and stopwords) |
| Typesense | `locale` and `stem` |
| Meilisearch | `localizedAttributes`: tokenization per language. Meilisearch doesn't stem |
| PostgreSQL | one language per backend, its `config`: per-field languages would need each query parsed per language |
| SQLite, memory | not available |

## Value groups

`sift.configuration` can group a keyword field's values into fewer facet values, stored with the documents in a `<field>_grouped` field (see `sift.schema.grouping`):

```python
from sift.configuration import IndexSettings
from sift.schema.grouping import Grouping, ValueGroup

colours = Grouping(
    (
        ValueGroup(
            "Blue", values=("navy",), contains=("blue", "marine"), swatch="#2563eb"
        ),
        ValueGroup("Red", contains=("red", "burgundy")),
    )
)
sift.configuration.use(
    lambda index: (
        IndexSettings(groupings={"color": colours}) if index is ProductIndex else None
    )
)

ProductIndex.search().facet(
    ProductIndex.field("color_grouped").terms(multi=True).select("Blue")
)
```

A value goes to the group listing it exactly, else to the first containing one of its words as a whole word (ignoring case and spacing); values in no group stay as they are. Groups change what's stored, so they need a rebuild. Django's admin edits them per field, with every value, its count and its group in view: see [value groups](django/admin.md#value-groups).

## Attributes: fields added without code

Sites differ in what they filter on: one shop needs color and size, another wattage. An index declares where such values come from, once; which of them become fields is configuration, e.g. [in the admin](django/admin.md#managing-fields):

```python
class ProductIndex(sift.ModelIndex):
    specs = sift.Attributes("specs")  # a JSON field or any mapping attribute
    values = sift.Attributes(  # or anything a function returns
        lambda product: {v.attribute.code: v.value for v in product.values.all()}
    )
```

A source gives a mapping of keys to values per object, with lists for several values. Attributes aren't stored themselves; fields added from them are, with their values converted to the field's type ("40" becomes 40). A value that doesn't fit is left out of that document instead of failing it.

**Configuration without Django.** `sift.configuration.use(provider)` sets where configuration comes from: `provider(index)` returns `IndexSettings` with `FieldSettings` (overrides per field) and `AddedField`s. `Index.get_fields()` and everything built on it then use the configured fields. django-sift's admin is such a provider.

**Using added fields in code.** They have no class attribute, so they're reached by name: `ProductIndex.field("color").terms()`, `.filter(color="red")`, `hit.doc.color`.

## Field options

| Option | Meaning |
|---|---|
| `null=True` | The field may be missing; its type becomes `V \| None`. Fields are non-null by default, and indexing a `None` into a non-null field raises, so the types can be trusted. |
| `source="author.name"` | A dotted attribute path to read the value from (callables are called). Default: the field's own name. |
| `description="..."` | Documents the field in the admin. |
| `options={"elasticsearch": {...}}` | Engine-specific settings, keyed by backend family. They never leak into the common API. |

Which engines read `options`:

| Key | Merged into | Example |
|---|---|---|
| `"elasticsearch"` | the field's mapping | `{"analyzer": "dutch"}`, `{"similarity": "boolean"}`, `{"copy_to": "all_text"}` |
| `"opensearch"` | the field's mapping | same as above |
| `"typesense"` | the field's schema entry | `{"locale": "nl"}`, `{"stem": True}`, `{"infix": True}` |

PostgreSQL, SQLite and Meilisearch have no per-field engine settings. Their text analysis is configured per backend or per index; see their [backend pages](backends/README.md).

## Computing values: `prepare_<field>`

A `prepare_<field>(self, obj)` method computes a field's value instead of reading an attribute:

```python
class ArticleIndex(sift.Index):
    title = sift.TextField()
    reading_minutes = sift.IntegerField(filterable=True)

    def prepare_reading_minutes(self, obj):
        return max(1, len(obj["body"].split()) // 200)
```

Prepare methods run in field order, on the document being built, so a method can use fields prepared before it (`self.title`).

## Document ids

Every document has a string id:

- `sift.Index` reads `obj["id"]` or `obj.id`.
- `ModelIndex` uses the model's primary key (see [Model indexes](django/models.md)).

Override `get_document_id(cls, obj)` for anything else. Meilisearch only accepts ids made of `a-z A-Z 0-9 - _`.

## Meta options

| Option | Meaning | Default |
|---|---|---|
| `name` | The index's name; backends name their storage after it | required (model indexes default to the model label) |
| `description` | Shown in the admin and `manage.py sift status` | `""` |
| `backends` | Aliases this index lives on. Writes go to all of them; searches use the first unless you call `.using(alias)`. | `("default",)` |

`class BaseIndex(sift.Index, abstract=True)` declares a base class with shared fields that can't be registered itself. Model indexes add `model` and `related`; see [Model indexes](django/models.md#meta-options-for-model-indexes).

## Registering indexes

Registering puts an index in `sift.registry`. That's what the admin, `manage.py sift`, automatic syncing and admin-managed synonyms use to find indexes.

Registering is optional for searching and for `sift.indexing`, which work on any index class. Tools that iterate `sift.registry` only see registered ones. With Django, register in your app's `sift.py` ([Model indexes](django/models.md#registering)).

## Reusable apps and overriding indexes

A reusable app can ship an index, and a project can customise it by subclassing it and swapping it in. The subclass keeps the original name, so it uses the same storage:

```python
from shop.sift import ProductIndex


class MyProductIndex(ProductIndex):
    brand = sift.KeywordField(filterable=True, facetable=True)


sift.registry.replace(MyProductIndex)
```

Plain `register()` refuses to overwrite an existing name, so two apps can't claim the same index by accident.
