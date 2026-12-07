---
title: Search console
description: Manage indexes, fields, search pages, relevance and curations from the Django admin.
---

After `python manage.py migrate`, the Django admin has a **Sift** section: the search console. It's for the people who run the site, so most search tuning doesn't need a deploy.

From its home you see every index, its health per backend, what waits for a rebuild, and what fails to sync. Each index has these sections:

| Section | What you do there |
|---|---|
| **Overview** | See documents and capabilities per backend. Set up, update, rebuild or clear. See recent jobs. |
| **Search preview** | Search as visitors do, on any search page, and see why each result ranks where it does |
| **Fields** | Change what's stored and how, and add fields without code |
| **Search pages** | Adjust the forms visitors search with, with a live preview |
| **Relevance** | Edit search profiles, synonyms and stopwords, and try a search |
| **Merchandising** | Pin and hide results for chosen searches |
| **Insights** | See what visitors search for and what finds nothing ([analytics](analytics.md)) |

A banner on every page says when changes wait for a rebuild, with a **Rebuild** button per backend. Warnings show where admin settings and the code have drifted apart.

With Wagtail, the same console is in Wagtail's admin; see [Wagtail](wagtail.md#the-console-in-wagtails-admin).

## Jobs

Set up, update, rebuild and clear run as jobs. **Index jobs** lists every run with its status, documents written, duration, errors and who started it.

Jobs run as Django tasks when the tasks framework is available (Django 6+, or the `django-tasks` backport), so a worker runs long rebuilds in the background. Otherwise they run during the request. From code, `django_sift.indexing.jobs.start_job(index, alias, "rebuild")` records and runs a job the same way.

## Fields

Code defines an index. The **Fields** section adjusts it without changing code. Code stays the default.

For each field you can set:

- **Searched, Filter, Facet, Sort.** "Default" keeps what the code says; "Yes" or "No" overrides it.
- **Label**, **Boost**, **Language** and **Analyzer**.
- **Value groups** and **How values look**, for keyword fields (below).
- **Variants**: the same value stored another way for another kind of search. Pick a recipe: exact value, as you type, without accents, product codes, its words, in another language. Each shows what it would store for some of the field's values.

**Add a field** lists the keys your [attribute sources](fields.md#fields-added-without-code) have in the first 100 documents, with counts, example values and a guessed type. Tick the ones to add.

Boosts, labels and which fields are searched apply at once. Changes to what's stored (an added field, a language, a new flag) apply after a rebuild, which the index page offers.

The page warns when the code changed a value a setting overrides, when a setting is for a field the code no longer has, and when an added field no longer fits. Settings reload in every process within a second of a change.

### Value groups

A keyword field's **Value groups** editor shows several raw values as one: "navy", "marine blue" and "sky blue" as one **Blue** checkbox.

- Each group has a label, an optional swatch colour, exact values and words. A value goes to the group that lists it, or else to the first whose words it contains as a whole word.
- Every raw value is listed with its count and the group it lands in. Ungrouped values stand out, with an **Add to…** menu.
- **Suggest groups** proposes colour families for colour values, and merges spelling variants ("XL", "xl", "X-L") for any field.
- Groups are stored with the documents, so they need a rebuild.

### How values look

A keyword field's values can show with a label, a colour, an image or a symbol, on every search page, without a rebuild. Rules can fill them for every value: **Colours from colour names**, **Flags from country codes** and **Flags from language codes**. A value set by hand wins. In code: `sift.Symbols({...})`, `sift.Flags()`, `sift.Flags(languages=True)`.

## Search pages

**Search pages** lists the forms visitors search with: each index's default form, and forms written in code that are [manageable](search-pages.md#let-admins-adjust-a-form). Open one for its builder: the entries in order, with a live preview of the filters with real counts.

- Drag entries to reorder them, or use their arrows.
- Per entry: label, shown or hidden, how many values, value groups, buckets, and the widget (checkboxes, a dropdown, stars for ratings).
- **Add a filter** adds a facet or a range on another field.
- **Buckets** turn a number or date entry into named ranges, with live counts per bucket and suggestions from the data ("4★ & up", a bucket per year, round price bands).
- **Where the page changes** adds rules for some pages only: "when category is shoes, show size first and hide wattage".
- Entries the code locks show a lock and can't be edited.

Changes apply on save, without a rebuild. Settings left empty follow the code.

## Relevance

- **Try a search**: see what a search becomes before the engine gets it: synonyms added, stopwords removed, curations triggered.
- **What searches read**: each [search profile](relevance.md#search-profiles), its fields, weights and matching. Edit one and compare results before and after, side by side. A profile set here replaces the code's of the same name.
- **Synonyms**: the rules for this index and for every index, each with what it does. Add, edit, turn off or delete in place.
- **Stopwords**: this index's own, and those for every index.

Changes apply at once. Meilisearch, Typesense and Solr get new synonyms and stopwords pushed to them.

## Merchandising

Each index's **Merchandising** lists its [curations](relevance.md#curations-pinned-and-hidden-results): the search each is for, what it pins and hides, its schedule and whether it's active.

A curation's page has:

- **Where it applies**: the search, exact or contained; empty for pages without a search. **Where** limits it to one value of a field, such as a category's pages. **Redirect to** sends the search to a page instead.
- **Pinned and hidden**: find documents by searching the index, then pin or hide them. Drag pinned ones into order.
- **When**: on or off, a start and an end, and a note.
- **What visitors see**: a preview with unsaved changes, as if it were active now.

The search preview and Insights also pin or hide a result for a search in one click.

## Analyzers

The **Analyzers** section, from the console's home, shows how text becomes searchable words:

- **Try them**: type some stored text and a search, and see the words after every step, for up to three analyzers side by side, on a real engine.
- **Presets**: standard, names, language, search as you type, exact value, product codes. Each says what it's good for.
- **Yours**: copy a preset and change its steps: lowercase, ignore accents, stopwords, stemming, prefixes for search as you type, word parts ("40W", "40 W" and "40-w" meet), length limits.

Pick an analyzer per text field on the Fields tab; that needs a rebuild. Elasticsearch, OpenSearch and Solr apply analyzers. Other engines ignore them; use a field's [language](fields.md#text-fields) there.

## Permissions

| Permission | Allows |
|---|---|
| `django_sift.view_indexjob` | The index pages and job history |
| `django_sift.add_indexjob` | Running set up, update, rebuild and clear |
| `django_sift.use_search_preview` | The **Search preview**, which shows every stored field of every document |
| The models' own add, change and delete permissions | Editing fields, search pages, analyzers, profiles, synonyms, stopwords and curations |

Viewing **Insights** needs the permission to view search queries, since what people type can be personal. Superusers have everything. Everyone else sees pages they can view but not change as read-only.

## Next

- [Relevance](relevance.md)
- [Analytics](analytics.md)
- [Search pages](search-pages.md)
