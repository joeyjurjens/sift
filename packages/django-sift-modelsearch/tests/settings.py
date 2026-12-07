SECRET_KEY = "tests"
INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "modelsearch",
    "django_sift",
    "django_sift_modelsearch",
    "tests.shop",
]
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
DEFAULT_AUTO_FIELD = "django.db.models.AutoField"
USE_TZ = True

SEARCH_BACKENDS = {"default": {"BACKEND": "python_sift.backends.memory.MemoryBackend"}}
# Saves are indexed as they happen, each at once (tests run in transactions).
SEARCH_INDEXING = {"mode": "inline", "batch_window": 0}
MODELSEARCH_BACKENDS = {"default": {"BACKEND": "django_sift_modelsearch.backend"}}

# Fast hashing: tests log users in, and the default hasher is slow on purpose.
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
