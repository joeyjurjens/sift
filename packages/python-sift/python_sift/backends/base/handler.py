import threading
from collections.abc import Callable, Iterator, Mapping
from importlib import import_module
from typing import TYPE_CHECKING, Any

from python_sift.backends.base.base import BaseBackend
from python_sift.backends.base.cache import ResultCache
from python_sift.exceptions import InvalidBackend

if TYPE_CHECKING:
    from python_sift.backends.base.features import Feature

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

    def configure(
        self, config: BackendConfig | Callable[[], BackendConfig] | None
    ) -> None:
        self.close_all()
        self._source = config

    @property
    def source(self) -> BackendConfig | Callable[[], BackendConfig] | None:
        """What ``configure()`` was given, to put back later (as the test
        fixtures do)."""
        return self._source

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
        like = params.get("OPTIONS", {}).get("behave_like")
        if like:
            backend.behave_like(self._like(alias, like))
        if "CACHE" in params:
            if self.cache_factory is None:
                raise InvalidBackend(
                    f"Search backend {alias!r} sets CACHE, but no cache integration is "
                    "configured (django_sift's app config sets one up for Django)."
                )
            backend.cache = self.cache_factory(params["CACHE"])
        return backend

    @staticmethod
    def _like(alias: str, like: str | Mapping[str, Any]) -> BaseBackend:
        """The engine ``OPTIONS["behave_like"]`` names: a backend's dotted
        path, or ``{"BACKEND": ..., "OPTIONS": {...}}`` when its options
        change what it can do (e.g. Postgres with ``fuzzy``)."""
        params = {"BACKEND": like} if isinstance(like, str) else dict(like)
        target = import_string(str(params.get("BACKEND", "")))
        if not (isinstance(target, type) and issubclass(target, BaseBackend)):
            raise InvalidBackend(
                f"Search backend {alias!r}: behave_like names {params.get('BACKEND')!r}, "
                "not a backend."
            )
        return target(f"{alias}, as {target.__name__}", params)

    def __iter__(self) -> Iterator[str]:
        return iter(self.settings)

    def supporting(self, feature: "Feature") -> list[str]:
        """The aliases of backends that support ``feature``. A backend that
        can't be created (misconfigured, or its client not installed) is
        left out rather than failing the question."""
        found = []
        for alias in self:
            try:
                if self[alias].features.has(feature):
                    found.append(alias)
            except Exception:  # noqa: BLE001, S112 - unusable backends support nothing
                continue
        return found

    def close_all(self) -> None:
        with self._lock:
            for backend in self._backends.values():
                backend.close()
            self._backends.clear()

    async def aclose_all(self) -> None:
        """Close every backend, including the running event loop's async clients."""
        with self._lock:
            opened = list(self._backends.values())
            self._backends.clear()
        for backend in opened:
            await backend.aclose()


backends = BackendHandler()
