---
title: Analytics and conversions
description: Record what visitors search for, which searches find nothing, what they click, and which searches lead to a sale or booking, or send these events to your own analytics.
---

django-sift can record the searches made on your site and show them in the [search console](search-console.md). You can see what visitors search for, which searches find nothing, which results they click, and which searches lead to a purchase, booking or sign-up.

Recording is done by an optional app, `django_sift.contrib.analytics`. It listens to [signals](#signals) that the search views send. You can listen to the same signals to send searches to Google Analytics, PostHog, Matomo or another tool, with or without the app.

## Installing it

Add the app to `INSTALLED_APPS`, after `django_sift`:

```python
INSTALLED_APPS = [
    # ...
    "django_sift",
    "django_sift.contrib.analytics",
]
```

Then create its tables:

```bash
python manage.py migrate
```

Recording writes to the database on each search, and what people type can be personal. Read [Privacy](#privacy) before you turn it on.

## The Insights page

With the app installed, each index has an **Insights** page in the search console. It covers the last 7, 30 or 90 days and compares them with the period before.

At the top it shows the number of searches, the number of distinct searches, the share that found nothing, and the click-through rate. Below that is a chart of searches per day.

**Searches finding nothing more often** flags queries whose share of searches without results rose by at least 10 percentage points compared with the previous period. Each query needs at least 20 searches in both periods. The list shows up to 20 queries, starting with those where the higher rate accounts for the most extra searches without results. Use **Try it** to check what the query finds today.

**Clicks further down the results** highlights searches where the average clicked position moved down by at least two places, for example from 2 to 4. It requires 20 clicks in each period. The list prioritizes changes affecting more clicks. Try the search to check whether the most useful results still appear near the top.

Under **Most searched**, download a starting set of [relevance cases](../guides/testing-relevance.md#keep-cases-in-a-json-file). The download includes queries from the top 20 that always returned results in the selected period and met `suggest_min_visitors` across those days. It leaves out searches hidden from suggestions. Review visitor text before sharing.

Run `python manage.py sift relevance relevance-cases.json --index news.article` with your index name **before** making a change. Analytics stores normalized text (`SKU-1729` becomes `sku 1729`) without the original language, partition, filters or profile. Edit cases that need the original wording, split them by language or partition when needed, and [choose the matching command options](../reference/django/management-commands.md#relevance). For stricter checks, add expected document ids or grades.

The list of searches that found nothing has the most frequent first. Each one is run again when you open the page, so you can see whether it finds results now and which rules already apply to it. **Try it** opens the search in the console's **Try a search**. **Pin results** starts pinned results for it. **Add synonyms** starts a synonym rule for it.

The list of the most frequent searches shows each search's trend, click-through rate, and the positions of the results people clicked. A low click-through rate, or clicks far down the list, suggests the best results aren't at the top.

The page also lists what people searched for next in the period. A pair such as "couch" followed by "sofa" suggests a missing synonym, and you can add one in a click. These pairs come from pages that use [sift.js](sift-js.md), which sends the visitor's previous search along with the next one. The previous search is kept in the browser tab for ten minutes and never appears in the URL.

**Most popular items** lists the documents visitors click and buy most in the retention period, with their clicks, conversions and popularity from 0 to 100. If the index has no `PopularityField`, it says how to add one. See [Popularity](popularity.md).

Viewing Insights needs the `django_sift_analytics.view_searchqueryday` permission ("Can view recorded search"). See [Permissions](search-console.md#permissions). The recorded searches are also listed, read-only, in the Django admin.

## What is recorded

Searches are recorded by `SearchView`, `SearchJsonView` and the DRF `SearchAPIView`. Only the first page of a text search counts, so paging through results is one search. Autocomplete requests aren't counted.

On a page that uses [sift.js](sift-js.md) for live search, the searches made while typing, such as "cop" and "copp", aren't counted. sift.js reports the search once the visitor stops typing. The view reuses the result count from the cache or repeats the search if it's unavailable. If analytics can't check whether a visitor is new, the search counts but the visitor count doesn't increase.

Queries are stored lowercased and without punctuation. Each query has a row for each day it was searched, with:

- how often it was searched,
- how many different visitors searched it,
- how often it found nothing,
- how often a result was clicked, and the positions of those results.

Requests whose User-Agent belongs to a crawler, a monitoring service or an HTTP library aren't counted, and neither are requests without a User-Agent.

### Leaving a view out

Some searches aren't a visitor's, for example a search page for editors, or an API endpoint that a partner's feed calls every few minutes. Set `send_search_signals = False` on the view to leave its searches out:

```python
from django_sift.views import SearchView


class EditorSearchView(SearchView):
    form_class = ArticleSearchForm
    send_search_signals = False
```

The view then sends none of the [signals](#signals): no `search_performed` for its searches, and no `result_clicked` or `conversion_recorded` for the click and conversion beacons sift.js posts to it. It still answers the beacons, so the page needs no changes. The attribute works the same on `SearchJsonView`, the async views and DRF's `SearchAPIView`.

Conversions you report with `conversions.record()` are still sent. They belong to a search made on another view.

## Clicks

To record clicks, the page must run sift.js's `searchForm()`. Mark each result with its id and its position on the page:

```jinja
{% for hit in hits %}
  <article data-sift-hit="{{ hit.id }}" data-sift-position="{{ forloop.counter }}">
    <a href="{{ hit.doc.url }}">{{ hit.doc.title }}</a>
  </article>
{% endfor %}
```

A click sends a beacon to the search view itself, so there's no URL to add. A click only counts for a search that was recorded today or yesterday, so made-up requests can't add rows. `SEARCH_THROTTLE["click"]` sets a [rate limit](security.md#rate-limiting) for beacons.

## Suggested searches

The autocomplete suggests searches that other visitors made. See [Suggested searches](search-pages.md#suggested-searches). A search is only suggested when enough different visitors made it within the retention period, `suggest_min_visitors` (10 by default), and when it found something at least half of the time.

Visitors are counted per search and per day. To tell them apart, the app keeps a keyed hash of the visitor and the search in the [coordination cache](../reference/django/settings.md#search_coordination_cache) until the day is over. It never stores the visitor's address in the database. A visitor is a logged-in user, or an IP address; IPv6 addresses count per /64 network. Behind a proxy, set [`SEARCH_CLIENT`](../reference/django/settings.md#search_client), or every visitor counts as the proxy and nothing reaches the threshold.

Because of this, one person sending the same search many times can't turn it into a suggestion. You can still hide a suggestion, or add one, on the Insights page.

## Conversions

A conversion is something a visitor does after searching that matters to your site, such as buying, booking or signing up. The app credits each conversion to the search that led to it.

When a visitor clicks a marked result, the click is also remembered in their session: the search, the result and the time. This needs Django's sessions. When the visitor later converts, record it with `conversions.record()`:

```python
from django_sift.contrib.analytics import conversions


def checkout_complete(request, order):
    for line in order.lines.all():
        conversions.record(request, line.product, "purchase", value=line.total)
```

The second argument is the object the visitor converted on. A model instance matches every index fed by its model. For other indexes, pass the document id and `index=`, which is the index class or its name.

The kind is required. It's a name you choose, such as `"purchase"`, `"booking"` or `"signup"`, made of lowercase letters, digits, `_` and `-`, up to 40 characters. Any other kind raises `ValueError`, and so does a `value` that isn't a number.

`value` is optional. It's added up per search, so you can see the revenue a search led to.

A conversion counts for the latest search in which the visitor clicked that object. It must happen within `attribution_hours` of the click, 24 hours by default. Each kind counts once per click. The session keeps the visitor's 30 most recent clicks.

`record()` returns `True` when it credited a search. It returns `False` when the visitor didn't come from a search, or when the click is too old. It sends the [`conversion_recorded`](#signals) signal, which the app counts.

### Conversions from the results page

Some conversions happen on the results page itself, such as an "Add to cart" button in a result. Mark the button with `data-sift-convert` inside the marked result, and sift.js reports it at once:

```jinja
<article data-sift-hit="{{ hit.id }}" data-sift-position="{{ forloop.counter }}">
  <a href="{{ hit.doc.url }}">{{ hit.doc.title }}</a>
  <button data-sift-convert="add_to_cart">Add to cart</button>
</article>
```

Anyone can send a beacon, so a view only accepts the kinds in its `conversion_kinds` attribute. By default that's only `"add_to_cart"`. To allow more, set it on the view:

```python
class ProductSearchView(SearchView):
    form_class = ProductSearchForm
    conversion_kinds = ["add_to_cart", "save"]
```

Report purchases and other conversions you need to trust from your own code with `conversions.record()`.

Insights shows the conversion rate, what each search led to, and frequent searches that convert at less than half the usual rate.

## Popularity

The same clicks and conversions make [popularity](popularity.md): an index with a `PopularityField` ranks the documents that visitors click and buy higher. The app counts them per document and per day, with `popularity_half_life` and `popularity_weights` as [settings](#settings), and `prune_search_analytics` refreshes the scores each day.

## Signals

The search views send three signals from `django_sift.signals`. The analytics app is one receiver of them. They are sent whether or not the app is installed, by every view that doesn't set [`send_search_signals = False`](#leaving-a-view-out).

| Signal | Sent when | Arguments |
|---|---|---|
| `search_performed` | A visitor made a search with text: its first page, not while typing | `query`, `total`, `previous` |
| `result_clicked` | sift.js reported a click on a search result | `query`, `document_id`, `position` |
| `conversion_recorded` | A `data-sift-convert` button was clicked, or `conversions.record()` credited a search | `query`, `document_id`, `kind`, `value`, `reported` |

Every signal also has `sender`, the index class, and `request`, Django's `HttpRequest`. `query` is the search text as the visitor typed it. `previous` is the visitor's search before this one when sift.js sent it, otherwise `""`. `value` is a `Decimal` or `None`. `reported` is `True` when your own code recorded the conversion with `conversions.record()`, and `False` when it came from the browser, where anyone can send made-up ones. [Popularity](popularity.md) counts the second kind for a fifth.

To send searches to another tool, connect a receiver, for example in your app's `AppConfig.ready()`:

```python
from django.dispatch import receiver

from django_sift.signals import search_performed


@receiver(search_performed)
def send_search_to_posthog(sender, request, query, total, **kwargs):
    posthog.capture(
        request.session.session_key,
        "search",
        {"index": sender._meta.name, "query": query, "results": total},
    )
```

Receivers run during the request. Keep them quick, or hand the work to a task queue. Click and conversion beacons come from the browser, so anyone can send made-up ones.

## Privacy

What visitors type can include personal data, such as names, email addresses or order numbers. The app stores the search text, lowercased and without punctuation, along with counts. It stores nothing else about the visitor in the database. Insights has its own permission for this reason.

The counts are kept for `retention_days`, 90 days by default. [`prune_search_analytics`](#retention) removes older days.

For [popularity](popularity.md), the app also counts clicks and conversions per document and per day. It stores the document's id, the day, the kind, how many visitors and how much they were worth, and never who they were or what they searched. A document's current popularity is one more row.

To tell visitors apart, the app keeps a keyed hash of the visitor's IP address or user id, together with the search, in the cache until the end of the day. The hash can't be turned back into the address.

Conversions need the visitor's recent clicks, which are kept in Django's session. For anonymous visitors this sets the session cookie. Under EU rules this is likely a cookie that needs the visitor's consent, because it isn't needed to show the page. To turn click memory off, set `"remember_clicks": False`. Clicks are then still counted, but conversions can't be credited to searches through `conversions.record()`.

To stop recording entirely, remove the app from `INSTALLED_APPS`.

## Retention

`python manage.py prune_search_analytics` removes the counts of days older than `retention_days`, including clicks, conversions and search pairs. It then refreshes the [popularity](popularity.md) of the documents of every index with a `PopularityField`. Run it daily from cron. If you use Django's tasks framework, you can enqueue the `django_sift.contrib.analytics.tasks.prune_search_analytics` task instead.

## Settings

All keys of `SEARCH_ANALYTICS` are optional:

| Key | Default | Meaning |
|---|---|---|
| `retention_days` | `90` | How many days of counts `prune_search_analytics` keeps, and how far back suggestions look |
| `suggest_min_visitors` | `10` | How many different visitors must make a search before autocomplete suggests it to others |
| `attribution_hours` | `24` | How long after a click a conversion still counts for the search |
| `remember_clicks` | `True` | Keep clicks in the visitor's session, so conversions can be credited to searches |
| `popularity_half_life` | `30` | Days until a click or conversion counts for half in [popularity](popularity.md) |
| `popularity_weights` | `{}` | How many clicks a conversion of each kind is worth in popularity. A kind that isn't listed is worth 10. |

The allowed values are in the [settings reference](../reference/django/settings.md#search_analytics). A value that isn't allowed counts as its default, and `manage.py check` reports it as `django_sift.E040`.

## See also

- [Popularity](popularity.md)
- [Search console](search-console.md)
- [Suggested searches](search-pages.md#suggested-searches)
- [Relevance](../guides/relevance.md)
