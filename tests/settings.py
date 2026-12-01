SECRET_KEY = "test-secret-key-for-testing-only"

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "rest_framework",
    "django_sift",
    "tests.testapp",
]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    }
}

SEARCH_BACKENDS = {
    "default": {"BACKEND": "django_sift.core.backends.memory.MemoryBackend"},
    "secondary": {"BACKEND": "django_sift.core.backends.memory.MemoryBackend"},
}

USE_TZ = True

ROOT_URLCONF = "tests.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "APP_DIRS": True,
    }
]
