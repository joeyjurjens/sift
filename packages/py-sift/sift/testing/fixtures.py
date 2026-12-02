"""Pytest fixtures for search services, for sift's own tests and third parties.

Enable them with ``pytest_plugins = ["sift.testing.fixtures"]`` in a
``conftest.py``. Each ``<name>_url`` fixture yields a running service's URL;
see ``sift.testing.services`` for how services are found or started. Needs
``py-sift[testing]``.
"""

from collections.abc import Iterator

import pytest

from sift.testing.services import Services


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


@pytest.fixture(scope="session")
def solr_url(services: Services) -> str:
    return services.url("solr")
