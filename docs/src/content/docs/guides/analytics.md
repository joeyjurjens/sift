---
title: Analytics and conversions
description: See what visitors search for, what finds nothing, what they click, and which searches lead to a sale or booking.
---

Turn analytics on in your settings:

```python
SEARCH_ANALYTICS = {"enabled": True}
```

Each index's **Insights** page in the [search console](search-console.md) then shows, over the last 7, 30 or 90 days against the period before:

- searches, distinct searches, the share that found nothing, and click-through;
- searches per day;
- **searches that found nothing**, most frequent first. Each is searched again when you open the page, so you see whether it finds results now, and which rules already apply to it. **Try it** opens it in the search preview; **Add synonyms** starts a synonym rule;
- **most searched**, with each search's trend, click-through and where its clicked results were. Low click-through, or clicks far down, means the best results aren't on top;
- **what people search next**: pairs like "couch", then "sofa", each a click away from a synonym rule.

Analytics is off by default, because it writes to the database on each search and search text can be personal.

## What's recorded

- First pages of text searches from the search, JSON and DRF views. Paging through results counts as one search. Autocomplete keystrokes don't count.
- On a live page with [sift.js](sift-js.md), searches made while typing ("cop", "copp") aren't counted. sift.js reports the search once it stays put.
- Queries are lowercased with punctuation removed. Nothing about the visitor is kept.
- Per query: its totals, and a row per day it was searched.

## Clicks

Mark each result link on a page that runs `searchForm()`:

```jinja
{% for hit in hits %}
  <a href="{{ hit.doc.url }}" data-sift-hit="{{ hit.id }}" data-sift-position="{{ forloop.counter }}">
    {{ hit.doc.title }}
  </a>
{% endfor %}
```

A click sends a beacon to the search view itself; there's no URL to add. Only searches already counted get clicks, so made-up requests add nothing. `SEARCH_THROTTLE["click"]` limits beacons.

## Conversions: what searches lead to

A click on a marked result is also remembered in the visitor's session: the search, the result and the time. Django's sessions are needed. When the visitor later buys, books or signs up, record it:

```python
from django_sift.analytics import conversions


def checkout_complete(request, order):
    for line in order.lines.all():
        conversions.record(request, line.product, "purchase", value=line.total)
```

- The kind is yours to name: `"purchase"`, `"booking"`, `"signup"`.
- Each counts once per click, for the latest search that led to that object, within `attribution_hours` (24) of the click.
- A model instance matches every index fed by its model. For other indexes, pass a document id and `index=`.

A button on the result itself, such as "Add to cart", counts at once:

```jinja
<button data-sift-convert="add_to_cart">Add to cart</button>
```

Beacons may only send the kinds in `beacon_kinds` (`["add_to_cart"]`), so a forged request can't report purchases.

Insights shows the conversion rate, what each search led to, and searches made often that convert at under half the usual rate.

## Settings

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `False` | Record searches |
| `retention_days` | `90` | `sift prune` removes queries not searched for this long |
| `suggest_min_searches` | `5` | How often a search must be made before autocomplete suggests it to others |
| `attribution_hours` | `24` | How long after a click a conversion still counts for the search |
| `beacon_kinds` | `["add_to_cart"]` | The conversion kinds a `data-sift-convert` button may report |

## Retention

`python manage.py sift prune` removes queries not searched for `retention_days`, and days older than that. Run it daily, from cron or as the `prune_search_queries` task.

## Next

- [Search console](search-console.md)
- [Autocomplete and suggestions](autocomplete.md#suggested-searches)
- [Relevance](relevance.md)
