---
title: Field types
description: Every field type, its options, and the operations it offers.
---

All fields take the [common options](#common-options). The type decides which operations a field offers; the flags decide which of them you may use.

## Operations per type

| Field | Value | Filters | Facets | Sort |
|---|---|---|---|---|
| `TextField` | `str` | none (use a `KeywordField` variant) | none | none |
| `KeywordField` | `str` | `==`, `!=`, `any_of()`, `startswith()`, `exists()` | `terms()` | `asc()`, `desc()` |
| `IntegerField`, `FloatField`, `DecimalField` | `int`, `float`, `Decimal` | `==`, `!=`, `<`, `<=`, `>`, `>=`, `range()`, `any_of()`, `exists()` | `terms()`, `ranges()`, `histogram(interval=)`, `stats()` | `asc()`, `desc()` |
| `DateField`, `DateTimeField` | `date`, `datetime` | as numbers | `terms()`, `ranges()`, `histogram(interval=CalendarInterval.X)`, `stats()` | `asc()`, `desc()` |
| `BooleanField` | `bool` | `==`, `!=`, `any_of()`, `exists()` | `terms()` | `asc()`, `desc()` |
| `GeoPointField` | `sift.GeoPoint(lat, lon)` | `within(point, km=)`, `within_box()`, `within_polygon()`, `exists()` | none | `by_distance(point)` |
| `VectorField` | `tuple[float, ...]` | `exists()` | none | none; search with `nearest()`, `nearest_text()` |
| `ListField(inner)` | `list` | the inner type's; matches when any element does | `terms()` | `min()`, `max()` on numbers and dates |
| `ObjectField(Object)` | an `Object` | through its sub-fields | through its sub-fields | through its sub-fields |
| `NestedField(Object)` | a list of `Object` | through its sub-fields, plus `match()` | through its sub-fields | sub-field `min()`, `max()` |

Every field has `.boosted(n)`, for weighting it in one query's `fields=`.

## Common options

All keyword-only:

| Option | Default | Meaning |
|---|---|---|
| `null` | `False` | Allow empty values; the type becomes `V \| None` |
| `searchable` | `False` (`True` for `TextField`) | Text queries |
| `filterable` | `False` | `filter()`, `exclude()`, `boost()` |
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
| `KeywordField` | `normalizer` | `None` | `sift.Normalizer("lowercase", "asciifolding", "trim", "collapse_spaces")` |
| `VectorField` | `dims` | from the embedder or model | Number of dimensions |
| | `similarity` | `Similarity.COSINE` | `COSINE`, `DOT_PRODUCT` or `L2` |
| | `embedder` | `None` | Embeds text in Python |
| | `embed_from` | `()` | Fields whose text is embedded |
| `ListField` | `inner` | | The element field, positional: `ListField(sift.KeywordField())` |
| `ObjectField`, `NestedField` | the `Object` class | | Positional: `NestedField(Variant)` |

## How engines store each type

| Field | Elasticsearch, OpenSearch | Solr | Meilisearch, Typesense | PostgreSQL, SQLite |
|---|---|---|---|---|
| `TextField` | `text`, or `search_as_you_type` with `autocomplete=True` | `sift_text` | searchable attribute / `string` field | Full-text index (`tsvector`, FTS5) |
| `KeywordField` | `keyword` | `string` | attribute / `string` | JSON |
| `IntegerField` | `long` | `plong` | number | JSON, cast for ranges and sorting |
| `FloatField`, `DecimalField` | `double` | `pdouble`; exact decimal kept in the stored source | number; dates and decimals also as hidden numeric fields | JSON |
| `DateField`, `DateTimeField` | `date` | `pdate` | hidden numeric field | JSON |
| `BooleanField` | `boolean` | `boolean` | boolean | JSON |
| `GeoPointField` | `geo_point` | `location` | `_geo` (Meilisearch: one per document) / geopoint | JSON; distance computed in SQL |
| `VectorField` | `dense_vector` / `knn_vector` | `DenseVectorField` | embedder / `float[]` | `pgvector` / scored in Python |

Decimals are stored as doubles in engines that filter and sort them, so very precise decimals filter with double precision.

## Datetimes

Use aware datetimes. They're stored in UTC. Naive datetimes are stored as given, and engines that need a zone read them as UTC.

## Next

- [Fields and flags](../guides/fields.md)
- [Object and nested fields](../guides/nested-fields.md)
- [Search API](search-api.md)
