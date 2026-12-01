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
