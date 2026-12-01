"""External services (search engines, databases) for integration tests.

Each service is resolved in this order:

1. ``SIFT_TEST_<NAME>_URL`` points at an already running instance, e.g. one
   started with ``docker compose up -d`` / ``podman compose up -d`` from
   ``compose.yaml``. Fastest for repeated local runs.
2. Otherwise a container is started through testcontainers, once per test
   session, and only when a test asks for that service.

Docker and Podman both work. ``DOCKER_HOST`` wins when set; otherwise the
first socket found is used, and ``SIFT_CONTAINER_RUNTIME=docker|podman``
forces one. Without any runtime, container tests are skipped locally and
fail on CI so they can't silently stop running.
"""

import os
import shutil
import subprocess
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn

import pytest
from docker.errors import DockerException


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


@contextmanager
def _postgres() -> Generator[str]:
    from testcontainers.community.postgres import PostgresContainer

    with PostgresContainer("pgvector/pgvector:pg17", driver=None) as container:
        yield container.get_connection_url()


@dataclass(frozen=True)
class Service:
    name: str
    start: Callable[[], AbstractContextManager[str]]

    @property
    def env_var(self) -> str:
        return f"SIFT_TEST_{self.name.upper()}_URL"


SERVICES = {service.name: service for service in [Service("postgres", _postgres)]}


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
        context = service.start()
        try:
            self._urls[name] = context.__enter__()
        except (DockerException, TimeoutError) as exc:
            self._failures[name] = (
                f"Couldn't start the {name} service via {host}: {exc}. "
                f"Check the container runtime or set {service.env_var}."
            )
            _unavailable(self._failures[name])
        self._running.append(context)
        return self._urls[name]

    def stop(self) -> None:
        while self._running:
            self._running.pop().__exit__(None, None, None)
