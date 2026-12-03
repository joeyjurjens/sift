# Setting up search with an assistant (MCP)

django-sift has [MCP](https://modelcontextprotocol.io) tools, so an assistant such as Claude can help set up search on your project. It can look at the indexes and what the documents contain, try analyzers on real text and run searches. Users with the permissions for it can also change the configuration the [admin](admin.md) edits, and rebuild indexes.

The tools are served by [django-mcp-tools](../../packages/django-mcp-tools/README.md). It provides one endpoint on your site, with OAuth through django-oauth-toolkit, so Claude's connectors and other clients log in as a user of your site. Each user gets the tools their Django permissions allow.

```sh
pip install "django-sift[mcp]"
```

Set up django-mcp-tools as [its README](../../packages/django-mcp-tools/README.md#setting-up) describes: add `oauth2_provider` and `django_mcp_tools` to `INSTALLED_APPS`, mount the URLs and migrate. django-sift's tools are found on their own.

Then use it from a client:

- **Claude (connectors) and other remote clients:** add `https://your.site/mcp`. The client sends you to log in and allow access.
- **Claude Code on your machine:** run `claude mcp add sift -- python manage.py mcp_stdio --user <you>`, which uses your user's permissions, without OAuth.

Then ask for things like "product codes should match without the dashes", "make the colour attribute a facet" or "why doesn't 'running shoe' find anything?".

## Tools and the permissions they need

The permissions are the ones the admin uses for the same pages, so a user's assistant can do what they can do in the admin.

| Tool | Does | Needs |
|---|---|---|
| `sift_list_indexes` | every index, its backends, document counts and pending changes | view index jobs |
| `sift_describe_index` | the effective fields: types, flags, labels, languages, analyzers, and whether each comes from the code, the admin or an added field; drift between the two | view index jobs |
| `sift_list_analyzers` | tokenizers and steps with what each does, the built-in analyzers with what they're good for and an example, and yours | view index jobs |
| `sift_try_analyzer` | text, and a search, through an analyzer on a real engine: the tokens after each step, whether the search finds the text, and which tokens are missing. Takes an analyzer's name, or steps to try without saving | view index jobs, and a backend with custom analysis |
| `sift_sample_attributes` | the keys an index's attribute sources find on its documents, with examples, a guessed type, and whether a field already reads each | also "use sandbox" (it shows document data) |
| `sift_list_values` | a keyword field's raw values with counts and the group each lands in, under the current groups or ones to try, and the facet they make | also "use sandbox" |
| `sift_search` | a search as the admin's sandbox runs it: text, form values (facets, ranges, sort) and filter lines; hits with their documents, and facets | also "use sandbox" |
| `sift_configure_field` | change some of a field's settings, what the index stores and how, leaving the rest; `"default"` or `""` go back to the code's. Includes [value groups](admin.md#value-groups) for keyword fields | also add, change and delete field configurations |
| `sift_list_forms` | the search forms visitors use (the default form and manageable code forms), with their entries | view index jobs |
| `sift_configure_form`, `sift_add_to_form`, `sift_remove_from_form` | adjust a form's entry (label, shown, order, facet size, [buckets](admin.md#buckets), grouped or raw values, widget and its options, the search box's profile), add a facet or range on another field, or remove one | also add, change and delete search form settings |
| `sift_set_form_rules` | replace a form's rules: entries shown, hidden, moved or relabelled where a value is picked or the page is about it ("when category is shoes, show size") | also add, change and delete search form rules |
| `sift_list_profiles`, `sift_configure_profile` | what each kind of search reads (fields, weights, matching); set one, add one, or go back to the code's | listing: view index jobs; changing: also add, change and delete search profiles |
| `sift_add_field`, `sift_add_variant`, `sift_remove_added_field` | add a field read from an attribute source, store a field's value another way (a variant from a recipe: exact, as you type, without accents, product codes, its words, another language), or remove one | the same |
| `sift_save_analyzer` | create or replace an analyzer of your own | also add and change analyzers |
| `sift_run_index_job` | set up, update or rebuild an index on a backend, as the admin's buttons do, recorded as the user's job | also add index jobs |

## What to expect

- **It changes what the admin changes.** Changes are written to the same rows as the admin's Fields tab and Analyzers pages, through the same code, so they show up there and can be undone there. It never edits your code.
- **Saving doesn't touch the engines.** Changes to analyzers, languages and added fields need a rebuild, and `sift_describe_index` lists them as pending, as the admin's index page does. Labels, facets and form order apply at once.
- **Clearing is left out.** No tool removes documents from an engine.
- **Read-only access** is a user with "view index jobs", and "use sandbox" if they may see document data.
