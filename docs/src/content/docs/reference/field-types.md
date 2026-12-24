---
title: Field types
description: Every field type, its options, and the operations it offers.
---

This page lists every field type with its options and operations. The type decides which operations a field offers. The flags decide which of those operations you may use. For an introduction, see [Fields and flags](../guides/fields.md).

## Operations per type

| Field | Value | Filters | Facets | Sort |
|---|---|---|---|---|
| `TextField` | `str` | None. Filter on a `KeywordField` variant instead. | none | none |
| `KeywordField` | `str` | `==`, `!=`, `any_of()`, `startswith()`, `exists()` | `terms()` | `asc()`, `desc()` |
| [`PhoneticField`](../guides/fields.md#matching-by-sound) | `list[str]` from `variant_of` | `sounds_like()` | none | none |
| `IntegerField`, `FloatField`, `DecimalField` | `int`, `float`, `Decimal` | `==`, `!=`, `<`, `<=`, `>`, `>=`, `range()`, `any_of()`, `exists()` | `terms()`, `ranges()`, `histogram(interval=)`, `stats()` | `asc()`, `desc()` |
| `DateField`, `DateTimeField` | `date`, `datetime` | as numbers | `terms()`, `ranges()`, `histogram(interval=CalendarInterval.X)`, `stats()` | `asc()`, `desc()` |
| `BooleanField` | `bool` | `==`, `!=`, `any_of()`, `exists()` | `terms()` | `asc()`, `desc()` |
| `GeoPointField` | `sift.GeoPoint(lat, lon)` | `within(point, km=)`, `within_box()`, `within_polygon()`, `exists()` | none | `by_distance(point)` |
| `VectorField` | `tuple[float, ...]` | `exists()` | none | none. Search with `nearest()` or `nearest_text()`. |
| [`PopularityField`](../django/popularity.md) | `float` from 0 to 1, read from what visitors click and buy | as numbers, with `filterable=True` | none | `asc()`, `desc()` |
| `ListField(inner)` | `list` | The inner type's. A filter matches when any element does. | `terms()` | `min()`, `max()` on numbers and dates |
| [`HierarchyField`](../guides/facets.md#hierarchical-facets) | `list[str]` of paths and their ancestors | `==`, `any_of()` | `hierarchy()`, `terms()` | none |
| `ObjectField(Object)` | an `Object` | through its sub-fields | through its sub-fields | through its sub-fields |
| `NestedField(Object)` | a list of `Object` | through its sub-fields, plus `match()` | through its sub-fields | sub-field `min()`, `max()` |

Every field also has `.boosted(n)`, which weights the field in a single query's `fields=`.

## Common options

Every field takes these options. They are all keyword-only.

| Option | Default | Meaning |
|---|---|---|
| `null` | `False` | Allow empty values. The type becomes `V \| None`. |
| `searchable` | `False` (`True` for `TextField`) | Text queries |
| `filterable` | `False` | `filter()`, `exclude()`, `boost()`, `boost_if()`, `boost_exact()`, `boost_distance()` |
| `facetable` | `False` | `facet()`, `collapse()` |
| `sortable` | `False` | `order_by()`, `boost()` |
| `source` | the field's name | Dotted attribute path to read |
| `label` | from the name | Name for people |
| `description` | `""` | Shown in the admin |
| `options` | `{}` | Engine settings per engine |
| `variant_of` | `None` | Store another field's value another way |
| `translate` | `None` | Per language: `None` follows the source, `True`, `False`, or `sift.Translate(...)` |
| `per` | `None` | Per dimension key: `None` follows the sources, a dimension name, or `False` |

## Type-specific options

| Field | Option | Default | Meaning |
|---|---|---|---|
| `TextField` | `boost` | `1.0` | Weight of a match in this field |
| | `autocomplete` | `False` | Read by `sift.Autocomplete` |
| | `language` | `None` | Language code for analysis |
| | `analyzer` | `None` | A `python_sift.text.analysis.Analyzer` (Elasticsearch, OpenSearch, Solr) |
| `KeywordField` | `normalizer` | `None` | How values are stored and compared, e.g. `sift.Normalizer("lowercase", sift.Remove(" -"))`. Steps: `lowercase`, `asciifolding`, `trim`, `collapse_spaces` and `sift.Remove(characters)`. |
| `VectorField` | `dims` | from the embedder or model | Number of dimensions |
| | `similarity` | `Similarity.COSINE` | `COSINE`, `DOT_PRODUCT` or `L2` |
| | `embedder` | `None` | Embeds text in Python |
| | `embed_from` | `()` | Fields whose text is embedded |
| `PopularityField` | `boost` | `0.5` | How much popularity counts in text searches, from 0 to 1000. A text search multiplies its score by `1 + boost × ln(1 + popularity)`, and 0 leaves searches alone. |
| | `filterable` | `False` | Allow filters on the value. The field is always sortable. |
| `ListField` | `inner` | | The element field. Positional, as in `ListField(sift.KeywordField())`. |
| `ObjectField`, `NestedField` | the `Object` class | | Positional, as in `NestedField(Variant)`. |

## How engines store each type

| Field | Elasticsearch, OpenSearch | Solr | Meilisearch, Typesense | PostgreSQL, SQLite |
|---|---|---|---|---|
| `TextField` | `text`, or `search_as_you_type` with `autocomplete=True` | `sift_text` | searchable attribute / `string` field | Full-text index (`tsvector`, FTS5) |
| `KeywordField` | `keyword` | `string` | attribute / `string` | JSON |
| `IntegerField` | `long` | `plong` | number | JSON, cast for ranges and sorting |
| `FloatField`, `DecimalField` | `double` | `pdouble`, with the exact decimal kept in the stored source | number; dates and decimals also as hidden numeric fields | JSON |
| `DateField`, `DateTimeField` | `date` | `pdate` | hidden numeric field | JSON |
| `BooleanField` | `boolean` | `boolean` | boolean | JSON |
| `GeoPointField` | `geo_point` | `location` | `_geo` (Meilisearch: one per document) / geopoint | JSON, with distance computed in SQL |
| `VectorField` | `dense_vector` / `knn_vector` | `DenseVectorField` | embedder / `float[]` | JSONB scored in SQL or `pgvector` / scored in Python |

Engines that filter and sort decimals store them as doubles. Very precise decimals are therefore filtered with double precision.

## Datetimes

Use timezone-aware datetimes, which are stored in UTC. Naive datetimes are stored as given, and every backend reads them as UTC, in documents and in filters. Filters compare datetimes as moments, so naive and aware values can be mixed.

## See also

- [Object and nested fields](../guides/nested-fields.md)
- [Search API](search-api.md)
