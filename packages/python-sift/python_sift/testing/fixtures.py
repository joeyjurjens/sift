"""Pytest fixtures for testing code that searches, loaded by pytest itself.

python-sift registers this module as a pytest plugin (the ``pytest11``
entry point), so the fixtures are there in any project that has pytest and
python-sift installed, without ``pytest_plugins``:

- ``search_backends``: a memory backend as ``"default"`` for one test. The
  fixture's value is the backends' settings; add or replace aliases in it.
  Backends are closed afterwards, so the next test starts empty.
- ``<engine>_url`` (``postgres_url``, ``elasticsearch_url``,
  ``opensearch_url``, ``meilisearch_url``, ``typesense_url``, ``solr_url``):
  a running service's URL, found or started once per session (see
  ``python_sift.testing.services``). Needs ``python-sift[testing]``.
- ``<engine>_backend``: a backend alias, named after the engine, set up to
  work with that service, inside ``search_backends``.

None of them is autouse: a test, or a ``conftest.py`` fixture, asks for them.
"""

from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, Any

import pytest

from python_sift.backends.base.handler import backends

if TYPE_CHECKING:
    from python_sift.testing.services import Services

# Kept here so loading the plugin doesn't import testcontainers, which
# projects without python-sift[testing] don't have.
ENGINES = (
    "postgres",
    "elasticsearch",
    "opensearch",
    "meilisearch",
    "typesense",
    "solr",
)


@pytest.fixture
def search_backends() -> Iterator[dict[str, Any]]:
    from python_sift.query import rewrite

    config: dict[str, Any] = {
        "default": {"BACKEND": "python_sift.backends.memory.MemoryBackend"},
    }
    previous = backends.source
    registered = list(rewrite.rewriters)
    backends.configure(lambda: config)
    yield config
    backends.configure(previous)
    rewrite.rewriters[:] = registered


@pytest.fixture(scope="session")
def services() -> Iterator["Services"]:
    from python_sift.testing.services import Services

    running = Services()
    yield running
    running.stop()


def _url_fixture(name: str) -> Callable[..., str]:
    @pytest.fixture(scope="session", name=f"{name}_url")
    def url(services: "Services") -> str:
        return services.url(name)

    return url


def _backend_fixture(name: str) -> Callable[..., str]:
    @pytest.fixture(name=f"{name}_backend")
    def backend(search_backends: dict[str, Any], request: pytest.FixtureRequest) -> str:
        from python_sift.testing.services import SERVICES

        url = request.getfixturevalue(f"{name}_url")
        search_backends[name] = SERVICES[name].backend_settings(url)
        return name

    return backend


# pytest finds a plugin's fixtures among its module's names.
for _name in ENGINES:
    globals()[f"{_name}_url"] = _url_fixture(_name)
    globals()[f"{_name}_backend"] = _backend_fixture(_name)
