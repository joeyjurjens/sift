"""Settings for the django-sift demo: a shop, and a Wagtail journal whose
search (Wagtail's admin, its listings, the site's search page) runs on sift.
Not for production use.

DEMO_ENGINE picks the engine everything searches on: sqlite (the default,
FTS5 in the demo's own database), postgres (the demo's database moves there
too), elasticsearch, opensearch, meilisearch, typesense or solr, at the
repository's compose.yaml services. DEMO_<ENGINE>_URL (DEMO_MEILISEARCH_URL,
...) points at another server.
"""

import os
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = "demo-only-not-secret"
DEBUG = True
ALLOWED_HOSTS = ["*"]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "django_filters",
    "taggit",
    "modelcluster",
    "wagtail",
    "wagtail.admin",
    "wagtail.users",
    "wagtail.snippets",
    "wagtail.images",
    "wagtail.documents",
    "wagtail.sites",
    "wagtail.search",
    "django_sift",
    "django_sift.contrib.analytics",
    # After django_sift: indexes made from Wagtail's search_fields.
    "django_sift_modelsearch",
    # The console in Wagtail's admin, sift-searched listings, Wagtail's locales.
    "django_sift_wagtail",
    "shop",
    "journal",
]

LOGIN_URL = "/admin/login/"

# The shop sells in English and Dutch: its products are searched in an index
# per language (shop/sift.py). Visitors pick one with ?language=nl.
LANGUAGE_CODE = "en"
LANGUAGES = [("en", "English"), ("nl", "Dutch")]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "project.language.ShopLanguageMiddleware",
]

ROOT_URLCONF = "project.urls"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ]
        },
    }
]

DATABASES = {
    "default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "db.sqlite3"}
}

# compose.yaml's services, on its ports.
DEMO_ENGINE_URLS = {
    "sqlite": "",
    "postgres": "postgresql://sift:sift@localhost:54329/sift",
    "elasticsearch": "http://localhost:59200",
    "opensearch": "http://localhost:59201",
    "meilisearch": "http://localhost:57700",
    "typesense": "http://localhost:58108",
    "solr": "http://localhost:58983/solr",
}
DEMO_ENGINE = os.environ.get("DEMO_ENGINE", "sqlite")
if DEMO_ENGINE not in DEMO_ENGINE_URLS:
    raise ImproperlyConfigured(
        f"DEMO_ENGINE={DEMO_ENGINE!r} isn't an engine the demo runs on. "
        f"Use one of: {', '.join(DEMO_ENGINE_URLS)}."
    )
DEMO_ENGINE_URL = os.environ.get(
    f"DEMO_{DEMO_ENGINE.upper()}_URL", DEMO_ENGINE_URLS[DEMO_ENGINE]
)
if DEMO_ENGINE == "postgres":
    # The PostgreSQL backend searches in a Django database, and the journal's
    # sift.in_queryset() scoping runs as a subquery there, so the models
    # live in PostgreSQL too.
    postgres = urlsplit(DEMO_ENGINE_URL)
    DATABASES["default"] = {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": postgres.path.lstrip("/"),
        "USER": postgres.username or "",
        "PASSWORD": postgres.password or "",
        "HOST": postgres.hostname or "",
        "PORT": str(postgres.port or ""),
    }
    # Wagtail's own search tables want it on PostgreSQL.
    INSTALLED_APPS.append("django.contrib.postgres")


def search_backend(engine: str, url: str) -> dict[str, Any]:
    match engine:
        case "postgres":
            return {
                "BACKEND": "django_sift.backends.postgres.PostgresBackend",
                "OPTIONS": {"fuzzy": True},
            }
        case "elasticsearch":
            return {
                "BACKEND": "python_sift.backends.elasticsearch.ElasticsearchBackend",
                "OPTIONS": {"hosts": [url], "index_prefix": "sift-demo-"},
            }
        case "opensearch":
            return {
                "BACKEND": "python_sift.backends.opensearch.OpenSearchBackend",
                "OPTIONS": {"hosts": [url], "index_prefix": "sift-demo-"},
            }
        case "meilisearch":
            return {
                "BACKEND": "python_sift.backends.meilisearch.MeilisearchBackend",
                "OPTIONS": {"url": url, "index_prefix": "sift-demo-"},
            }
        case "typesense":
            return {
                "BACKEND": "python_sift.backends.typesense.TypesenseBackend",
                # The API key compose.yaml starts Typesense with.
                "OPTIONS": {
                    "nodes": [url],
                    "api_key": "sift-test",
                    "index_prefix": "sift-demo-",
                },
            }
        case "solr":
            return {
                "BACKEND": "python_sift.backends.solr.SolrBackend",
                "OPTIONS": {"url": url, "index_prefix": "sift-demo-"},
            }
    return {"BACKEND": "django_sift.backends.sqlite.SQLiteBackend"}


# Results are cached for a minute in Django's default (local memory) cache;
# any write to an index invalidates its cached results.
SEARCH_BACKENDS = {
    "default": {
        **search_backend(DEMO_ENGINE, DEMO_ENGINE_URL),
        "CACHE": {"ALIAS": "default", "TIMEOUT": 60},
    },
}
SEARCH_INDEXING = {"mode": "on_commit"}
# Wagtail's own searching (its admin, choosers, Page.objects.search()) on sift.
WAGTAILSEARCH_BACKENDS = {"default": {"BACKEND": "django_sift_modelsearch.backend"}}

REST_FRAMEWORK = {"DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.AllowAny"]}

WAGTAIL_SITE_NAME = "django-sift demo journal"
WAGTAILADMIN_BASE_URL = "http://localhost:8100"

STATIC_URL = "static/"
MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"
USE_TZ = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
