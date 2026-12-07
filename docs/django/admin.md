# Admin

Run `manage.py migrate` once. The Django admin then gets a **Sift** section:

| Page | For |
|---|---|
| **Search indexes** | the search console's home: [every index](#index-pages) with its health per backend, what's waiting for a rebuild or failing to sync, and links to the rest |
| an index's pages | **Overview**, **Search preview**, **Fields**, **Search pages** and **Insights**: see [below](#index-pages) |
| **Analyzers** | [how text becomes tokens](#analyzers): steps explained, presets, and a “Try it” panel |
| **Index jobs** | the history of every run: status, documents written, duration, errors, who started it |
| **Pending index changes** | task mode's outbox: changes waiting to sync, failures with their errors, "Retry now" |
| **Synonym rules**, **Stopword lists**, **Curations** | the same rows the console's **Relevance** and **Merchandising** sections edit, kept as lists for bulk changes; hidden from the admin index |
| **Search queries** | [search analytics](#search-analytics) as a list; an index's **Insights** page reads them better |

## Index pages

The search console runs inside the admin's frame: its home lists every index, and each index has these sections:

- **Overview**: per backend, its documents, what it can do (natively or emulated by sift), **Set up / Update / Rebuild / Clear**, and the recent jobs.
- **Search preview**: search as visitors do, on any search page, with readable results, why each ranks where it does, what the admin's rules changed, and pinning or hiding a result for a search.
- **Fields**: the [field editor](#managing-fields).
- **Search pages**: the [search pages builder](#search-pages).
- **Relevance**: what each kind of search reads (fields, weights, how each matches), [synonyms and stopwords](#relevance) edited in place, and **Try a search** to see what a search becomes.
- **Merchandising**: hand-picked results per search ([curations](../relevance.md#curations)): a list with what each does and when, a page per curation with a document finder and a preview of what visitors get.
- **Insights**: what visitors search for and what found nothing ([search analytics](#search-analytics)).

On every page, a button says when changes wait for a rebuild, with a **Rebuild** per backend, and warnings show where the configuration and the code have drifted apart. **Index jobs** is the history of every run: status, documents written (updated during the run), duration, errors and who started it.

Jobs run as Django tasks when the tasks framework is available (Django 6+, or the `django-tasks` backport), so a configured worker runs long rebuilds in the background. Otherwise they run during the request. From code, `django_sift.indexing.jobs.start_job(index, alias, "rebuild")` records and runs a job the same way.

## Managing fields

Code defines an index: which objects, which fields, how values are read. An index's **Fields** tab adjusts what it stores and how, and adds fields, without changing code. Code stays the default. How search pages present the fields is set per page, under [Search pages](#search-pages).

**The fields list** shows every field, from the code or added here, with its type, what it's used for (searched, filter, facet, sort), and whether it's customized, added, a variant, or waiting for a rebuild. **Open a field** for its page:
- **Searched, Filter, Facet, Sort**: "Default (yes)" keeps what the code says (shown in brackets); "Yes" or "No" overrides it.
- **Label**: the name people see, e.g. a facet's heading.
- **Boost**, **[Language](../indexes.md#labels-and-languages)** and **Analyzer**, for text fields.
- **Value groups** and **how values look**, for keyword fields: [below](#value-groups).
- **Variants**: the same value stored other ways, each for another kind of search. Pick a recipe: **Exact value** (exact filters, A–Z sorting), **As you type**, **Without accents**, **Product codes**, **Its words** (a keyword searched as text), **In another language**. Each says what it's for and shows what it would store for a few of the field's own values (normalized exactly for **Exact value**; the engine's tokens where it applies analyzers), and a search box shows which of them a typed search finds. Where it relies on per-field analysis your engines lack, it says it's matched the engine's own way. A searchable variant has a **Use in “As you type”** button, which adds it to the `autocomplete` profile, matching the start of words, keeping what that reads already. A variant gets its own page; a [search profile](#relevance) decides which searches read it. Variants in the code (`Field(variant_of=...)`) show there too.
- **Reset to code**, **Remove** (added fields and variants), and **Engine options** for experts.

**Adding fields from attributes.** **Add a field** lists the attributes the index's [attribute sources](../indexes.md#attributes-fields-added-without-code) have in its first 100 documents, with how many documents have each, example values and a guessed type. Tick the ones to add and adjust their name, label and type: they become filterable facets (text fields: searched), adjustable on their pages afterwards.

**When changes apply.** Boosts, labels and which fields are searched apply at once. Other changes, such as an added field, a language, or making a field filterable, change what's stored, so they apply after a rebuild: a banner on the index's page lists them per backend ("size: added", "category: filterable changed") with a **Rebuild** button. Rebuilds and updates, here or with `manage.py sift`, record the configuration they applied.

**Staying in sync with the code.** The index's page warns when:
- the code changed a value a setting overrides ("the code changed facetable from no to yes; this setting still says no"). Keep your value or set it back to Default; saving records the code's current value;
- a setting is for a field the code no longer has;
- an added field or variant no longer fits the code (its source or field was removed, or a code field took its name). It's left out of the index rather than breaking searches.

Changing fields needs permission to add, change and delete field configurations (`FieldConfig`, one row per field the admin configured or added); others see the pages read-only. Settings are cached per process and reloaded within a second of a change, in every process.

## Search pages

The **Search pages** section lists the forms visitors search with: the index's default form (generated from its fields, used by views with an `index` and no form class), then the forms written in code whose author made them [manageable](forms-and-views.md#managed-forms-adjusted-in-the-admin). Each shows its filters, and how many of its entries were adjusted or added here.

Opening one gives its builder: the entries in the order visitors see them, and beside them a **preview** of the page's filters with real values and counts from the engine. The preview follows every change before it's saved, a filter being added included, so you see what a change does first; tick values or search in it to try the page.

- **Order**: drag an entry, or use its arrows (keyboard), to move it. Without JavaScript each entry has a position number instead.
- Open an entry for its settings:
  - **Label**: empty keeps the code's (shown greyed).
  - **Shown**: untick to leave it out.
  - **How many values**, for facets; **Value groups**, for keyword facets with [value groups](#value-groups): the groups, or each raw value; **Buckets**, for number and date entries ([below](#buckets)).
  - **Shown as**: the widget that lists its values, among those that fit the field (checkboxes, one checkbox for a yes/no field, a dropdown, stars for rating buckets, or one the project registers). The widget's own options follow: for checkboxes, **Shown at first** (values before a "Show more") and **Search box** (a box to find values the list leaves out; by default when the list is cut short). Options the code sets show as placeholders.
- Entries the form's code **locks** (🔒) are shown, not editable.

**Add a filter** adds a facet, or a minimum-and-maximum range, on another index field; such entries can be removed again. Changes apply at once on saving, without a rebuild. Settings left empty follow the form's code, so changes to the code still arrive; a project that subclasses a manageable form in code keeps them. **Try it in the search preview** opens the page in the Search preview section to search with it.

Changing pages needs permission to add, change and delete search form settings; others see them read-only.

### Buckets

A number or date entry's **Buckets** button opens an editor in the entry, for named ranges shown on configured search pages as checkboxes with counts ("4★ & up (136)", "Under 200 (146)") instead of minimum and maximum inputs.

- **Rows of label, from and to.** "From" is included and "to" isn't; leave either empty for an open end. A row without a label is named from its bounds ("Under 200", "200 – 400", "4 & up").
- **Live counts.** As you type, each bucket shows how many documents fall in it, from the engine, with a bar. The editor also gives the field's range of values ("from 2.5 to 5 in 358 documents") and warns when documents fall in no bucket, so ticking buckets would never find them. For "& up" buckets, which nest, it says so as information instead.
- **Suggest from the data.** Ratings (values within 0–5) get "4★ & up", "3★ & up" and "2★ & up". Dates get a bucket per year (or decade). Other numbers get round bands ("Under 200", "200 – 400", "400 & up") with empty ones merged into their neighbours. Adjust the result, or start over.
- **Facets.** Buckets count values, so the field has to be a facet: set Facet to Yes on the Fields tab (that needs a rebuild). The buckets themselves apply as soon as you save.


### Value groups

A keyword field's **Value groups** button, on the Fields tab, opens an editor for showing several raw values as one, the way shops show "navy", "marine blue" and "sky blue" as one **Blue** checkbox.

- **Groups**, each with a label, an optional swatch colour, exact **values** and **words**. A value goes to the group that lists it exactly, or else to the first group whose words it contains as a whole word: "blue" catches "navy blue" and "Blue-grey", not "blueberry". Case and spacing don't matter. Values in no group stay as they are, so nothing disappears from the facet.
- **Every raw value**, with its count and the group it lands in, as the index will group it: the server does the matching. Ungrouped values stand out, with an **Add to…** menu (or **New group**). Filter the list, or show only the ungrouped ones.
- **What visitors see**: the facet the groups make, with swatches and counts.
- **Suggest groups.** When the values are colours, colour families with swatches (Blue for blue, navy, marine, teal…; Red for red, burgundy, ruby…), using only the words the values use. For any field, spelling variants of one value ("XL", "xl", "X-L") under the commonest.
- **When it applies.** Groups are stored with the documents, so counts are exact (a product in navy and sky blue counts once under Blue); after saving, the index's page offers the rebuild. The default form then offers the groups in the field's facet, under the field's own name (`?color=Blue`); other forms choose groups or raw values per facet, under Search pages.


### How values look

A keyword field's page also sets what visitors see for each value, on every search page, at once and without a rebuild:

1. **Worked out for every value**: sources that give every value a look by a rule, each shown as a card with what it gives this field's own values. **Colours from colour names** ("Sky blue", "Burgundy"), **Flags from country codes** ("NL" 🇳🇱) and **Flags from language codes** ("nl" 🇳🇱, "en" 🇬🇧, "pt-BR" 🇧🇷). Country and language codes differ ("sv" is El Salvador as a country, Swedish as a language), hence two. Flags are emoji: no files, but Windows shows them as two letters; use images for pictures.
2. **Set by hand**, per value: a label, a colour, an image, a **symbol** (an emoji shown before the label: ⭐, ♻, a flag). What a source gives shows as "auto"; a value set by hand wins.

**As visitors see it** shows the field's facet on the index's search page (its widget, real values and counts) with the looks as they stand, unsaved changes included. Checkboxes show colours, images and symbols; dropdowns, which can only hold text, show the symbol before the label. In code: `sift.Symbols({...})`, `sift.Flags()`, `sift.Flags(languages=True)`.

## Relevance

Each index's **Relevance** section has:

- **Try a search**: type a search and see what it becomes before the engine gets it: words synonyms add, stopwords left out, and curations it triggers.
- **What searches read**: each kind of search (the index's [search profiles](../searching.md#search-profiles-what-each-kind-of-search-reads): text search, as you type, and any of its own), the fields it reads with their weights and how each matches. Open one to change its fields, weights and matching, with some text's results compared **as saved** and **with your changes** side by side; **New kind of search** adds one. A profile set here replaces the code's of the same name; **Back to the code's** forgets it. A search page's builder picks which profile its search box reads.
- **Synonyms**: the rules for this index and those for every index, each with what searches become; add, edit, turn off or delete one in place. Invalid rules are refused with the reason.
- **Stopwords**: this index's own, edited as words; those for every index are listed.

Changes apply at once, without a rebuild; engines that apply synonyms or stopwords themselves (Meilisearch, Typesense) are given the new ones. Editing needs the synonym rules' and stopword lists' own permissions.

## Merchandising

Each index's **Merchandising** section lists its [curations](../relevance.md#curations): the search each is for, how many documents it pins and hides, its schedule, and whether it's active, scheduled, ended or off. **New curation**, or opening one, gives its page:

- **Where it applies**: the search, and whether it matches exactly or any search containing it; empty for pages without search text. **Where** limits it to one value of a field (a category's pages). **Redirect to** sends the search to a page instead.
- **Pinned and hidden**: find documents by searching the index (curations left out, so hidden ones stay findable) and pin or hide them; drag pinned ones into order, or move them with their arrows.
- **When**: on or off, an optional start and end, and a note.
- **What visitors see**: the first results where it applies (the search, on the value's pages) with the curation as it stands, unsaved changes included, as if it were active now.

Changing curations needs permission to add, change and delete them; viewing needs permission to view them.

## Analyzers

When a document is indexed, and again when someone searches, text is cut into words and each word goes through steps: lowercased, stripped of accents, stemmed, turned into prefixes. What comes out are **tokens**, and a search finds a document when their tokens meet. An analyzer is that recipe, so it decides what "matches" means.

The console's **Analyzers** section (from the console's home, for every index) shows:
- **What each engine does** with them: Elasticsearch, OpenSearch and Solr apply them; the other engines analyse text their own way and ignore them. Per backend it also says whether synonyms and stopwords run in the engine or sift rewrites the search.
- **Try them**: text as stored and a search, through up to three analyzers side by side on a real engine, the tokens after every step, and where the search meets the text. The address keeps the try-out, to share it.
- **Yours** and **Built in**, each with its steps and the fields that use it. A built-in one is copied to change it.

An analyzer's page edits it: what it's called, how text is cut into words, and its steps in order (added, moved, removed, each showing only the options its kind takes), with the try-out running on the unsaved steps. Each analyzer has:
- **Split text into**: words (the usual), at spaces only (keeps codes like "AB-12/3" together), or the whole value as one token.
- **Steps**, in order, each explained on the page with an example: lowercase, ignore accents, leave out stopwords (per language), stemming (per language), prefixes for search as you type, split and join word parts (so "40W", "40 W" and "40-w" meet), leave out short or long words, remove repeats.
- **Presets** to start from, each with what it's good for and an example the engines are tested against:

  | Preset | Good for | Example |
  |---|---|---|
  | Standard | short text searched by whole words | "jacket" finds "Blue Denim Jacket" |
  | Names | people, places, brands, typed without accents | "zoe saldana" finds "Zoë Saldaña" |
  | Language | prose: articles, descriptions, reviews | "run shoe" finds "Running shoes for the winter" |
  | Search as you type | search boxes that find results while typing | "wire head" finds "Wireless headphones" |
  | Exact value | tags, colours, e-mail addresses | "dark grey" finds "Dark Grey", but "grey" doesn't |
  | Product codes | SKUs and model numbers | "wd40" finds "WD-40 Spray" |

  Presets are built in: a field's Analyzer menu offers them as they are, under **Built in**, with nothing to create. Start from one only to change its steps; the copy is called `my_<preset>` (built-in names are reserved, so the two never clash on an engine). An analyzer's admin change form links to its console page to try it.

**Try it.** Type text as it would be stored (a product name) and a search: the tokens after every step, for both, with the stored tokens the search meets marked. It runs on a backend with custom analysis (Elasticsearch, OpenSearch or Solr), without needing an index. The admin's Analyzers list stays, for bulk changes.

Steps for stored text only (prefixes) aren't applied to searches, so "lam" finds "lamp", while "lamp" doesn't also match everything that starts with "la".

**Using one.** On an index's [Fields tab](#managing-fields), text fields have an **Analyzer** column: built-in analyzers first, then yours. Choosing one, or editing an analyzer a field uses, needs a rebuild, which the index's page offers. Elasticsearch and OpenSearch get it as a custom analyzer named `sift_<name>` (plus `sift_<name>_search` when searches skip steps); Solr as a field type named `sift_an_<name>_<digest>`, whose search side also reads the managed synonyms and stopwords. Other engines have no custom analysis: there, use a field's [language](../indexes.md#labels-and-languages).

## Permissions

| Permission | Allows |
|---|---|
| `django_sift.view_indexjob` | viewing the index pages and job history |
| `django_sift.add_indexjob` | running set up, update, rebuild and clear |
| `django_sift.use_sandbox` | the **Search preview**, which shows every stored field of every document |
| the models' own add, change and delete permissions | editing what they store: fields (`fieldconfig`), search pages (`formsetting`, `formrule` and `formpicking`), analyzers, search profiles, synonym rules, stopword lists, curations and suggested searches. All of a page's permissions are listed in `django_sift.console.access` |

Superusers have all of them.

## Search analytics

```python
SEARCH_ANALYTICS = {"enabled": True, "retention_days": 90}
```

With analytics on, each index's **Insights** page shows what visitors search for over the last 7, 30 or 90 days, against the period before:

- **Searches, different searches, the share that found nothing, and click-through** (clicks per hundred searches, and how far down the clicked results were), with the change on the period before.
- **Searches per day**, as columns whose top part found nothing, with the numbers as a table.
- **Searches that found nothing**, most often first. Each is searched again when you open the page, so it says whether it **finds results now** (a synonym or a new product fixed it) or **still nothing**, and which of the admin's rules already apply to it. **Try it** opens it in the search preview, where you can pin results for it; **Add synonyms** opens a prefilled synonym rule.
- **Most searched**, with each search's trend, how often it found nothing, its click-through and where its clicked results were: a low click-through, or clicks far down, says the best results aren't on top.

Seeing it needs the permission to view search queries, since what people type can be personal. The admin's **Search queries** list has the same rows, all time.

- **What's counted:** first pages of text searches from the search, JSON and DRF views. Paging through results counts as one search, and autocomplete keystrokes aren't counted. On a live search page (sift.js), searches made while typing aren't counted either ("cop", "copp"): sift.js reports the search once it stays put for a moment, so each counts once.
- **Suggestions as people type:** the autocomplete also offers searches people made (`searches` in its JSON; sift.js lists them first). Only searches made at least `suggest_min_searches` times (5) that mostly found something are offered, since search text can be personal and a search made once mustn't reach others. Insights' **Suggested as people type** lists them: hide one, add your own (a campaign's name), or let one follow the rule again.
- **What people search next:** sift.js sends a visitor's previous search with the next one, within ten minutes, from that tab only; the pair is counted ("couch", then "sofa"), with nothing about the visitor. Refinements ("couch", then "couch cover") aren't counted. Insights lists frequent pairs with how often the first found nothing, each a click from a synonym rule.
- **Fixes for searches that found nothing:** each is searched again, and when it still finds nothing, Insights adds a **did you mean** from the index's spelling, with what that finds, and what people searched next; **Find “…”** opens a one-way synonym rule from the search to it.
- **What's stored:** queries are lowercased, punctuation is removed, and nothing about the visitor is kept.
- **What's stored, per query:** its totals, and a row per day it was searched, for comparing periods.
- **Clicks:** mark each result with its id and position, `<a href="…" data-sift-hit="{{ hit.id }}" data-sift-position="{{ forloop.counter }}">`, on a page sift.js runs (`searchForm`). A click sends a beacon to the search view itself (no URL to add), counted on the search it came from. Only searches already counted get clicks, so made-up requests add no rows; `SEARCH_THROTTLE["click"]` limits them.
- **What searches lead to (conversions):** a click on a marked result is also remembered in the visitor's session (the search, the result, the time; Django's sessions are needed). When the visitor later buys, books or signs up, say so, and it counts for the search that led there:

  ```python
  from django_sift.analytics import conversions

  for line in order.lines.all():
      conversions.record(request, line.product, "purchase", value=line.total)
  ```

  The kind is yours to name (`"purchase"`, `"booking"`, `"signup"`); each counts once per click, for the latest search that led to that object, within `attribution_hours` (24) of the click. A model instance is matched to every index fed by its model; for other indexes pass a document id with `index=`. A button on the result itself, like an "add to cart" in the result card, counts at once with `data-sift-convert="add_to_cart"`; beacons may only send the kinds in `beacon_kinds` (`["add_to_cart"]`), so a forged one can't report purchases. Insights shows the conversion rate and what each search led to, flags searches made often that convert at under half the usual rate, and lists the searches that lead to the most. Counts are per search, kind and day, with nothing about the visitor.
- **Retention:** `manage.py sift prune` (or the `prune_search_queries` task, e.g. daily) removes queries not searched for `retention_days`, and days older than that.

It's off until enabled, because it writes to the database on each search and search text can be personal.

