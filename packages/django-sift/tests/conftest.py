import os
from collections.abc import Iterator

import pytest

from python_sift.backends.base.handler import backends

pytest_plugins = ["python_sift.testing.fixtures"]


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
    from django_sift.indexing import tracking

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
    from django_sift.configuration import rewrites

    rewrites.loader.forget()
    uses_db = request.node.get_closest_marker("django_db") or {
        "db",
        "transactional_db",
    } & set(request.fixturenames)
    if not uses_db:
        monkeypatch.setattr(rewrites.loader, "load", rewrites.Rules)


def pytest_collection_finish(session):
    """Playwright runs an event loop in the test's thread, so Django's
    sync-only guard would refuse the browser tests' own database access.
    Only a session that runs browser tests gets the exemption (they run on
    their own, ``-m browser``): everywhere else the guard catches mistakes."""
    if any(item.get_closest_marker("browser") for item in session.items):
        os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")
