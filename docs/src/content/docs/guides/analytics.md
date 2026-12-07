---
title: Analytics and conversions
description: Record what visitors search for, which searches find nothing, what they click, and which searches lead to a sale or booking.
---

django-sift can record the searches made on your site and show them in the [search console](search-console.md). You can see what visitors search for, which searches find nothing, which results they click, and which searches lead to a purchase, booking or sign-up.

Analytics is off by default. It writes to the database on each search, and what people type can be personal, so turning it on is your decision.

## Turning it on

Add `SEARCH_ANALYTICS` to your settings:

```python
SEARCH_ANALYTICS = {"enabled": True}
```

The data is kept in django-sift's own tables, so run `python manage.py migrate` if you haven't yet.

## The Insights page

Each index has an **Insights** page in the search console. It covers the last 7, 30 or 90 days and compares them with the period before.

At the top it shows the number of searches, the number of distinct searches, the share that found nothing, and the click-through rate. Below that is a chart of searches per day.

The list of searches that found nothing has the most frequent first. Each one is run again when you open the page, so you can see whether it finds results now and which rules already apply to it. **Try it** opens the search in the search preview. **Add synonyms** starts a synonym rule for it.

The list of the most frequent searches shows each search's trend, click-through rate, and the positions of the results people clicked. A low click-through rate, or clicks far down the list, suggests the best results aren't at the top.

The page also lists what people search for next. A pair such as "couch" followed by "sofa" suggests a missing synonym, and you can add one in a click. These pairs come from pages that use [sift.js](sift-js.md), which sends the visitor's previous search along with the next one. The previous search is kept in the browser tab for ten minutes and never appears in the URL.

Viewing Insights needs the `django_sift.view_searchquery` permission. See [Permissions](search-console.md#permissions).

## What is recorded

Searches are recorded by `SearchView`, `SearchJsonView` and the DRF `SearchAPIView`. Only the first page of a text search counts, so paging through results is one search. Autocomplete requests aren't counted.

On a page that uses [sift.js](sift-js.md) for live search, the searches made while typing, such as "cop" and "copp", aren't counted. sift.js reports the search once the visitor stops typing.

Queries are stored lowercased and without punctuation. For each query, django-sift keeps its totals and a row for each day it was searched. Nothing about the visitor is stored.

## Clicks

To record clicks, the page must run sift.js's `searchForm()`. Mark each result with its id and its position on the page:

```jinja
{% for hit in hits %}
  <article data-sift-hit="{{ hit.id }}" data-sift-position="{{ forloop.counter }}">
    <a href="{{ hit.doc.url }}">{{ hit.doc.title }}</a>
  </article>
{% endfor %}
```

A click sends a beacon to the search view itself, so there's no URL to add. A click only counts for a search that was already recorded, which means made-up requests can't add rows. `SEARCH_THROTTLE["click"]` sets a [rate limit](security.md#rate-limiting) for beacons.

## Conversions

A conversion is something a visitor does after searching that matters to your site, such as buying, booking or signing up. django-sift credits each conversion to the search that led to it.

When a visitor clicks a marked result, the click is also remembered in their session: the search, the result and the time. This needs Django's sessions. When the visitor later converts, record it with `conversions.record()`:

```python
from django_sift.analytics import conversions


def checkout_complete(request, order):
    for line in order.lines.all():
        conversions.record(request, line.product, "purchase", value=line.total)
```

The second argument is the object the visitor converted on. A model instance matches every index fed by its model. For other indexes, pass the document id and `index=`, which is the index class or its name.

The kind is a name you choose, such as `"purchase"`, `"booking"` or `"signup"`. It may contain lowercase letters, digits, `_` and `-`, up to 40 characters.

`value` is optional. It's added up per search, so you can see the revenue a search led to.

A conversion counts for the latest search in which the visitor clicked that object. It must happen within `attribution_hours` of the click, 24 hours by default. Each kind counts once per click. The session keeps the visitor's 30 most recent clicks.

`record()` returns `True` when it credited a search. It returns `False` when analytics is off, when the visitor didn't come from a search, or when the click is too old.

### Conversions from the results page

Some conversions happen on the results page itself, such as an "Add to cart" button in a result. Mark the button with `data-sift-convert` inside the marked result, and sift.js reports it at once:

```jinja
<article data-sift-hit="{{ hit.id }}" data-sift-position="{{ forloop.counter }}">
  <a href="{{ hit.doc.url }}">{{ hit.doc.title }}</a>
  <button data-sift-convert="add_to_cart">Add to cart</button>
</article>
```

Anyone can send a beacon, so beacons may only report the kinds listed in `beacon_kinds`. By default that's only `"add_to_cart"`. To allow more:

```python
SEARCH_ANALYTICS = {
    "enabled": True,
    "beacon_kinds": ["add_to_cart", "save"],
}
```

Report purchases and other conversions you need to trust from your own code with `conversions.record()`.

Insights shows the conversion rate, what each search led to, and frequent searches that convert at less than half the usual rate.

## Retention

`python manage.py sift prune` removes queries that haven't been searched for in `retention_days`, along with daily rows, conversions and search pairs older than that. Run it daily from cron. If you use Django's tasks framework, you can enqueue the `django_sift.indexing.tasks.prune_search_queries` task instead.

## Settings

All keys of `SEARCH_ANALYTICS`:

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `False` | Record searches |
| `retention_days` | `90` | How long `sift prune` keeps queries that aren't searched |
| `suggest_min_searches` | `5` | How many times a search must be made before autocomplete suggests it to other visitors |
| `attribution_hours` | `24` | How long after a click a conversion still counts for the search |
| `beacon_kinds` | `["add_to_cart"]` | The conversion kinds a `data-sift-convert` button may report |

## See also

- [Search console](search-console.md)
- [Suggested searches](autocomplete.md#suggested-searches)
- [Relevance](relevance.md)
