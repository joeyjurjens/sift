# Admin

Run `manage.py migrate` once. The Django admin then gets a **Sift** section:

| Page | For |
|---|---|
| **Search indexes** | every registered index: backends, document counts, errors, last job, outbox backlog |
| an index's page | three tabs. **Overview**: backends, what each supports, **Set up / Update / Rebuild / Clear**, recent jobs. **Fields**: [every field, edited on one page](#managing-fields). **Try a search**: the sandbox, and **Analyze text** (the tokens a field's analysis makes of some text, on backends that can show it) |
| **Analyzers** | [how text becomes tokens](#analyzers): steps explained, presets, and a “Try it” panel |
| **Index jobs** | the history of every run: status, documents written, duration, errors, who started it |
| **Pending index changes** | task mode's outbox: changes waiting to sync, failures with their errors, "Retry now" |
| **Synonym rules**, **Stopword lists**, **Curations** | [relevance tuning](../relevance.md) |
| **Search queries** | [search analytics](#search-analytics), when enabled |

## Index pages

The index list and each index's page show:

- **Search indexes** lists every registered index with its backends, document counts, backend errors and last job.
- **An index's page** has three tabs:
  - **Overview**: its fields and what each is used for; per backend, what it supports and **Set up / Update / Rebuild / Clear** buttons; the recent jobs
  - **Fields**: the [field editor](#managing-fields)
  - **Try a search**: run text, filters (`field__lookup=value` lines, typed per field), facets and sorting, and see hits, scores, facet counts, timing, the engine request and the raw response
- On every tab, a banner says when field changes wait for a rebuild, with a **Rebuild** button per backend, and warnings show where the configuration and the code have drifted apart.
- **Index jobs** is the history of every run: status, documents written (updated during the run), duration, errors and who started it.

Jobs run as Django tasks when the tasks framework is available (Django 6+, or the `django-tasks` backport), so a configured worker runs long rebuilds in the background. Otherwise they run during the request. From code, `django_sift.jobs.start_job(index, alias, "rebuild")` records and runs a job the same way.

## Managing fields

Code defines an index: which objects, which fields, how values are read. An index's **Fields** tab adjusts what it stores and how, and adds fields, without changing code. Code stays the default. How search pages present the fields is set per page, under [Search pages](#search-pages).

**One table, one Save.** Every field, from the code or added, is a row:
- **Searched, Filter, Facet, Sort**: "Default (yes)" keeps what the code says (shown in brackets); "Yes" or "No" overrides it.
- **Label**: the name people see, e.g. a facet's heading.
- **Boost** and **[Language](../indexes.md#labels-and-languages)**, for text fields.
- **Value groups**, for keyword fields: [below](#value-groups).
- **Remove**, for added fields; **Advanced**, once a field has settings, for engine options.

**Adding fields from attributes.** Below the table, the attributes the index's [attribute sources](../indexes.md#attributes-fields-added-without-code) have in its first 100 documents are listed with how many documents have each, example values and a guessed type. Tick the ones to add, adjust their name, label and type, and save with the rest: they become filterable facets (text fields: searched), adjustable in the table afterwards.

**When changes apply.** Boosts, labels and which fields are searched apply at once. Other changes, such as an added field, a language, or making a field filterable, change what's stored, so they apply after a rebuild: a banner on the index's page lists them per backend ("size: added", "category: filterable changed") with a **Rebuild** button. Rebuilds and updates, here or with `manage.py sift`, record the configuration they applied.

**Staying in sync with the code.** The index's page warns when:
- the code changed a value a setting overrides ("the code changed facetable from no to yes; this setting still says no"). Keep your value or set it back to Default; saving records the code's current value;
- a setting is for a field the code no longer has;
- an added field no longer fits the code (its source was removed, or a code field took its name). It's left out of the index rather than breaking searches.

Changing fields needs permission to change field settings and added fields; others see the tab read-only. Settings are cached per process and reloaded within a second of a change, in every process.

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

The [MCP tools](mcp.md) set buckets too (`sift_configure_form(..., buckets=[...])`).

### Value groups

A keyword field's **Value groups** button, on the Fields tab, opens an editor for showing several raw values as one, the way shops show "navy", "marine blue" and "sky blue" as one **Blue** checkbox.

- **Groups**, each with a label, an optional swatch colour, exact **values** and **words**. A value goes to the group that lists it exactly, or else to the first group whose words it contains as a whole word: "blue" catches "navy blue" and "Blue-grey", not "blueberry". Case and spacing don't matter. Values in no group stay as they are, so nothing disappears from the facet.
- **Every raw value**, with its count and the group it lands in, as the index will group it: the server does the matching. Ungrouped values stand out, with an **Add to…** menu (or **New group**). Filter the list, or show only the ungrouped ones.
- **What visitors see**: the facet the groups make, with swatches and counts.
- **Suggest groups.** When the values are colours, colour families with swatches (Blue for blue, navy, marine, teal…; Red for red, burgundy, ruby…), using only the words the values use. For any field, spelling variants of one value ("XL", "xl", "X-L") under the commonest.
- **When it applies.** Groups are stored with the documents, so counts are exact (a product in navy and sky blue counts once under Blue); after saving, the index's page offers the rebuild. The default form then offers the groups in the field's facet, under the field's own name (`?color=Blue`); other forms choose groups or raw values per facet, under Search pages.

The [MCP tools](mcp.md) list a field's values (`sift_list_values`) and set groups (`sift_configure_field(..., groups=[...])`).

## Analyzers

When a document is indexed, and again when someone searches, text is cut into words and each word goes through steps: lowercased, stripped of accents, stemmed, turned into prefixes. What comes out are **tokens**, and a search finds a document when their tokens meet. An analyzer is that recipe, so it decides what "matches" means.

**Analyzers** in the Sift section lists them. Each has:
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

  Presets are built in: a field's Analyzer menu offers them as they are, under **Built in**, with nothing to create. Start from one only to change its steps; the copy is called `my_<preset>` (built-in names are reserved, so the two never clash on an engine), and its Try it panel offers the example in one click.

**Try it.** Below the steps, type text as it would be stored (a product name) and a search. The page shows the tokens after every step, for both, and highlights the stored tokens the search meets. It runs on a backend with custom analysis (Elasticsearch, OpenSearch or Solr), without needing an index, and uses the saved steps.

Steps for stored text only (prefixes) aren't applied to searches, so "lam" finds "lamp", while "lamp" doesn't also match everything that starts with "la".

**Using one.** On an index's [Fields tab](#managing-fields), text fields have an **Analyzer** column: built-in analyzers first, then yours. Choosing one, or editing an analyzer a field uses, needs a rebuild, which the index's page offers. Elasticsearch and OpenSearch get it as a custom analyzer named `sift_<name>` (plus `sift_<name>_search` when searches skip steps); Solr as a field type named `sift_an_<name>_<digest>`, whose search side also reads the managed synonyms and stopwords. Other engines have no custom analysis: there, use a field's [language](../indexes.md#labels-and-languages).

## Permissions

| Permission | Allows |
|---|---|
| `django_sift.view_indexjob` | viewing the index pages and job history |
| `django_sift.add_indexjob` | running set up, update, rebuild and clear |
| `django_sift.use_sandbox` | **Try a search**, which shows every stored field of every document |
| the models' own permissions | editing synonym rules, stopword lists and curations |

Superusers have all of them.

## Search analytics

```python
SEARCH_ANALYTICS = {"enabled": True, "retention_days": 90}
```

With analytics on, the admin's **Search queries** page lists what visitors search for, most searched first, with how often each query found nothing. Filter it to queries that found nothing: those are where a synonym rule or a curation helps most, and each row links to a prefilled one.

- **What's counted:** first pages of text searches from the search, JSON and DRF views. Paging through results counts as one search, and autocomplete keystrokes aren't counted.
- **What's stored:** queries are lowercased, punctuation is removed, and nothing about the visitor is kept.
- **Retention:** `manage.py sift prune` (or the `prune_search_queries` task, e.g. daily) removes queries not searched for `retention_days`.

It's off until enabled, because it writes to the database on each search and search text can be personal.

