from collections.abc import Callable, Iterator

from python_sift.exceptions import RegistryError
from python_sift.schema.index import Index

type Listener = Callable[[type[Index]], None]


class Registry:
    def __init__(self) -> None:
        self._indexes: dict[str, type[Index]] = {}
        self._listeners: list[Listener] = []

    def subscribe(self, listener: Listener) -> None:
        """Call ``listener`` with every index registered from now on, and
        with those registered already: an integration (a framework's change
        tracking) then follows indexes registered after it started."""
        if listener in self._listeners:
            return
        self._listeners.append(listener)
        for index in list(self._indexes.values()):
            listener(index)

    def register[I: Index](self, index: type[I]) -> type[I]:
        if index._meta.abstract:
            raise RegistryError(
                f"{index.__qualname__} is abstract and can't be registered."
            )
        existing = self._indexes.get(index._meta.name)
        if existing is not None and existing is not index:
            raise RegistryError(
                f"{index._meta.name!r} is already registered by {existing.__qualname__}. "
                "Use registry.replace() to override it deliberately."
            )
        self._indexes[index._meta.name] = index
        if existing is None:
            for listener in self._listeners:
                listener(index)
        return index

    def replace[I: Index](self, index: type[I]) -> type[I]:
        """Swap in a project-level index, typically a subclass of a third-party one."""
        self._indexes.pop(index._meta.name, None)
        return self.register(index)

    def unregister(self, index: type[Index]) -> None:
        self._indexes.pop(index._meta.name, None)

    def get(self, name: str) -> type[Index]:
        try:
            return self._indexes[name]
        except KeyError:
            raise RegistryError(f"No index registered as {name!r}.") from None

    def __iter__(self) -> Iterator[type[Index]]:
        return iter(self._indexes.values())

    def __contains__(self, name: object) -> bool:
        return name in self._indexes


registry = Registry()


def register[I: Index](index: type[I]) -> type[I]:
    return registry.register(index)
