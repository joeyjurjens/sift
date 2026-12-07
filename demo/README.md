# django-sift demo

Two sites in one project, both searching with django-sift:

- **A shop** (`shop/`) that uses most of django-sift: a `ModelIndex` with every
  field type and related models, a search page with facets, a price range,
  sorting, highlights, pagination and autocomplete, the sync and async views,
  the JSON view, the DRF search API and viewset filter, and the admin.
- **A Wagtail journal** (`journal/`): 60 articles whose search is declared with
  Wagtail's `search_fields` only. django-sift-modelsearch makes the sift index
  from them, so Wagtail's admin search, its listings and the site's search page
  all run on sift, and the search console sits inside Wagtail's admin.

```bash
cd demo
uv run python manage.py migrate
uv run python manage.py seed_demo             # 400 products and the journal, indexed
DJANGO_SUPERUSER_PASSWORD=1 uv run python manage.py createsuperuser --noinput --username 1 --email 1@example.com
uv run python manage.py runserver 8100
```

`seed_demo` replaces the shop's products and every Wagtail page; it's safe to
rerun. `seed_journal` seeds the journal alone.

Search runs on SQLite FTS5. To index into Elasticsearch as well, start it from
the repository's `compose.yaml` and point the demo at it:

```bash
docker compose up -d elasticsearch            # or: podman compose up -d elasticsearch
export DEMO_ELASTICSEARCH_URL=http://localhost:59200
uv run python manage.py sift rebuild
```

## The shop

| URL | What |
|---|---|
| `/` | search page (`/async/` is the same page from the async view) |
| `/configured/` | a search page whose form follows the admin's configuration |
| `/json/` | the same search rendered in the browser from JSON |
| `/search.json` | JSON view |
| `/autocomplete/?q=cast ir` | suggestions |
| `/api/search/` | DRF search API with facets, plus django-filter filters (`?min_rating=4.5&ordering=-price`) |
| `/api/products/?q=copper` | DRF model viewset with `SearchFilter` |
| `/admin/` | Django's admin: search indexes, jobs and the search console |

## The journal (Wagtail)

| URL | What |
|---|---|
| `/journal/` | the journal's home, served by Wagtail. Its search box calls Wagtail's own `ArticlePage.objects.live().descendant_of(page).search(q)`, which runs on sift |
| `/journal/<slug>/` | an article: a StreamField body, author, section and topics; the links search by them |
| `/journal/search/?q=train` | the site search: Wagtail scopes it (live articles in the visitor's locale, `sift.in_queryset()`), sift searches, with facets (section, author, topics, featured), a date range, sorting, highlighted fragments and suggestions as you type |
| `/journal/autocomplete/?q=sour` | the suggestions, scoped the same way |
| `/cms/` | Wagtail's admin. Log in with the superuser |
| `/cms/pages/search/?q=train` | Wagtail's page search on sift; it finds drafts too, which the site's search leaves out |
| `/cms/snippets/journal/author/?q=hen` | a snippet listing without `search_fields`, searched with its own sift index (`SnippetIndexView`) as you type |
| `/cms/categories/?q=sci` | a `ModelViewSet` listing, likewise (`ModelIndexView`) |
| `/cms/sift/` | the search console in Wagtail's admin (**Search console** in its menu): the page index made from `search_fields` (`wagtailcore.page`), its fields, the journal's search form, the search preview, synonyms, curations and insights |

Where it's wired:

- `project/settings.py`: Wagtail's apps, then `django_sift`,
  `django_sift_modelsearch` and `django_sift_wagtail`, and
  `WAGTAILSEARCH_BACKENDS` pointing at `django_sift_modelsearch.backend`.
- `journal/models.py`: the page types and their `search_fields`. Related
  fields both searched and filtered (an author's name, topics) become a text
  field and a facetable keyword copy (`author_name`, `author_name_filter`).
- `journal/forms.py` and `journal/views.py`: the search page on
  `index_of(Page)`, the index made from every page type's `search_fields`.
- `journal/sift.py` and `journal/wagtail_hooks.py`: sift indexes for the
  author snippet and the category viewset, and their listings.
