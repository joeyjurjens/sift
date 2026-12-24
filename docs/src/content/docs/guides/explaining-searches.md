---
title: Explaining searches
description: Inspect what changed before a search reached the backend and check the evidence behind the order of its hits.
---

Use `explain()` in a shell or test to see which fields a query reads, what narrows the results and what decides their order. By default it runs the search's rewrites, **not the search**. Rewriters and resolvers can still read your database.

## Why didn't the boost put this article first?

Try this example in a fresh Python process:

```python
import python_sift as sift
from python_sift import indexing
from python_sift.explain import explain

sift.search_backends.configure(
    {"default": {"BACKEND": "python_sift.backends.memory.MemoryBackend"}}
)


class ArticleIndex(sift.Index):
    title = sift.TextField(boost=3)
    section = sift.KeywordField(filterable=True)
    views = sift.IntegerField(sortable=True)

    class Meta:
        name = "articles"


fields = [ArticleIndex.title, ArticleIndex.section, ArticleIndex.views]
search = (
    ArticleIndex.search("river")
    .exclude(ArticleIndex.section == "draft")
    .boost_if(ArticleIndex.section == "travel", factor=2)
    .highlight(ArticleIndex.title)
)
popular = search.order_by(ArticleIndex.views.desc())
plan = explain(popular, fields=fields)
print(plan)
```

Look at these lines:

```text
Query: or [w1] in title^3
Filters: NOT section eq
Boosts: multiply by 2 if section eq
Order: views desc
```

The title has weight 3, the filter excludes a section, and the boost is present. But `views desc` orders by views alone. To let relevance decide, use `search` without that `order_by()`. To use views only to break ties, try `search.order_by(sift.score.desc(), ArticleIndex.views.desc())` on a backend that supports that combination. Relevance doesn't decide a search sorted by a field alone, so its boosts change nothing there, and [ranking rules](relevance.md#ranking-rules) aren't added to it.

`fields=` on `explain()` chooses **which names and hit evidence to show**. It doesn't change the search. Without it, fields have labels like `field#1`. For translated or varying fields, pass the declared field, not a stored name such as `title_nl` or `price_wholesale`. A title and its fallback can appear twice under `title`, with different weights. Words get labels like `w1`, consistent within one report. Filter values, document ids, snippets, vectors, coordinates and native requests are left out.

## Check what changed

```python
from python_sift.query import stopwords

stopwords.rules.use(lambda index, language: frozenset({"the"}))
plan = explain(search.query("the river"), fields=fields)
print(plan.before.query)  # or [w1 w2] in title^3
print(plan.after.query)  # or [w2] in title^3
```

The first word disappeared. Here it's a [stopword](relevance.md#stopwords). Compare with `explain(search.query("the river").without_rewrites(), fields=fields)` to isolate registered rules. Field resolution and normalization still run. The two plans show the combined effect, not a trace of individual rules. The labels use sift's word splitting, not the engine's analyzer, and a change to a hidden value alone can look unchanged.

`plan.after.filters` includes selected facets. `plan.features` shows backend support for the features involved: `native`, `emulated` or `None` for unsupported. For example, an emulated hybrid search combines text and vector rankings in sift. When sift counts words for a minimum match, it also handles dropping words and trying changed word boundaries, even on engines that usually do those themselves. For registered synonym and stopword sources this tells you who handles the rules, not whether one matched.

Check `plan.limits` for the backend's page size and result window and `plan.notes` for warnings. A note says how many [ranking rules](relevance.md#ranking-rules) the search left out, because the index or the backend can't apply them. This isn't validation: a backend may still reject a combination, and native hooks can change the request.

## Inspect the hits

`hits=True` runs the search with its normal filters, paging, cache and hooks. It costs as much as executing the search, which can mean several engine requests. It doesn't make a second search for explanations.

```python
indexing.update(
    ArticleIndex,
    [
        {"id": "1", "title": "River path", "section": "travel", "views": 10},
        {"id": "2", "title": "River crossing", "section": "news", "views": 90},
    ],
)
report = explain(search, fields=fields, hits=True)
assert report.hits is not None
for hit in report.hits:
    print(hit.score, hit.highlighted, hit.contributions)
```

```text
6.0 ('title',) (2.0,)
3.0 ('title',) (1,)
```

On memory both titles match once, at weight 3. The first article matches the travel condition, so its score doubles. The second keeps its score. Run the same check on `popular` and the higher view count wins instead.

- `report.hits` follows page order. It's `None` without execution and empty for a page with no hits. `score` is the returned score, including `None` if there's none. Don't compare scores across engines.
- `highlighted` names fields with returned highlights. Request them with `highlight()` as above. Highlights aren't proof that a field contributed to the score. For [nested filters](nested-fields.md), include the nested field in `fields=` to see counts in `matched_elements`.
- `contributions` follows `report.after.boosts`. On memory, a numeric or distance boost contributes an **addition** to a multiplier starting at 1. A conditional boost gives a **multiplier**, 1 if it didn't match. Several conditional factors multiply before the combined cap.
- `None` means there's no reliable contribution to show. Examples include pinned hits, date boosts measured at search time, fields withheld by `fields=` or `only()`, and hybrid or native scoring. sift doesn't reconstruct an engine's score from the document.

## Explain results you already have

`explain_results()` gives the same report as `hits=True` for a search you ran yourself. It doesn't rewrite or search again:

```python
from python_sift.explain import explain_results

results = search.execute()
report = explain_results(search, results, fields=fields)
```

Pass the search that gave the results. It's an ordinary function, for async code too, and leaves an open snapshot open. Django's search console shows this plan under the results of [**Try a search**](../django/search-console.md#pinned-results).

## Async code and snapshots

For async code use `await aexplain(search, fields=fields, hits=True)` from `python_sift.explain`. A snapshot opened to inspect hits is closed afterwards. Use the default plan-only mode for a cursor over an already open snapshot.

Keep explanations in trusted tools. A score or a boost factor can reveal something about a document even without its text. See [Security and limits](security.md). Once the order is right, [test it](testing-relevance.md).
