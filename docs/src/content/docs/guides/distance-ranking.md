---
title: Distance ranking
description: Promote nearby matches while keeping text relevance and places without coordinates.
---

Use `boost_distance()` when a nearby result is preferable, but a better text match farther away should still have a chance to rank first.

```python
import python_sift as sift


class VenueIndex(sift.Index):
    title = sift.TextField()
    location = sift.GeoPointField(filterable=True, null=True)

    class Meta:
        name = "venues"


visitor = sift.GeoPoint(52.37, 4.89)
search = VenueIndex.search("jazz")
results = search.boost_distance(
    VenueIndex.location, visitor, half_life_km=5, weight=2
).execute()
```

Give a single `GeoPointField` declared with `filterable=True` and a `GeoPoint(latitude, longitude)` in degrees. `half_life_km` and `weight` must be positive and finite. The default weight is 1 and the maximum is 1,000.

## Choosing the strength and reach

`weight` is the extra lift at the origin. Every `half_life_km` kilometres halves **the lift**, not the whole score. For the search above:

| Distance from the visitor | Score multiplier |
|---|---|
| At the visitor | 3 |
| 5 km | 2 |
| 10 km | 1.5 |
| No location | 1 |

The lift is `weight × 0.5 ** (distance_km / half_life_km)`, using great-circle distance rather than travel distance. It adds to the lifts from [`boost()`](relevance.md#ranking-boosts) and other distance boosts. A matching [`boost_if()`](conditional-ranking.md) then multiplies the score.

Without a text query each document starts at 1. Pinned documents keep their places. `only()` can leave the location off the returned hits without changing the order.

## When to filter or sort instead

To leave out places farther than 20 km, including places without a location, use a filter. To show the nearest first regardless of relevance, sort by distance:

```python
within_reach = search.filter(VenueIndex.location.within(visitor, km=20))
nearest_first = search.order_by(VenueIndex.location.by_distance(visitor))
```

## Per backend

PostgreSQL, SQLite, Solr, Elasticsearch and OpenSearch compute the lift during the search. Engines can round coordinates and distances differently, so very close scores can tie or change order.

The memory backend uses the haversine formula on the stored points.

Typesense takes one `boost_distance()` or `boost()` per search. It orders the hits that match equally well by distance, nearest first, so `weight` and `half_life_km` have no effect there, and a nearby weak match never passes a distant strong one.

Meilisearch can't add to a score, so `boost_distance()` raises `UnsupportedFeature` there. Sort by distance instead.
