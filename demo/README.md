# django-sift demo shop

A small shop that uses most of django-sift: a `ModelIndex` with every field
type and related models, a search page with facets, a price range, sorting,
highlights, pagination and autocomplete, the sync and async views, the JSON
view, the DRF search API and viewset filter, and the admin.

```bash
cd demo
uv run python manage.py migrate
uv run python manage.py seed_demo             # 400 products, indexed
DJANGO_SUPERUSER_PASSWORD=1 uv run python manage.py createsuperuser --noinput --username 1 --email 1@example.com
uv run python manage.py runserver 8100
```

Search runs on SQLite FTS5. To index into Elasticsearch as well, start it from
the repository's `compose.yaml` and point the demo at it:

```bash
docker compose up -d elasticsearch            # or: podman compose up -d elasticsearch
export DEMO_ELASTICSEARCH_URL=http://localhost:59200
uv run python manage.py sift rebuild
```

| URL | What |
|---|---|
| `/` | search page (`/async/` is the same page from the async view) |
| `/search.json` | JSON view |
| `/autocomplete/?q=cast ir` | suggestions |
| `/api/search/` | DRF search API with facets, plus django-filter filters (`?min_rating=4.5&ordering=-price`) |
| `/api/products/?q=copper` | DRF model viewset with `SearchFilter` |
| `/admin/` | search indexes, jobs and the search preview |
