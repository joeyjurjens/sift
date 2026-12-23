import os
from collections.abc import Iterator
from typing import Any

import pytest


@pytest.fixture(autouse=True)
def fresh_search(reset_search: None) -> None:
    """Every test starts from the settings alone; see django_sift.testing."""


@pytest.fixture(autouse=True)
def fresh_cache() -> Iterator[None]:
    """Result caches and outbox flags live in Django's cache; start each test empty."""
    from django.core.cache import cache

    cache.clear()
    yield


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


@pytest.fixture
def without_analyzers(monkeypatch):
    from dataclasses import replace

    from python_sift.backends.base.features import Feature
    from python_sift.backends.base.handler import backends

    for alias in ("default", "secondary"):
        backend = backends[alias]
        features = backend.features
        monkeypatch.setattr(
            backend,
            "features",
            replace(features, emulated=features.emulated - {Feature.TEXT_ANALYZERS}),
        )


@pytest.fixture
def analyzing(settings: Any) -> Iterator[None]:
    """The default backend stands in for Elasticsearch: it applies
    analyzers, reads fields' engine options and explains its tokens."""
    from python_sift.backends.base.handler import backends

    settings.SEARCH_BACKENDS = {
        **settings.SEARCH_BACKENDS,
        "default": {"BACKEND": "tests.test_analyzers.ExplainingBackend"},
    }
    backends.close_all()
    yield
    backends.close_all()


def pytest_collection_finish(session):
    """Playwright runs an event loop in the test's thread, so Django's
    sync-only guard would refuse the browser tests' own database access.
    Only a session that runs browser tests gets the exemption (they run on
    their own, ``-m browser``): everywhere else the guard catches mistakes."""
    if any(item.get_closest_marker("browser") for item in session.items):
        os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")
