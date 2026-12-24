---
title: Search console
description: Manage search indexes, fields, search pages, ranking, synonyms and pinned results from the Django admin.
---

The search console is a set of pages in the Django admin for the people who run the site. Most search tuning happens there, without a code change or a deploy. This page describes each part of the console, the words it uses, and the permissions it needs.

## Opening the console

The console comes with `django_sift`. After `python manage.py migrate`, the Django admin has a **Sift** section. Its home page lists every search index, where it's stored, how many items it has, the settings waiting for a rebuild, and any changed items that couldn't be saved to it yet.

On a Wagtail site, the same console is in Wagtail's admin. See [Wagtail](../wagtail/setup.md#the-console-in-wagtails-admin).

To try it, run the demo and log in at `/admin/` (or at `/cms/sift/` for the Wagtail journal). See `demo/README.md`.

Each index has these sections:

| Section | What you do there |
|---|---|
| Overview | See the items, where they're stored and their languages. Rebuild the index, and see recent rebuilds. |
| Try a search | Search as visitors do, on any search page and in any language, and see why each result comes where it does |
| Fields | Change what visitors can do with each field, and add fields without code |
| Search pages | Adjust the pages visitors search on, with a live preview |
| Ranking and synonyms | Set how much each field counts, synonyms and ignored words, and try what a search becomes |
| Move up or down | Put items that match a condition higher or lower in the results, such as "in stock first" |
| Pinned results | Pin and hide results for chosen searches |
| Insights | See what visitors search for and what finds nothing. Shown when the analytics app is installed. See [Analytics](analytics.md). |

The console only shows what the index's backends can do. Pinned results, for example, need an engine that can pin results. A section that none of them supports is left out of the sidebar, and an old link to it goes back to the index with a message. Settings work the same way: see [Fields](#fields).

When settings are waiting for a rebuild, a button at the top of every page says how many. It opens a list of them, with a **Rebuild now** button. Warnings also appear where the admin's settings and the code have drifted apart.

## The words it uses

The console is written for people who have never seen the code. It uses plain words for sift's concepts, the same on every page. Code names, such as a field's `part_number`, show small and grey beside the plain name, for whoever talks to the developer.

| In the code and these docs | In the console |
|---|---|
| Index | Search index: what visitors search through, such as your products. Its title is the model's plural, "Products". |
| Document | Item |
| Searchable | Visitors can find items by typing this |
| Boost, weight | Importance, shown as "×3" |
| Filterable | Visitors can narrow results by this |
| Facet, facetable | Filter list: Show as a filter list with counts |
| Sortable | Visitors can sort results by this |
| Search profile | Kind of search. The main one is the search box's. |
| Relevance | Ranking |
| Stopwords | Ignored words |
| Curation | Pinned results |
| Analyzer | Word handling |
| Normalizer | What doesn't matter (when values are compared) |
| Variant | Extra way to match a field |
| Partition | Part. Language partitions are "one search index per language". |
| Backend | Where it's stored: "Stored in Elasticsearch", "Stored in your database (PostgreSQL)" |
| Rebuild | Rebuild: read every item from the site again |
| Update | Refresh items |
| Set up | Prepare storage |
| Clear | Remove all items |
| What the code sets | Default, as your developer set it up |

The words are kept in `django_sift.console.glossary`, which the console's Python code reads them from.

## Saving changes

Pages that edit something save it with one **Save** button. The button is in a bar at the bottom of the window, which appears as soon as the page has unsaved changes. **Discard** in the same bar brings the page back as it was saved. Leaving a page with unsaved changes asks first.

Deleting something, or undoing every change made on a page, is a button at the top of the page, and it asks for confirmation.

Longer explanations are behind a **?** next to a setting. Settings that few people change are under **Advanced**, which is closed unless something in it is set.

Each yes/no setting is a pair of joined buttons, **Yes** and **No**, with the chosen one pressed in. They're radio buttons underneath, so the arrow keys move between them. Under the pair, **Default** means the setting is as your developer set it up. Once you change it, it says **Changed here**, with the default, such as "Changed here (default: No)", and an **Undo** button. Choosing the default again keeps the default.

## Where it's stored, and rebuilding

The overview shows where the index is stored, in plain words: "Stored in Elasticsearch", or "Stored in your database (SQLite)" for an engine in the site's own database. The name the settings give it, such as `default`, shows only when an index is stored in more than one place.

The search index is a copy of the site's items, kept where searches are fast. The site keeps it up to date as items change. Some settings change what's stored for each item, so they apply only after a rebuild, which reads every item from the site again and switches over when it's done. Searches keep working meanwhile. The settings that need one say "applies after a rebuild".

The buttons are:

| Button | Does |
|---|---|
| Rebuild | Reads every item from the site again, and switches over at once where the engine can |
| Refresh items | Saves every item again, in place |
| Prepare storage | Creates the place the items are stored in, if it's missing. Under **…**. |
| Remove all items | Empties the search index until it's rebuilt. Under **…**, and it asks first. |

These run as jobs. **Recent rebuilds** on the overview, and **Rebuilds and refreshes** in the admin's lists, show every run with its status, the number of items written, its duration, its errors and who started it.

When Django's tasks framework is available, jobs run as Django tasks, so a worker runs long rebuilds in the background. The framework is part of Django 6.0, and the `django-tasks` package backports it to earlier versions. Without it, or with its default `ImmediateBackend`, jobs run during the request, and the overview says so. A rebuild asks for confirmation first.

To start a job from code, call `django_sift.indexing.jobs.start_job(index, alias, "rebuild")`. It records and runs the job the same way the console does.

## Languages

An index can search in several languages, in one of three ways. The overview has a **Languages** card that says which.

| How the index keeps them | The overview shows |
|---|---|
| One search index per language: `Meta.translations = sift.Translations("partitions")`, or `sift.Partitions(..., language=True)` | Each language with its items, and a **Rebuild** button per language, such as **Rebuild Dutch**. Rebuilding one language leaves the others as they are. |
| Each item holds its text in every language: translated fields | The languages, and which is the default |
| Each item is in one language, as Wagtail's pages are | The languages |

Languages are named as the site's `LANGUAGES` setting names them. See [Languages](../guides/languages.md) for how to set an index up.

Where an index has languages, the console lets you work per language:

- **Try a search** and **Ranking and synonyms** have a language to search in.
- A synonym rule can be for every language or for one, such as "fiets, rijwiel" for Dutch only. The list marks it "Dutch only".
- **Ignored words** has a list for every language, and one per language.
- A text field's **How its words match** says that each language's index reads it in its own language.

Other partitions, such as one per customer, show as parts on the overview, each with its items and its own **Rebuild** button, and **Try a search** picks the part to search.

## Fields

An index is defined in code. The **Fields** section adjusts it without changing the code. Whatever you don't change here stays as your developer set it up.

The list shows each field's name, its type, and what visitors use it for: the search box, narrowing, a filter list or sorting. A field's page has these parts:

| Part | What you set |
|---|---|
| Search box | Whether visitors find items by typing words from the field, and how much a match in it counts. A field of exact values also offers to match it however it's typed. |
| What doesn't matter | For fields of exact values: capitals, accents, extra spaces or characters ignored when values are compared |
| Narrowing results | Whether visitors can narrow results by the field, and whether search pages list its values with counts |
| Sorting | Whether visitors can sort results by the field |
| Name | The name visitors see, such as above its filter list |
| Value groups, How values look | For fields of exact values. See below. |
| Advanced | The field's language and word handling, extra ways to match it, and search engine options |

Importance shows as "×3": a match in that field counts three times as much as one in a field at ×1, so items that match there come first. The − and + buttons change it by a half. It shows only while visitors can find items by the field. When the search box's search lists its own fields, in code or under **Ranking and synonyms**, the field's page shows its importance there and links to it.

**Undo all changes** at the top of a field's page undoes every setting made on the page.

### Extra ways to match a field

An extra way to match keeps a field's value a second time, prepared for another kind of search. In code it's a variant. Each becomes a field of its own, such as "Brand, words", with its own settings. You'd add one to:

| Choice | For |
|---|---|
| Sort A to Z, filter exactly | Sorting results by the field alphabetically, or filtering on its exact value. Capitals and accents don't matter. |
| Match however it's typed | Codes: part numbers, order numbers, postcodes. The search box finds the item by the whole value or its start, with or without dashes and spaces. |
| Match while typing | Suggestions while visitors are still typing: "light kee" finds "Lighthouse keepers" |
| Ignore accents | Names of people, places and brands: "zoe" finds "Zoë" |
| Match its words | A value kept whole, found by any of its words: "italy" finds "Rome, Italy" |
| In another language | Searching the text the way another language does, its word endings and common words included |

**Add a way to match** asks which kind of search should find the field, and shows what each choice would keep for some of the field's values. Type in the box to see which values a search finds.

The two choices for exact values ask what doesn't matter when values are compared: capitals, accents, extra spaces, and characters you type, such as dashes and slashes. Beside the Yes and No buttons, the field's own values show as they would be stored, such as "221-2411 → 2212411". Type in **Try what a visitor types** to see what a search is compared as, and which values it finds as the same value or as their start. **Match however it's typed** also puts the field in the search box, matching its exact value or the start of it, with an importance. On a field's page, **Match however it's typed** opens this form with the choice made. Once a way to match exists, the row links to it. [Searching codes](searching-codes.md) walks through it.

A field's page only offers what its index's backends use. **Language**, **In another language**, **Word handling**, **Match while typing** and **Ignore accents** work on every built-in backend. **Search engine options** show on Elasticsearch, OpenSearch, Solr, Typesense and Meilisearch. When the code sets a language or word handling that the backend ignores, the page says so in one sentence instead of showing the control. Saving the page keeps such settings as they are.

### Adding fields

**Add a field** adds fields that aren't in the code. It lists the information your [attribute sources](../guides/fields.md#fields-added-without-code) produce in the first 100 items, with how often each appears, example values and a guessed type. Tick the ones to add. A ticked one shows its name, its name in the code and whether an item has several values, to change before adding.

Some changes apply at once: importance, names, and whether visitors find items by a field. Changes to what is stored need a rebuild. That includes adding a field, changing a language and turning on narrowing. The overview offers the rebuild.

The page warns you when the code has changed a value that a setting overrides. It also warns when a setting is for a field the code no longer has, and when an added field no longer fits. Every process reloads the settings within a second of a change, as long as the processes share a cache. See [`SEARCH_COORDINATION_CACHE`](../reference/django/settings.md#search_coordination_cache).

### Value groups

A field's **Value groups** show several values as one. For example, "navy", "marine blue" and "sky blue" can show as a single **Blue** to tick.

Each group has a label, an optional swatch colour, a list of exact values and a list of words. A value goes to the group that lists it exactly. Otherwise it goes to the first group whose words it contains as a whole word.

The editor lists every value with its count and the group it lands in. Values without a group are highlighted, with an **Add to…** menu.

**Suggest groups** proposes groups. For colour values it proposes colour families. For any field it merges spelling variants, such as "XL", "xl" and "X-L".

Groups are stored with the items, so changing them needs a rebuild.

### How values look

A field's values can show with a label, a colour, an image or a symbol on every search page. These changes don't need a rebuild.

Rules can fill in the looks for every value: **Colours from colour names**, **Flags from country codes** and **Flags from language codes**. A look you set by hand for one value wins over a rule. In code, the same rules are `sift.ColourNames()`, `sift.Flags()` and `sift.Flags(languages=True)`. See [How values look](../guides/facets.md#how-values-look).

## Search pages

**Search pages** lists the pages visitors search on. These are each index's standard search page, made from the fields' settings, plus the forms written in code that are [manageable](search-pages.md#let-admins-adjust-a-form). Opening one shows its builder, with its filters in order and a live preview with real counts.

In the builder you can:

- drag filters to reorder them, or use their arrow buttons
- set a filter's heading, hide it from the page, and change how many values it lists
- use value groups or ranges
- pick how it shows its values: checkboxes, one checkbox for yes/no fields, a dropdown, or stars for ratings
- pick the kind of search the search box reads with, and whether the last word typed also matches as the start of a word
- add a filter list or a range on another field with **Add a filter**

**Ranges** turn a number or date filter into named ranges to tick. The builder shows live counts for each range and suggests ranges from the values, such as "4★ & up", one range per year, or round price bands.

**Where the page changes** adds rules that apply on some pages only. For example, "when the topic is travel, show region first and hide author". The rules read the page's [context](search-pages.md#category-pages) and what the visitor ticked. **Add a rule** adds a row, and a rule's trash button removes it when you save.

For items made of parts, such as a product's sizes and colours, **Filters on parts of an item** says whether ticking "red" and "M" finds a red M, or an item with something red and something M.

Filters that the page's code fixes show a lock and "Fixed by your developer", and can't be edited.

Changes apply when you save, without a rebuild. Settings you leave empty stay as your developer set them up.

### Search suggestions

Each search page has a **Search suggestions** tab next to **Filters and sorting**. It sets up the list that drops down under the search box while visitors type: whether it suggests searches and items, how many of each, and how each item looks, built from lines such as a picture, the name, the brand and the price. A preview beside it shows the list as visitors get it, before you save. The **Search preview** shows the same list under its own search box. See [Search suggestions](search-suggestions.md).

## Ranking and synonyms

The **Ranking and synonyms** section has a **Try a search** box at the top. It shows what a search becomes before the engine receives it: synonyms added, ignored words left out, and pinned results that apply. Where the index has languages, pick the language to try it in.

Under it are four tabs.

**Field importance** lists the fields the search box looks in, each with its importance. Change it with the − and + buttons, or type it. A field of exact values also says how it matches: **Exact value** or **Start of the value**. **Add a field** adds a field, and a field's trash button takes it out. Saving here makes the search box's [search profile](../guides/relevance.md#search-profiles) the admin's, which replaces the code's. **Fine-tune how each field matches** opens that search's page.

A search's page lists its fields with their importance and how each matches what visitors type: its words in any order, while typing, despite typos, or the words in this order. A field of exact values matches its exact value or the start of it. Meilisearch and Typesense read such fields as words, so there they get the choices of text. Matching despite typos is offered only when one of the index's backends forgives typos. **Compare results** shows the first results as saved and with your changes, side by side, and marks the results that moved. It starts with the search visitors make most often, or with a word from the first item's title when nothing is recorded, and you can type your own. A search's name and description are under **Advanced**.

Under **Words**, **Words a result needs** says how many of the words visitors type a result must contain: any of them (best matches first), all of them, all but one, or three in four. The last two aren't offered on Meilisearch and Typesense, which can't count words. **Leave out words when nothing matches** searches again without the last word when nothing has enough of them, so "blue linen shirt xl" still shows the blue linen shirts. Both apply to fields matched by their words, not to those matched while typing.

**Synonyms** lists the rules for this search index and those for all search indexes. A rule shows its words as chips: "tv · television · telly" means each finds the others, and "film → movie" means a search for "film" also finds "movie", but not the other way. **Yes** and **No** turn a rule on and off at once, the pencil edits it, and the trash button deletes it. To add synonyms, type the words that mean the same, pressing Enter or a comma after each. **Only one way?** asks for the words searched and what they also find instead. A rule applies to this search index unless you pick all of them, and, where the index has languages, to every language unless you pick one. It can have a note for other editors.

**Ignored words** lists the words left out of this index's searches, as chips: one list for every language and, where the index has languages, one per language. Words ignored in all search indexes show under them.

**Typos** says which typos searches forgive, so "lmap" still finds lamps: the letters a word needs before one typo and before two, whether words with digits may have typos, and words kept exact, such as brand names close to common words. Until you save, the tab shows what the index's engine does on its own. The rules apply to fields set to match **Despite typos**, and the tab says when no search does yet. Meilisearch forgives typos in every search, and gets the new rules at once. Typesense can't keep words exact, so that setting isn't offered there. **Undo changes** goes back to the rules your developer set (`Meta.typos`), or to the engine's own. They're stored as `TypoRules`, one per index. The tab shows only where one of the index's backends forgives typos.

**Other kinds of search** lists the index's other searches, such as the one that suggests while visitors type, with their fields and importance. **New kind of search** adds one. Search pages pick which one their search box uses.

Changes apply at once. On Meilisearch, Typesense and Solr, new synonyms and ignored words are pushed to the engine.

## Move up or down

**Move up or down** lists the rules that put some items higher or lower in the results, without pinning them one by one: "in stock first", "sale items lower", "this brand a little higher". Each rule is a sentence, such as "In stock is yes", with how far it moves the items. The list has a **Yes** and **No** switch per rule, a pencil to edit it and a trash button to delete it. **New rule** adds one. Changes apply at once, without a rebuild.

A rule's page has four parts, and a preview beside them:

| Part | What you set |
|---|---|
| Which items | One to five conditions that must all be true of an item. Pick a field, how to compare it and the value. |
| Which way | **Much higher**, **Higher**, **Lower** or **Much lower**. |
| For which searches | The words visitors type, and **Where** it applies. Leave all empty for every search, category pages included. |
| When | Whether it's in use, a start and an end date, and a note for other editors |

Conditions look at the fields visitors can narrow results by. How a field is compared depends on what it holds:

| Field holds | Compared as |
|---|---|
| Exact values, such as a brand | is, is not, has a value. Type to pick from the values items really have. |
| Yes or no | is yes, is no |
| A number | is at least, is at most, is between, has a value |
| A date | is in the last (a number of days), is before, is after, has a value |

"In the last 30 days" counts whole days, so the search keeps its place in the result cache until midnight. Dates must fall between 1900 and 2200. Write numbers without thousands separators: `1000`, not `1,000`, and a comma or point only for a fraction. The page says what to change when a value doesn't fit.

The four choices of **Which way** multiply the item's relevance by ×5, ×2, ×0.5 and ×0.2. To use another number, open **Advanced** and type an **Exact strength**: above 1 moves items up, below 1 down. ×1 changes nothing, so it's refused. The items move, but a much better match can still come first. On Typesense, a rule only orders the items that match equally well.

**For which searches** works like [pinned results](#pinned-results). **Search** is what visitors type, ignoring capitals and punctuation, and **Exactly** or **Contains** says whether it must be only those words, or those words in order among others. It compares the words as typed, before synonyms. **Where** limits the rule to a category's pages, or to searches with one value of a filter ticked, such as "Section: travel". Leave **Search** empty and the rule applies to every search, and to pages without search text.

All the rules that apply to a search count, and their factors multiply. They apply to searches ordered by relevance. A search that visitors sort by a field, such as price, keeps that order.

**What visitors see** compares real results without the rule and with it as the page stands, saved or not. Type a search to try it on, or leave it empty to try the page without search text. The items the rule moves are marked, and the preview says how many items match, and when the search doesn't use the rule. When the rule moves nothing in the first results, it says so, and you can try another search.

A rule that can't work says so, in the list and at the top of its page, with the reason. It does nothing until fixed, the other rules keep working, and visitors' searches don't fail. If the search engine still refuses a search because of a rule, sift logs it and runs the search without the rules. For example:

- its field is gone from the index, or visitors can no longer narrow results by it,
- it waits for a rebuild, because the field isn't stored for narrowing yet,
- the search engine can't move results by this.

Some engines take only a few rules in one search. Meilisearch and Typesense count at most 5, the first in the list that are for the search, and a banner says when more are active.

The section needs an engine that can boost by a condition, and an index with at least one field visitors can narrow by. Viewing it needs `django_sift.view_indexjob` and `django_sift.view_rankingrule`. Changing it needs the add, change and delete permissions of ranking rules (`add_rankingrule`, `change_rankingrule`, `delete_rankingrule`). See [Permissions](#permissions).

In code, the same rules are `ranking_rules.rules.use(...)`. See [Ranking rules](../guides/relevance.md#ranking-rules). Setting a source of your own replaces the console's rules.

## Pinned results

Each index's **Pinned results** section lists its [curations](../guides/relevance.md#curations): results picked by hand for a search. For each it shows the search it's for, what it pins and hides, when it applies, and whether it's active.

A page of pinned results is in four parts:

| Part | What you set |
|---|---|
| Where it applies | The search, matched exactly or contained in what visitors type. Leave it empty for pages without a search. **Where** limits it to one value of a field, such as a category's pages. **Send visitors to** sends the search to a page instead of showing results. |
| Pinned and hidden | Find items by searching, then pin or hide them. Drag pinned items into order. |
| When | Whether it's in use, a start and an end date, and a note |
| What visitors see | A preview that includes unsaved changes, as if they applied now |

A search sent to a page, for example "returns" to `/help/returns/`, makes search views answer with a redirect, and JSON views answer with `{"redirect": url}`. Set `follow_redirects = False` on a view to turn redirects off.

**Try a search** and Insights can also pin or hide a result for a search in one click. In **Try a search**, each result shows its title, a snippet and up to four of its values, with buttons to pin it to the top or hide it. **More, and why it ranks here** shows the rest of its values, its match score and everything stored for it. The results come 20 at a time, so you can pin a result that comes further down. A pinned result shows "Pinned" instead of its match score.

Under the results, **For developers: how this search ran** opens the plan of the search on the page: what it looks for, its filters, boosts and order as the page built them and as they ran, after synonyms, ignored words and other rules. It also says which engine ran it, what the engine did itself, what sift did for it, and anything to know about the ranking or the engine's limits. Words show as `w1`, `w2`, and filter values are left out. The plan comes from the search that already ran, so opening it searches nothing. It needs the same [permission](#permissions) as the rest of **Try a search**. [Explaining searches](../guides/explaining-searches.md) tells how to read it, and how to get it in code.

## Word handling

Word handling decides which searches find which text: whether "running" finds "run", "Zoë" finds "zoe", or "e-mail" finds "email". In code and in the engines it's an analyzer. Each text field uses one, and you pick it on the field's page in **Fields**. Changing it needs a rebuild.

Open **Word handling** in the sidebar to try a recipe. Elasticsearch, OpenSearch and Solr apply it themselves. On the other built-in backends sift applies it in Python. See [Text fields](../guides/fields.md#text-fields) for the costs and limits.

**Match inside words** finds parts of compounds: "kast" finds "boekenkast". It stores every piece from 3 to 8 letters long by default, plus the whole word. A ten-letter word can add 33 pieces. Use this on short fields such as names or codes, and rebuild after changing it. Unlike **Prefixes**, it can match anywhere in a word. Use separate variants if you need both.

On Elasticsearch and OpenSearch, the preview of stored words for recipes containing **Match inside words** runs in Python. Its stemming and stopwords can differ from the engine's.

The page starts with **Try it**. Type some text and a search for it, and pick up to three to compare. For each one the page says whether the search finds the text, and shows the words the text is stored as and the words the search looks for. **Step by step** shows the words after every step. The try-out runs on a real engine, and starts with an example until you type your own.

**Built in** lists the ready-made ones: standard, names, language, search as you type, and exact value. Each says what it's good for, with an example search, and the fields that use it. **How it works** lists its steps.

**Your own** lists those made for the site. To make one, copy a built-in one with **Copy to change**, or start with **Make your own**. The steps are lowercasing, ignoring accents, leaving out common words, word endings, word starts for search as you type, word parts, and length limits. The word parts step makes "40W", "40 W" and "40-w" match each other.

## Permissions

The console uses Django's permissions:

| Permission | Allows |
|---|---|
| `django_sift.view_indexjob` | Viewing the console: the index pages and the rebuild history |
| `django_sift.add_indexjob` | Rebuilding, refreshing, preparing storage and removing all items |
| `django_sift.use_search_preview` | **Try a search**, which shows everything stored for every item |
| `django_sift_analytics.view_searchqueryday` | **Insights**. What people type can be personal, so this permission is separate. |
| `django_sift.view_analyzer` | The **Word handling** section, together with `view_indexjob` |
| `django_sift.view_rankingrule` | The **Move up or down** section, together with `view_indexjob` |
| The add, change and delete permissions of each model | Editing fields, search pages, search suggestions, word handling, kinds of search, synonyms, ignored words, rules that move items up or down and pinned results |

Superusers have every permission. Other users see the pages they can view but not change as read-only, with a line saying which permission they'd need.

## See also

- [Searching codes](searching-codes.md)
- [Languages](../guides/languages.md)
- [Relevance](../guides/relevance.md)
- [Popularity](popularity.md)
- [Analytics](analytics.md)
- [Search pages](search-pages.md)
- [Search suggestions](search-suggestions.md)
