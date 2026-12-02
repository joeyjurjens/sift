from collections.abc import Iterator

import pytest

from django_sift.core.backends.handler import backends
from tests.services import Services


@pytest.fixture(autouse=True)
def fresh_backends() -> Iterator[None]:
    """Memory backends keep state on the cached instance; drop it per test."""
    backends.close_all()
    yield
    backends.close_all()


@pytest.fixture(autouse=True)
def fresh_cache() -> Iterator[None]:
    """Result caches and outbox flags live in Django's cache; start each test empty."""
    from django.core.cache import cache

    cache.clear()
    yield


@pytest.fixture(autouse=True)
def fresh_throttles() -> Iterator[None]:
    """Throttle windows are per process; don't let them carry over between tests."""
    from django_sift import tracking

    yield
    for throttle in list(tracking._throttles.values()):
        for timer in list(throttle._timers.values()):
            timer.cancel()
    tracking._throttles.clear()


@pytest.fixture(autouse=True)
def fresh_rewrites(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Admin rewrites are read from the database; tests without one see none."""
    from django_sift import rewrites

    rewrites.loader._rules = None
    uses_db = request.node.get_closest_marker("django_db") or {
        "db",
        "transactional_db",
    } & set(request.fixturenames)
    if not uses_db:
        monkeypatch.setattr(rewrites, "load", rewrites.Rules)


@pytest.fixture(scope="session")
def services() -> Iterator[Services]:
    running = Services()
    yield running
    running.stop()


@pytest.fixture(scope="session")
def postgres_url(services: Services) -> str:
    return services.url("postgres")


@pytest.fixture(scope="session")
def elasticsearch_url(services: Services) -> str:
    return services.url("elasticsearch")


@pytest.fixture(scope="session")
def opensearch_url(services: Services) -> str:
    return services.url("opensearch")


@pytest.fixture(scope="session")
def meilisearch_url(services: Services) -> str:
    return services.url("meilisearch")


@pytest.fixture(scope="session")
def typesense_url(services: Services) -> str:
    return services.url("typesense")
