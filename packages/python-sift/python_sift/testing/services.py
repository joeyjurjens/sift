"""External services (search engines, databases) for integration tests.

Each service is resolved in this order:

1. ``SIFT_TEST_<NAME>_URL`` points at an already running instance, e.g. one
   started with ``docker compose up -d`` / ``podman compose up -d`` from
   ``compose.yaml``. Fastest for repeated local runs.
2. Otherwise a container is started through testcontainers, once per test
   session, and only when a test asks for that service. Its image is the
   one in ``SERVICES`` unless ``SIFT_TEST_<NAME>_IMAGE`` names another.

Docker and Podman both work. ``DOCKER_HOST`` wins when set; otherwise the
first socket found is used, and ``SIFT_CONTAINER_RUNTIME=docker|podman``
forces one. Without any runtime, container tests are skipped locally and
fail on CI so they can't silently stop running.
"""

import os
import shutil
import subprocess
import time
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn, cast

import pytest

if TYPE_CHECKING:
    from testcontainers.core.container import DockerContainer


def _podman_sockets() -> list[Path]:
    sockets = [Path("/run/podman/podman.sock")]
    if runtime_dir := os.environ.get("XDG_RUNTIME_DIR"):
        sockets.insert(0, Path(runtime_dir) / "podman" / "podman.sock")
    if shutil.which("podman"):
        result = subprocess.run(
            [
                "podman",
                "machine",
                "inspect",
                "--format",
                "{{.ConnectionInfo.PodmanSocket.Path}}",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            sockets.insert(0, Path(result.stdout.strip()))
    return sockets


def _docker_sockets() -> list[Path]:
    return [Path("/var/run/docker.sock"), Path.home() / ".docker/run/docker.sock"]


def configure_container_runtime() -> str | None:
    """Point testcontainers at a Docker or Podman socket; None if there is none."""
    if host := os.environ.get("DOCKER_HOST"):
        return host
    forced = os.environ.get("SIFT_CONTAINER_RUNTIME")
    candidates = []
    if forced in (None, "docker"):
        candidates += _docker_sockets()
    if forced in (None, "podman"):
        candidates += _podman_sockets()
    for socket in candidates:
        if socket.exists():
            if "podman" in str(socket.resolve()):
                # Rootless Podman only lets the Ryuk reaper work when privileged.
                os.environ.setdefault(
                    "TESTCONTAINERS_RYUK_CONTAINER_PRIVILEGED", "true"
                )
            os.environ["DOCKER_HOST"] = f"unix://{socket}"
            return os.environ["DOCKER_HOST"]
    return None


def _start(
    make: "Callable[[], DockerContainer]", attempts: int = 3
) -> "DockerContainer":
    """Start a container, retrying fast failures.

    Under Podman a fresh container occasionally exits right after creation
    (seen about once in six runs, not reproducible outside pytest). A retry
    gets past it; if all attempts fail, the error includes the container's
    state and log tail.
    """
    for attempt in range(1, attempts + 1):
        container = make()
        try:
            return container.start()
        except TimeoutError as exc:
            if attempt == attempts:
                raise TimeoutError(f"{exc} ({_describe(container)})") from exc
            time.sleep(0.5 * attempt)
    raise AssertionError("unreachable")


def _describe(container: "DockerContainer") -> str:
    from docker.errors import DockerException

    try:
        wrapped = container.get_wrapped_container()
        wrapped.reload()
        state = (wrapped.attrs or {}).get("State") or {}
        logs = wrapped.logs(tail=5).decode(errors="replace").strip()
    except DockerException as exc:
        return f"state unavailable: {exc}"
    return f"status={wrapped.status} exit={state.get('ExitCode')} logs={logs!r}"


def _http_url(container: "DockerContainer", port: int, path: str = "") -> str:
    host = container.get_container_host_ip()
    return f"http://{host}:{container.get_exposed_port(port)}{path}"


@contextmanager
def _postgres(image: str) -> Generator[str]:
    from testcontainers.community.postgres import PostgresContainer

    container = _start(lambda: PostgresContainer(image, driver=None))
    try:
        yield cast("PostgresContainer", container).get_connection_url()
    finally:
        container.stop()


@contextmanager
def _elasticsearch(image: str) -> Generator[str]:
    from testcontainers.community.elasticsearch import ElasticSearchContainer

    def make() -> "DockerContainer":
        return (
            ElasticSearchContainer(image)
            .with_env("ES_JAVA_OPTS", "-Xms512m -Xmx512m")
            .with_env("cluster.routing.allocation.disk.threshold_enabled", "false")
        )

    container = _start(make)
    try:
        yield _http_url(container, 9200)
    finally:
        container.stop()


@contextmanager
def _opensearch(image: str) -> Generator[str]:
    from testcontainers.community.opensearch import OpenSearchContainer

    def make() -> "DockerContainer":
        return OpenSearchContainer(
            image, initial_admin_password="Sift-Test-Passw0rd!"
        ).with_env("OPENSEARCH_JAVA_OPTS", "-Xms512m -Xmx512m")

    container = _start(make)
    try:
        yield _http_url(container, 9200)
    finally:
        container.stop()


@contextmanager
def _meilisearch(image: str) -> Generator[str]:
    from testcontainers.core.container import DockerContainer
    from testcontainers.core.wait_strategies import HttpWaitStrategy

    def make() -> DockerContainer:
        return (
            DockerContainer(image)
            .with_env("MEILI_NO_ANALYTICS", "true")
            .with_env("MEILI_ENV", "development")
            .with_exposed_ports(7700)
            .waiting_for(HttpWaitStrategy(7700, "/health"))
        )

    container = _start(make)
    try:
        yield _http_url(container, 7700)
    finally:
        container.stop()


@contextmanager
def _typesense(image: str) -> Generator[str]:
    from testcontainers.core.container import DockerContainer
    from testcontainers.core.wait_strategies import HttpWaitStrategy

    def make() -> DockerContainer:
        return (
            DockerContainer(image)
            .with_command(f"--data-dir /tmp --api-key={TYPESENSE_API_KEY}")
            .with_exposed_ports(8108)
            .waiting_for(HttpWaitStrategy(8108, "/health"))
        )

    container = _start(make)
    try:
        yield _http_url(container, 8108)
    finally:
        container.stop()


@contextmanager
def _solr(image: str) -> Generator[str]:
    from testcontainers.core.container import DockerContainer
    from testcontainers.core.wait_strategies import HttpWaitStrategy

    def make() -> DockerContainer:
        return (
            DockerContainer(image)
            # SolrCloud with its embedded ZooKeeper: collections and aliases.
            .with_command("solr -c -f")
            .with_env("SOLR_HEAP", "512m")
            .with_exposed_ports(8983)
            .waiting_for(HttpWaitStrategy(8983, "/solr/admin/info/system"))
        )

    container = _start(make)
    try:
        yield _http_url(container, 8983, "/solr")
    finally:
        container.stop()


TYPESENSE_API_KEY = "sift-test"
"""The API key the Typesense container is started with."""

INDEX_PREFIX = "sift_test_"
"""What the engine fixtures put before index names, to keep tests' indexes
apart from others on a shared instance."""


def _postgres_options(url: str) -> dict[str, Any]:
    from sqlalchemy import make_url

    # testcontainers' URL names no driver; sift's PostgreSQL backend uses psycopg.
    return {"url": make_url(url).set(drivername="postgresql+psycopg")}


@dataclass(frozen=True)
class Service:
    name: str
    image: str
    """The container image, unless ``SIFT_TEST_<NAME>_IMAGE`` names another."""
    start: Callable[[str], AbstractContextManager[str]]
    backend: str
    """The sift backend for this service, for the ``<name>_backend`` fixtures."""
    options: Callable[[str], dict[str, Any]]
    """The backend's ``OPTIONS`` for a running service's URL."""

    @property
    def env_var(self) -> str:
        return f"SIFT_TEST_{self.name.upper()}_URL"

    @property
    def image_env_var(self) -> str:
        return f"SIFT_TEST_{self.name.upper()}_IMAGE"

    def backend_settings(self, url: str) -> dict[str, Any]:
        """A ``SEARCH_BACKENDS`` entry that works with the service at ``url``."""
        return {"BACKEND": self.backend, "OPTIONS": self.options(url)}


SERVICES = {
    service.name: service
    for service in [
        Service(
            "postgres",
            "pgvector/pgvector:pg17",
            _postgres,
            "python_sift.backends.postgres.PostgresBackend",
            _postgres_options,
        ),
        Service(
            "elasticsearch",
            "elasticsearch:9.5.7",
            _elasticsearch,
            "python_sift.backends.elasticsearch.ElasticsearchBackend",
            lambda url: {"hosts": [url], "index_prefix": INDEX_PREFIX},
        ),
        Service(
            "opensearch",
            "opensearchproject/opensearch:3.9.0",
            _opensearch,
            "python_sift.backends.opensearch.OpenSearchBackend",
            lambda url: {"hosts": [url], "index_prefix": INDEX_PREFIX},
        ),
        Service(
            "meilisearch",
            "getmeili/meilisearch:v1.59.0",
            _meilisearch,
            "python_sift.backends.meilisearch.MeilisearchBackend",
            lambda url: {"url": url, "index_prefix": INDEX_PREFIX},
        ),
        Service(
            "typesense",
            "typesense/typesense:30.2",
            _typesense,
            "python_sift.backends.typesense.TypesenseBackend",
            lambda url: {
                "nodes": [url],
                "api_key": TYPESENSE_API_KEY,
                "index_prefix": INDEX_PREFIX,
            },
        ),
        Service(
            "solr",
            "solr:9.8",
            _solr,
            "python_sift.backends.solr.SolrBackend",
            lambda url: {"url": url, "index_prefix": INDEX_PREFIX},
        ),
    ]
}


def _unavailable(message: str) -> NoReturn:
    if os.environ.get("CI"):
        pytest.fail(message)
    pytest.skip(message)


class Services:
    """Session-wide, lazily started services; see the module docstring."""

    def __init__(self) -> None:
        self._urls: dict[str, str] = {}
        self._failures: dict[str, str] = {}
        self._running: list[AbstractContextManager[str]] = []

    def url(self, name: str) -> str:
        if name in self._urls:
            return self._urls[name]
        if name in self._failures:
            # Starting failed once already; don't pay the timeout per test.
            _unavailable(self._failures[name])
        service = SERVICES[name]
        if url := os.environ.get(service.env_var):
            self._urls[name] = url
            return url
        host = configure_container_runtime()
        if host is None:
            _unavailable(
                f"No Docker or Podman socket found for the {name} service; start a "
                f"container runtime or set {service.env_var}."
            )
        context = service.start(os.environ.get(service.image_env_var) or service.image)
        try:
            self._urls[name] = context.__enter__()
        except Exception as exc:  # noqa: BLE001 - reported once, with the cause
            self._failures[name] = (
                f"Couldn't start the {name} service via {host}: "
                f"{type(exc).__name__}: {exc}. "
                f"Check the container runtime or set {service.env_var}."
            )
            _unavailable(self._failures[name])
        self._running.append(context)
        return self._urls[name]

    def stop(self) -> None:
        while self._running:
            self._running.pop().__exit__(None, None, None)
