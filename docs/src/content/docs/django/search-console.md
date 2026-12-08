---
title: Search console
description: Manage indexes, fields, search pages, relevance and curations from the Django admin.
---

The search console is a set of pages in the Django admin for the people who run the site. Most search tuning happens there, without a code change or a deploy. This page describes each part of the console and the permissions it uses.

## Opening the console

The console comes with `django_sift`. After `python manage.py migrate`, the Django admin has a **Sift** section. Its home page lists every index, with its health on each backend, the changes waiting for a rebuild, and anything that failed to sync.

On a Wagtail site, the same console is in Wagtail's admin. See [Wagtail](../wagtail/setup.md#the-console-in-wagtails-admin).

To try it, run the demo and log in at `/admin/` (or at `/cms/sift/` for the Wagtail journal). See `demo/README.md`.

Each index has these sections:

| Section | What you do there |
|---|---|
| Overview | See the documents and capabilities on each backend. Set up, update, rebuild or clear the index, and see recent jobs. |
| Search preview | Search as visitors do, on any search page, and see why each result ranks where it does |
| Fields | Change what is stored and how, and add fields without code |
| Search pages | Adjust the forms visitors search with, with a live preview |
| Relevance | Set field weights, synonyms and stopwords, and try a search |
| Merchandising | Pin and hide results for chosen searches |
| Insights | See what visitors search for and what finds nothing. Shown when the analytics app is installed. See [Analytics](analytics.md). |

The console only shows what the index's backends can do. Merchandising, for example, needs an engine that can pin results. A section that none of them supports is left out of the sidebar, and an old link to it goes back to the index with a message. Settings work the same way: see [Fields](#fields).

When changes are waiting for a rebuild, a button at the top of every page says how many. It opens a list of them, with a **Rebuild** button for each backend. Warnings also appear where the admin's settings and the code have drifted apart.

## Saving changes

Pages that edit something save it with one **Save** button. The button is in a bar at the bottom of the window, which appears as soon as the page has unsaved changes. **Discard** in the same bar brings the page back as it was saved. Leaving a page with unsaved changes asks first.

Deleting something, or taking it back to what the code says, is a button at the top of its page, and it asks for confirmation.

Longer explanations are behind a **?** next to a setting. Settings that few people change are under **Advanced**, which is closed unless something in it is set.

## Jobs

Setting up, updating, rebuilding and clearing an index run as jobs. **Index jobs** lists every run with its status, the number of documents written, its duration, its errors and who started it.

When Django's tasks framework is available, jobs run as Django tasks, so a worker runs long rebuilds in the background. The framework is part of Django 6.0, and the `django-tasks` package backports it to earlier versions. Without it, or with its default `ImmediateBackend`, jobs run during the request, and the index page says so. A rebuild asks for confirmation first, as clearing does.

To start a job from code, call `django_sift.indexing.jobs.start_job(index, alias, "rebuild")`. It records and runs the job the same way the console does.

## Fields

An index is defined in code. The **Fields** section adjusts it without changing the code. Whatever you don't change here follows the code.

A field's page has these parts:

| Part | What you set |
|---|---|
| Search | Whether text searches look in the field, and its weight. A keyword field also offers to match it however it's typed. |
| Filters and facets | Whether search pages can filter by the field, and whether they list its values with counts |
| Sorting | Whether results can be sorted by the field |
| Display | The label visitors see |
| Value groups, How values look | For keyword fields. See below. |
| Advanced | Language, analyzer, variants and engine options |

Each yes/no setting is a switch. Under a switch, **From code** means the code decides it. Once you change it, it says **Changed**, with a **Reset to code** link. Switching a setting back to the code's value follows the code again. **Reset to code** at the top of the page forgets every setting made on the page.

A weight shows as "×3": a match in that field counts three times as much as one in a field at ×1. The − and + buttons change it by a half. The weight shows only while the field is searched. When the main search lists its own fields, in code or under **Relevance**, the field's page shows its weight there and links to it.

A variant is the same value stored another way, for another kind of search. It starts from a recipe: exact value, whole value in searches, as you type, without accents, its words, or in another language. Each recipe shows what it would store for some of the field's values.

The keyword recipes, **Exact value** and **Whole value, in searches**, ask what to ignore when values are compared: capitals, accents, extra spaces, and characters you type, such as dashes and slashes. Beside the switches, the field's own values show as they would be stored, such as "221-2411 → 2212411". Type in **Try what a visitor types** to see what a search is compared as, and which values it finds as the same value or as their start. **Whole value, in searches** also puts the variant in the text search, matching its exact value or the start of it, with a weight. On a keyword field's page, **Match however it's typed** opens this form with the recipe chosen. Once a variant matches the field, the row links to it. The page of an added keyword field has the same switches under **How values compare**. [Searching codes](searching-codes.md) walks through it.

A field's page only offers what its index's backends use. **Language** shows when a backend reads text by language. **Analyzer** and the recipes as you type and without accents show when a backend applies analyzers: Elasticsearch, OpenSearch or Solr. **In another language** also needs a backend that reads text by language. **Engine options** shows on Elasticsearch, OpenSearch, Solr, Typesense and Meilisearch. On SQLite, for example, the page has none of these. When the code sets a language or an analyzer that the backend ignores, the page says so in one sentence instead of showing the control. Saving the page keeps such settings as they are.

**Add a field** adds fields that aren't in the code. It lists the keys that your [attribute sources](../guides/fields.md#fields-added-without-code) produce in the first 100 documents, with how often each appears, example values and a guessed type. Tick the ones to add. A ticked one shows its label, its name in code and whether a document has several values, to change before adding.

Some changes apply at once: boosts, labels, and which fields are searched. Changes to what is stored need a rebuild. That includes adding a field, changing a language and turning on a flag such as Filter. The index page offers the rebuild.

The page warns you when the code has changed a value that a setting overrides. It also warns when a setting is for a field the code no longer has, and when an added field no longer fits. Every process reloads the settings within a second of a change, as long as the processes share a cache. See [`SEARCH_COORDINATION_CACHE`](../reference/django/settings.md#search_coordination_cache).

### Value groups

A keyword field's **Value groups** show several raw values as one. For example, "navy", "marine blue" and "sky blue" can show as a single **Blue** checkbox.

Each group has a label, an optional swatch colour, a list of exact values and a list of words. A value goes to the group that lists it exactly. Otherwise it goes to the first group whose words it contains as a whole word.

The editor lists every raw value with its count and the group it lands in. Values without a group are highlighted, with an **Add to…** menu.

**Suggest groups** proposes groups. For colour values it proposes colour families. For any field it merges spelling variants, such as "XL", "xl" and "X-L".

Groups are stored with the documents, so changing them needs a rebuild.

### How values look

A keyword field's values can show with a label, a colour, an image or a symbol on every search page. These changes don't need a rebuild.

Rules can fill in the looks for every value: **Colours from colour names**, **Flags from country codes** and **Flags from language codes**. A look you set by hand for one value wins over a rule. In code, the same rules are `sift.ColourNames()`, `sift.Flags()` and `sift.Flags(languages=True)`. See [How values look](../guides/facets.md#how-values-look).

## Search pages

**Search pages** lists the forms visitors search with. These are each index's default form, plus the forms written in code that are [manageable](search-pages.md#let-admins-adjust-a-form). Opening a form shows its builder, with the entries in order and a live preview of the filters with real counts.

In the builder you can:

- drag entries to reorder them, or use their arrow buttons
- set an entry's label, switch it off the page, and change how many values it shows
- use value groups or buckets
- pick the widget: checkboxes, one checkbox for yes/no fields, a dropdown, or stars for ratings
- pick the search profile the search box reads with, and whether its last word also matches as the start of a word
- add a facet or a range on another field with **Add a filter**

**Buckets** turn a number or date entry into named ranges. The builder shows live counts for each bucket and suggests buckets from the data, such as "4★ & up", one bucket per year, or round price bands.

**Where the page changes** adds rules that apply on some pages only. For example, "when topic is travel, show region first and hide author". The rules read the page's [context](search-pages.md#category-pages) and what the visitor picked. **Add a rule** adds a row, and a rule's trash button removes it when you save.

Entries that the code locks show a lock and can't be edited.

Changes apply when you save, without a rebuild. Settings you leave empty follow the code.

### Search suggestions

Each search page has a **Search suggestions** tab next to **Filters and sorting**. It sets up the list that drops down under the search box while visitors type: whether it suggests searches and items, how many of each, and how each item looks, built from lines such as a picture, the name, the brand and the price. A preview beside it shows the list as visitors get it, before you save. The **Search preview** shows the same list under its own search box. See [Search suggestions](search-suggestions.md).

## Relevance

The **Relevance** section has a **Try a search** box at the top. It shows what a search becomes before the engine receives it: synonyms added, stopwords left out, and curations triggered.

Under it are four tabs.

**Field weights** lists the fields that text searches look in, each with its weight. Change a weight with its − and + buttons, or type it. A keyword field also says how it matches: **Exact value** or **Start of the value**. **Add a field** adds a searchable field, and a field's trash button takes it out. Saving here makes the main [search profile](../guides/relevance.md#search-profiles) the admin's, which replaces the code's. **Fine-tune how each field matches** opens that profile's page.

A profile's page lists its fields with their weights and how each matches: its words in any order, as you type, despite typos, or as a phrase. A keyword field matches its exact value or the start of it. Meilisearch and Typesense read keyword fields as words, so there they get the choices of text. Matching despite typos is offered only when one of the index's backends forgives typos. **Compare results** shows the first results as saved and with your changes, side by side, and marks the results that moved. It starts with the search visitors make most often, or with a word from the first document's title when nothing is recorded, and you can type your own. A profile's label and description are under **Advanced**.

**Synonyms** lists the rules for this index and the rules for every index. A rule shows its words as chips: "tv · television · telly" means each finds the others, and "film → movie" means a search for "film" also finds "movie", but not the other way. A switch turns a rule off, the pencil edits it, and the trash button deletes it. To add a rule, type the words that mean the same, pressing Enter or a comma after each. **Only one way?** asks for the words searched and what they also find instead. A rule applies to this index unless you pick every index, and it can have a note for other editors.

**Stopwords** lists this index's own stopwords as chips, and those for every index under them.

**Other kinds of search** lists the index's other profiles, such as the one that runs while visitors type, with their fields and weights. **New kind of search** adds one. Search pages pick which profile their search box uses.

Changes apply at once. On Meilisearch, Typesense and Solr, new synonyms and stopwords are pushed to the engine.

## Merchandising

Each index's **Merchandising** section lists its [curations](../guides/relevance.md#curations). For each curation it shows the search it's for, what it pins and hides, its schedule, and whether it's active.

A curation's page is in four parts:

| Part | What you set |
|---|---|
| Where it applies | The search, matched exactly or contained in what visitors type. Leave it empty for pages without a search. **Where** limits the curation to one value of a field, such as a category's pages. **Redirect to** sends the search to a page instead of showing results. |
| Pinned and hidden | Find documents by searching the index, then pin or hide them. Drag pinned documents into order. |
| When | Whether it's on, a start and an end date, and a note |
| What visitors see | A preview that includes unsaved changes, as if the curation were active now |

A curation that redirects, for example "returns" to `/help/returns/`, makes search views answer with a redirect, and JSON views answer with `{"redirect": url}`. Set `follow_redirects = False` on a view to turn redirects off.

The search preview and Insights can also pin or hide a result for a search in one click. In the preview, each result shows its title, a snippet and up to four of its values, with buttons to pin it to the top or hide it. **More, and why it ranks here** shows the rest of its values, its relevance score and the whole document. The preview pages through all the results, 20 at a time, so you can pin a result that ranks further down. A pinned result shows "Pinned" instead of its relevance score.

## Analyzers

Analyzers decide which searches find which text. One decides whether "running" finds "run", another whether "Zoë" finds "zoe", and another whether "e-mail" finds "email". Each text field uses one, and you pick it on the field's page in **Fields**. Changing it needs a rebuild.

Only Elasticsearch, OpenSearch and Solr apply analyzers. The **Analyzers** section is in the sidebar of the console's home page when at least one configured backend is one of them. Other engines match text their own way, so on them the section, the field's analyzer setting and the Django admin's list of analyzers are left out. On those engines, set the field's [language](../guides/fields.md#text-fields) instead, where the engine reads text by language.

The page starts with **Try it**. Type some text and a search for it, and pick up to three analyzers to compare. For each one the page says whether the search finds the text, and shows the words the text is stored as and the words the search looks for. **Step by step** shows the words after every step. The try-out runs on a real engine, and starts with an example until you type your own.

**Built in** lists the ready-made analyzers: standard, names, language, search as you type, and exact value. Each says what it's good for, with an example search, and the fields that use it. **How it works** lists its steps.

**Your own** lists the analyzers made for the site. To make one, copy a built-in one with **Copy to change**, or start with **New analyzer**. The steps are lowercasing, ignoring accents, stopwords, stemming, prefixes for search as you type, word parts, and length limits. The word parts step makes "40W", "40 W" and "40-w" match each other.

## Permissions

The console uses Django's permissions:

| Permission | Allows |
|---|---|
| `django_sift.view_indexjob` | Viewing the console: the index pages and the job history |
| `django_sift.add_indexjob` | Running set up, update, rebuild and clear |
| `django_sift.use_search_preview` | The **Search preview**, which shows every stored field of every document |
| `django_sift_analytics.view_searchqueryday` | **Insights**. What people type can be personal, so this permission is separate. |
| `django_sift.view_analyzer` | The **Analyzers** section, together with `view_indexjob` |
| The add, change and delete permissions of each model | Editing fields, search pages, search suggestions, analyzers, profiles, synonyms, stopwords and curations |

Superusers have every permission. Other users see the pages they can view but not change as read-only.

## See also

- [Searching codes](searching-codes.md)
- [Relevance](../guides/relevance.md)
- [Analytics](analytics.md)
- [Search pages](search-pages.md)
- [Search suggestions](search-suggestions.md)
