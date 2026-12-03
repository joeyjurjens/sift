"""Settings for the django-sift demo shop. Not for production use.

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
    "django_sift",
    "oauth2_provider",
    "django_mcp_tools",
    "shop",
]

# MCP: an endpoint at /mcp for assistants, logging in through the admin.
OAUTH2_PROVIDER = {
    "DCR_ENABLED": True,
    "DCR_REGISTRATION_PERMISSION_CLASSES": (
        "oauth2_provider.dcr.AllowAllDCRPermission",
    ),
    "CIMD_ENABLED": True,
    "PKCE_REQUIRED": True,
    # Native apps (Claude Code) receive the login on http://localhost:<any port>.
    "ALLOW_LOCALHOST_LOOPBACK": True,
}
MCP_TOOLS = {"NAME": "sift demo shop"}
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
        "BACKEND": "sift.backends.elasticsearch.ElasticsearchBackend",
        "OPTIONS": {"hosts": [url], "index_prefix": "sift-demo-"},
    }
SEARCH_INDEXING = {"mode": "on_commit"}
SEARCH_ANALYTICS = {"enabled": True}

REST_FRAMEWORK = {"DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.AllowAny"]}

STATIC_URL = "static/"
USE_TZ = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
