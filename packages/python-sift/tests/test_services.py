from typing import Any

import pytest

from python_sift.testing import fixtures
from python_sift.testing.services import SERVICES, Services


@pytest.mark.containers
def test_postgres_service_is_reachable(postgres_url: str) -> None:
    import psycopg

    with psycopg.connect(postgres_url) as conn:
        extensions = {
            row[0] for row in conn.execute("select name from pg_available_extensions")
        }
    assert {"pg_trgm", "vector"} <= extensions


def test_pytest_loads_the_plugin_with_a_fixture_per_service(
    pytestconfig: pytest.Config,
) -> None:
    assert pytestconfig.pluginmanager.has_plugin("sift"), "the pytest11 entry point"
    assert set(fixtures.ENGINES) == set(SERVICES)


class _Running:
    def __enter__(self) -> str:
        return "http://solr"

    def __exit__(self, *exc: object) -> None:
        return None


def test_an_engine_image_can_be_replaced(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[str] = []

    def start(image: str) -> _Running:
        started.append(image)
        return _Running()

    monkeypatch.setenv("SIFT_TEST_SOLR_IMAGE", "solr:10")
    monkeypatch.delenv("SIFT_TEST_SOLR_URL", raising=False)
    monkeypatch.setattr(
        "python_sift.testing.services.configure_container_runtime", lambda: "unix://x"
    )
    monkeypatch.setattr(
        "python_sift.testing.services.SERVICES",
        {**SERVICES, "solr": _replaced(SERVICES["solr"], start=start)},
    )
    assert Services().url("solr") == "http://solr"
    assert started == ["solr:10"]


def _replaced(service: Any, **changes: Any) -> Any:
    from dataclasses import replace

    return replace(service, **changes)


@pytest.mark.parametrize(
    ("engine", "expected"),
    [
        (
            "typesense",
            {
                "nodes": ["http://x"],
                "api_key": "sift-test",
                "index_prefix": "sift_test_",
            },
        ),
        ("meilisearch", {"url": "http://x", "index_prefix": "sift_test_"}),
        ("elasticsearch", {"hosts": ["http://x"], "index_prefix": "sift_test_"}),
    ],
)
def test_engine_backends_are_configured_to_work_with_the_service(engine, expected):
    settings = SERVICES[engine].backend_settings("http://x")
    assert settings["OPTIONS"] == expected


def test_postgres_backends_use_psycopg():
    url = SERVICES["postgres"].options("postgresql://u:p@localhost:5432/db")["url"]
    assert url.drivername == "postgresql+psycopg"
