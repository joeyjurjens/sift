"""Pytest fixtures for search services, for sift's own tests and third parties.

Enable them with ``pytest_plugins = ["python_sift.testing.fixtures"]`` in a
``conftest.py``. Each service in ``python_sift.testing.services.SERVICES`` has a
``<name>_url`` fixture (``postgres_url``, ``elasticsearch_url``,
``opensearch_url``, ``meilisearch_url``, ``typesense_url``, ``solr_url``)
yielding a running service's URL; see ``python_sift.testing.services`` for how
services are found or started. Needs ``python-sift[testing]``.
"""

from collections.abc import Callable, Iterator

import pytest

from python_sift.testing.services import SERVICES, Services


@pytest.fixture(scope="session")
def services() -> Iterator[Services]:
    running = Services()
    yield running
    running.stop()


def _url_fixture(name: str) -> Callable[[Services], str]:
    @pytest.fixture(scope="session", name=f"{name}_url")
    def url(services: Services) -> str:
        return services.url(name)

    return url


# pytest finds a plugin's fixtures among its module's names.
for _name in SERVICES:
    globals()[f"{_name}_url"] = _url_fixture(_name)
