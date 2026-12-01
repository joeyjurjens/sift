import threading
from collections.abc import Callable, Iterator, Mapping
from importlib import import_module
from typing import Any

from django_sift.core.backends.base import BaseBackend
from django_sift.core.backends.cache import ResultCache
from django_sift.core.exceptions import InvalidBackend

type BackendConfig = Mapping[str, Mapping[str, Any]]


def import_string(path: str) -> Any:
    module_path, _, attr = path.rpartition(".")
    try:
        return getattr(import_module(module_path), attr)
    except (ImportError, AttributeError, ValueError) as exc:
        raise InvalidBackend(
            f"Could not import search backend {path!r}: {exc}"
        ) from exc


class BackendHandler:
    """Lazily builds one backend instance per alias, like Django's ``caches``.

    Configuration can be a mapping or a callable returning one, so framework
    integrations can defer reading their settings until first use.
    """

    def __init__(
        self, config: BackendConfig | Callable[[], BackendConfig] | None = None
    ) -> None:
        self._source = config
        self._backends: dict[str, BaseBackend] = {}
        self._lock = threading.Lock()
        # Turns a backend's CACHE setting into a ResultCache; set by framework
        # integrations, since the store (e.g. Django's cache) lives there.
        self.cache_factory: Callable[[Mapping[str, Any]], ResultCache] | None = None

    def configure(self, config: BackendConfig | Callable[[], BackendConfig]) -> None:
        self.close_all()
        self._source = config

    @property
    def settings(self) -> BackendConfig:
        source = self._source
        if source is None:
            return {}
        if isinstance(source, Mapping):
            return source
        return source()

    def __getitem__(self, alias: str) -> BaseBackend:
        backend = self._backends.get(alias)
        if backend is not None:
            return backend
        with self._lock:
            backend = self._backends.get(alias)
            if backend is None:
                backend = self._create(alias)
                self._backends[alias] = backend
        return backend

    def _create(self, alias: str) -> BaseBackend:
        try:
            params = self.settings[alias]
        except KeyError:
            configured = ", ".join(self.settings) or "none"
            raise InvalidBackend(
                f"Search backend {alias!r} is not configured (configured: {configured})."
            ) from None
        if "BACKEND" not in params:
            raise InvalidBackend(f"Search backend {alias!r} has no BACKEND.")
        backend_class = import_string(params["BACKEND"])
        if not (
            isinstance(backend_class, type) and issubclass(backend_class, BaseBackend)
        ):
            raise InvalidBackend(
                f"{params['BACKEND']!r} is not a BaseBackend subclass."
            )
        backend = backend_class(alias, params)
        if "CACHE" in params:
            if self.cache_factory is None:
                raise InvalidBackend(
                    f"Search backend {alias!r} sets CACHE, but no cache integration is "
                    "configured (django_sift's app config sets one up for Django)."
                )
            backend.cache = self.cache_factory(params["CACHE"])
        return backend

    def __iter__(self) -> Iterator[str]:
        return iter(self.settings)

    def all(self, *, initialized_only: bool = False) -> list[BaseBackend]:
        if initialized_only:
            return list(self._backends.values())
        return [self[alias] for alias in self.settings]

    def close_all(self) -> None:
        with self._lock:
            for backend in self._backends.values():
                backend.close()
            self._backends.clear()


backends = BackendHandler()
