"""Dimensions: a field with a value per customer group, per warehouse, per
store, read in the request's.

Shops price per customer group (retail, wholesale), keep stock per
warehouse, run several stores with their own prices. Whatever package
holds those values registers a **dimension source** once, and indexes
follow it: a field the source says varies is stored per key (``price`` →
``price_retail``, ``price_wholesale``), and searches filter, sort and facet
on ``price`` in the request's key::

    class GroupPrices:
        def keys(self):
            return ["retail", "wholesale", "dealer"]

        def default_key(self):
            return "retail"  # a group without its own price pays retail

        def varying_fields(self, cls):
            return ("price",) if cls is Product else ()

        def value(self, obj, name, key):
            return obj.prices.get(key)  # however the package keeps them


    sift.schema.dimensions.register("customer_group", GroupPrices())

    class ProductIndex(sift.ModelIndex):
        price = sift.DecimalField(filterable=True, sortable=True)  # per group

    # The view picks the customer's group:
    ProductIndex.search().for_keys(customer_group=request.user.customer_group)

A key without a value of its own stores the default key's (the fallback
is filled in when indexing, so filters and sorting are exact on every
engine); a dimension without a default (stock per warehouse) stores
nothing there. A search that doesn't pick a key reads the source's active
one (``active_key()``, optional: ``ActiveKey``), else the default; a dimension without a
default must be picked.

Languages are the same idea with their own needs (analysis per language,
text falling back at a lower weight): ``python_sift.schema.translations``.
"""

import copy
from collections.abc import Callable, Collection, Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from python_sift.exceptions import ConfigurationError, InvalidSearch
from python_sift.schema.fields import Field
from python_sift.schema.names import FIELD_NAME_PART

if TYPE_CHECKING:
    from python_sift.schema.index import Index


@runtime_checkable
class DimensionSource(Protocol):
    """What the package holding per-key values tells sift (``register()``)."""

    def keys(self) -> Sequence[str]:
        """Every key: the customer groups, the warehouses."""
        ...

    def default_key(self) -> str | None:
        """What a key without a value of its own falls back to; ``None``: nothing."""
        ...

    def varying_fields(self, cls: type) -> Collection[str]:
        """The attributes of ``cls``'s objects that hold a value per key."""
        ...

    def value(self, obj: Any, name: str, key: str) -> Any:
        """``obj``'s attribute ``name`` for ``key``, without falling back."""
        ...


@runtime_checkable
class ActiveKey(Protocol):
    """For dimension sources that know the current key themselves (the
    request's customer group): searches that pick none read it."""

    def active_key(self) -> str | None: ...


_sources: dict[str, DimensionSource] = {}
_version = 0


def register(name: str, source: DimensionSource | None) -> None:
    """Make ``source`` the dimension ``name`` (``None`` removes it)."""
    global _version
    FIELD_NAME_PART.check(name, "dimension name")
    if source is None:
        _sources.pop(name, None)
    else:
        _sources[name] = source
    _version += 1


def sources() -> Mapping[str, DimensionSource]:
    return dict(_sources)


def version() -> int:
    return _version


@dataclass(frozen=True)
class Varying:
    """A field with a value per key of one dimension, as an index uses it."""

    dimension: str
    keys: tuple[str, ...]
    default: str | None


def varying_for(
    index: type["Index"], name: str, declared: Field[Any]
) -> Varying | None:
    """Whether, and by which dimension, ``declared`` varies in ``index``:
    ``per=`` names one, ``per=False`` none, else the first source that
    says the indexed class's attribute varies."""
    per = declared.per
    if per is False or declared.variant_of is not None:
        return None
    if isinstance(per, str):
        if per not in _sources:
            raise ConfigurationError(
                f"{index._meta.name}.{name} varies per {per!r}, which no source "
                f"is registered for; dimensions: {', '.join(_sources) or 'none'}."
            )
        return _varying(per, _sources[per])
    cls = index.translated_class()
    if cls is None:
        return None
    attribute = (declared.source or name).split(".")[0]
    for dimension, found in _sources.items():
        if attribute in found.varying_fields(cls):
            return _varying(dimension, found)
    return None


def _varying(dimension: str, found: DimensionSource) -> Varying:
    keys = tuple(found.keys())
    for key in keys:
        FIELD_NAME_PART.check(key, "key", owner=f"Dimension {dimension!r}")
    if not keys:
        raise ConfigurationError(f"Dimension {dimension!r} has no keys.")
    default = found.default_key()
    return Varying(dimension, keys, default if default in keys else None)


def keyed_name(name: str, key: str) -> str:
    """The stored field holding ``name``'s value for one key or language:
    ``price_wholesale``, ``title_nl``."""
    return f"{name}_{key}"


def per_key_fields(
    name: str,
    logical: Field[Any],
    keys: Iterable[str],
    adjust: Callable[[Field[Any], str], None],
) -> dict[str, Field[Any]]:
    """The stored fields a field with a value per key (or per language)
    becomes, by name: a copy per key, no longer expanded itself, which
    ``adjust`` fits to its key (where its value comes from, its language)."""
    made: dict[str, Field[Any]] = {}
    for key in keys:
        stored = copy.deepcopy(logical)
        stored.translate = False
        stored.translation = None
        stored.per = False
        stored.varying = None
        stored.name = keyed_name(name, key)
        adjust(stored, key)
        made[stored.name] = stored
    return made


def key_fields(
    name: str, logical: Field[Any], varying: Varying
) -> dict[str, Field[Any]]:
    """The stored fields a varying field becomes, by name."""
    attribute = logical.source or name

    def adjust(stored: Field[Any], key: str) -> None:
        stored.varies_from = (name, varying.dimension, key)
        stored.null = True
        stored.source = None
        stored.reader = _reader(varying, attribute, key)

    return per_key_fields(name, logical, varying.keys, adjust)


def _reader(varying: Varying, attribute: str, key: str) -> Callable[[Any], Any]:
    def extract(obj: Any) -> Any:
        found = _sources.get(varying.dimension)
        if found is None:
            raise ConfigurationError(f"No source for dimension {varying.dimension!r}.")
        value = found.value(obj, attribute, key)
        # Filled in now, so filters and sorting need no fallback at search time.
        if value is None and varying.default is not None and key != varying.default:
            value = found.value(obj, attribute, varying.default)
        return value

    return extract


_keys: ContextVar[Mapping[str, str]] = ContextVar("sift_dimension_keys", default={})


@contextmanager
def using(**keys: str) -> Generator[None]:
    """Searches inside the block read these keys unless they pick their own,
    e.g. ``using(customer_group="wholesale")``."""
    token = _keys.set({**_keys.get(), **keys})
    try:
        yield
    finally:
        _keys.reset(token)


def chosen_key(varying: Varying, picked: Mapping[str, str], owner: str) -> str:
    """The key a search reads: picked, else the active one, else the default."""
    found = _sources.get(varying.dimension)
    for candidate in (
        picked.get(varying.dimension),
        _keys.get().get(varying.dimension),
        found.active_key() if isinstance(found, ActiveKey) else None,
        varying.default,
    ):
        if candidate is not None and candidate in varying.keys:
            return candidate
    raise InvalidSearch(
        f"{owner}: pick a {varying.dimension}, e.g. "
        f"search.for_keys({varying.dimension}=...), in the view for the request."
    )
