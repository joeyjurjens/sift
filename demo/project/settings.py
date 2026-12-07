"""Settings for the django-sift demo: a shop, and a Wagtail journal whose
search (Wagtail's admin, its listings, the site's search page) runs on sift.
Not for production use.

Search runs on SQLite FTS5 by default. Set DEMO_ELASTICSEARCH_URL (e.g. to
the compose.yaml service, http://localhost:59200) to also index into
Elasticsearch; the admin then shows both backends.
"""

import os
from pathlib import Path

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
    # After django_sift: indexes made from Wagtail's search_fields.
    "django_sift_modelsearch",
    # The console in Wagtail's admin, sift-searched listings, Wagtail's locales.
    "django_sift_wagtail",
    "shop",
    "journal",
]

LOGIN_URL = "/admin/login/"

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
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

# Results are cached for a minute in Django's default (local memory) cache;
# any write to an index invalidates its cached results.
SEARCH_BACKENDS = {
    "default": {
        "BACKEND": "django_sift.backends.sqlite.SQLiteBackend",
        "CACHE": {"ALIAS": "default", "TIMEOUT": 60},
    },
}
if url := os.environ.get("DEMO_ELASTICSEARCH_URL"):
    SEARCH_BACKENDS["elasticsearch"] = {
        "BACKEND": "python_sift.backends.elasticsearch.ElasticsearchBackend",
        "OPTIONS": {"hosts": [url], "index_prefix": "sift-demo-"},
    }
SEARCH_INDEXING = {"mode": "on_commit"}
# Wagtail's own searching (its admin, choosers, Page.objects.search()) on sift.
WAGTAILSEARCH_BACKENDS = {"default": {"BACKEND": "django_sift_modelsearch.backend"}}
SEARCH_ANALYTICS = {"enabled": True}

REST_FRAMEWORK = {"DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.AllowAny"]}

WAGTAIL_SITE_NAME = "django-sift demo journal"
WAGTAILADMIN_BASE_URL = "http://localhost:8100"

STATIC_URL = "static/"
MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"
USE_TZ = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
