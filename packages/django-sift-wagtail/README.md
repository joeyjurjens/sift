# django-sift-wagtail

django-sift-wagtail makes [sift](https://joeyjurjens.github.io/sift/) the search backend for Wagtail. Your pages and snippets keep their `search_fields`. Wagtail's admin search, choosers, snippet listings, its API and `Page.objects.live().search()` then run on any of sift's backends: Elasticsearch, OpenSearch, Meilisearch, Typesense, Solr, PostgreSQL or SQLite.

The package also adds:

- sift's search console to Wagtail's admin, for synonyms, pinned results and relevance, and analytics of the searches made through sift's own views,
- viewsets whose admin listings and snippet choosers search with sift, for models that have a sift index but no `search_fields`,
- Wagtail's locales as a translation source, so indexes of translated pages and snippets find each visitor's language.

It requires Wagtail 7.4 or later.

## Installation

```bash
pip install django-sift-wagtail
```

This also installs django-sift and [django-sift-modelsearch](https://pypi.org/project/django-sift-modelsearch/). Add the apps and backends to your settings:

```python
INSTALLED_APPS = [
    # ...
    "django_sift",
    "django_sift_modelsearch",  # after django_sift
    "django_sift_wagtail",
]

SEARCH_BACKENDS = {
    "default": {
        "BACKEND": "python_sift.backends.meilisearch.MeilisearchBackend",
        "OPTIONS": {"url": "http://localhost:7700"},
    }
}

WAGTAILSEARCH_BACKENDS = {"default": {"BACKEND": "django_sift_modelsearch.backend"}}
```

Then run `python manage.py migrate` and build the indexes with `python manage.py update_index`.

## Example

Wagtail's own searches need no changes:

```python
BlogPage.objects.live().search("climate")
```

The search console appears in Wagtail's menu as **Search console**, at `/admin/sift/`.

## Documentation

[Setup and how it works](https://joeyjurjens.github.io/sift/wagtail/setup/) covers the setup and how searches run, and [Using sift's API with Wagtail](https://joeyjurjens.github.io/sift/wagtail/sift-api/) covers sift's API on Wagtail's indexes. The full documentation is at [joeyjurjens.github.io/sift](https://joeyjurjens.github.io/sift/). For language models and coding agents, the docs are also available as [llms.txt](https://joeyjurjens.github.io/sift/llms.txt). The [Wagtail set](https://joeyjurjens.github.io/sift/_llms-txt/wagtail-and-django-modelsearch.txt) holds the pages about this package.
