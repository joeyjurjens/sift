SECRET_KEY = "test-secret-key-for-testing-only"

INSTALLED_APPS = [
    "modeltranslation",  # before the admin, as it asks
    "django.contrib.admin",
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "django_filters",
    "django_sift",
    "django_sift.contrib.analytics",
    "tests.testapp",
    "parler",
    "tests.i18napp",
]

LANGUAGE_CODE = "en"
LANGUAGES = [("en", "English"), ("nl", "Dutch")]
PARLER_LANGUAGES = {
    None: ({"code": "en"}, {"code": "nl"}),
    "default": {"fallbacks": ["en"]},
}

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    },
    # A second database, for changes written somewhere other than "default".
    "other": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    },
}

SEARCH_BACKENDS = {
    "default": {"BACKEND": "python_sift.backends.memory.MemoryBackend"},
    "secondary": {"BACKEND": "python_sift.backends.memory.MemoryBackend"},
}

USE_TZ = True

ROOT_URLCONF = "tests.urls"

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

MIDDLEWARE = [
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
]

STATIC_URL = "/static/"

# Tests expect each change to be written as soon as it's flushed; the throttle
# has its own tests.
SEARCH_INDEXING = {"mode": "on_commit", "batch_window": 0}

# Fast hashing: tests log users in, and the default hasher is slow on purpose.
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
