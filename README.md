# django-sift

Backend-agnostic search for Django with pluggable adapters.

> **Status:** early development. The API is not stable yet.

## Installation

```bash
pip install django-sift
```

Add to `INSTALLED_APPS`:

```python
INSTALLED_APPS = [
    ...
    "django_sift",
]
```

## Development

```bash
uv sync
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run ty check
uv run tox            # full Django version matrix
```

## License

MIT
