from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from python_sift.query import cursor
from python_sift.query.sorting import by_score
from python_sift.schema.fields import Field

if TYPE_CHECKING:
    from python_sift.backends.base.steps import Steps
    from python_sift.query.search import Search, SearchSpec
    from python_sift.query.spelling import Suggestion
    from python_sift.schema.index import Index

type Highlights = Mapping[str, tuple[str, ...]]
"""Marked-up fragments per field name."""


def document_json(
    index: type["Index"],
    data: Mapping[str, Any],
    fields: Collection[str] | None = None,
) -> dict[str, Any]:
    """A document as published JSON, e.g. in API responses.

    Unlike ``Index.to_json`` (the storage form), objects are nested
    (``{"author": {"name": ...}}``) and nested fields appear only as their
    elements. ``fields`` picks top-level names (``"author"``) or single
    sub-fields (``"author.name"``).
    """
    from python_sift.schema.objects import ObjectField, is_leaf

    encoded = index.to_json(data)
    published: dict[str, Any] = {}
    for name, declared in index.get_fields().items():
        parent = declared.parent if is_leaf(declared) else None
        if parent is None:
            if fields is None or name in fields:
                published[name] = encoded[name]
        elif isinstance(parent, ObjectField) and (
            fields is None or name in fields or parent.name in fields
        ):
            values = published.setdefault(parent.name, {})
            values[name.removeprefix(f"{parent.name}.")] = encoded[name]
    for name, composite in index._objects.items():
        values = published.get(name)
        if isinstance(composite, ObjectField) and isinstance(values, dict):
            if all(value is None for value in values.values()):
                published[name] = None
    return published


@dataclass(frozen=True)
class Hit[I: "Index"]:
    id: str
    doc: I
    score: float | None = None
    highlights: Highlights = field(default_factory=dict)
    sort_key: tuple[Any, ...] | None = field(default=None, repr=False)
    """The hit's position in the sort, for cursors; backend-specific values."""
    matched: dict[str, list[Any]] = field(default_factory=dict)
    """A nested field's elements that met the search's ``match()`` filters,
    by field: ``hit.matched["variants"]``; see ``python_sift.query.matching``."""
    matched_positions: dict[str, tuple[int, ...]] = field(
        default_factory=dict, repr=False
    )
    """The same, as positions in the field's list, for JSON."""

    def to_json(self, fields: Collection[str] | None = None) -> dict[str, Any]:
        """The hit as JSON-compatible data, document values encoded per field.

        ``fields`` limits which document fields are included (default all);
        public APIs should pass it so internal fields never leak.
        """
        document = document_json(type(self.doc), self.doc._data, fields)
        return {
            "id": self.id,
            "score": self.score,
            "highlights": {
                name: list(parts) for name, parts in self.highlights.items()
            },
            "document": document,
            **(
                {
                    "matched": {
                        path: list(at) for path, at in self.matched_positions.items()
                    }
                }
                if self.matched_positions
                else {}
            ),
        }


@dataclass(frozen=True)
class Stats:
    min: Any
    max: Any


@dataclass(frozen=True)
class Bucket:
    value: Any
    count: int
    selected: bool = False


@dataclass(frozen=True)
class FacetResult:
    field: str
    buckets: tuple[Bucket, ...]
    stats: Stats | None = None
    """Minimum and maximum, for ``StatsFacet`` and ``RangeFacet(stats=True)``;
    ``Stats(None, None)`` when no matching document has a value."""
    bucket_limit: int | None = None
    """A server-side limit on the returned buckets, independent of the requested size."""


class FacetResults(Mapping[str, FacetResult]):
    """Facet results keyed by field name; field references work as keys too."""

    def __init__(self, results: Mapping[str, FacetResult]) -> None:
        self._results = dict(results)

    def __getitem__(self, key: str | Field[Any]) -> FacetResult:
        return self._results[key if isinstance(key, str) else key.name]

    def __iter__(self) -> Iterator[str]:
        return iter(self._results)

    def __len__(self) -> int:
        return len(self._results)


@dataclass(frozen=True)
class Results[I: "Index"]:
    """A normalized response; ``raw`` keeps the untouched native response."""

    index: type[I]
    spec: "SearchSpec"
    hits: tuple[Hit[I], ...]
    total: int
    total_is_exact: bool = True
    facets: FacetResults = field(default_factory=lambda: FacetResults({}))
    raw: Any = None
    from_cache: bool = False
    alias: str = ""
    """The backend that ran the search."""
    query_text: str | None = None
    """The text as typed (before synonyms and other rewrites), if any."""
    _search: "Search[I] | None" = field(default=None, repr=False, compare=False)
    """The search as built, before rewriters: what ``suggest()`` corrects."""

    def __getstate__(self) -> dict[str, Any]:
        # A cached result keeps what was found, not the search behind it,
        # whose filters may hold what a resolver would have turned into ids.
        return {**self.__dict__, "_search": None}

    def __iter__(self) -> Iterator[Hit[I]]:
        return iter(self.hits)

    def __len__(self) -> int:
        return len(self.hits)

    @property
    def page(self) -> int:
        return self.spec.page

    @property
    def page_size(self) -> int:
        return self.spec.page_size

    @property
    def num_pages(self) -> int:
        return max(1, -(-self.total // self.page_size))

    @property
    def next_cursor(self) -> str | None:
        """A cursor for the results after this page, or None after the last one.

        A full page is assumed to have more after it, so the last cursor may
        lead to an empty page.
        """
        if len(self.hits) < self.page_size or self.hits[-1].sort_key is None:
            return None
        fingerprint = cursor.sort_fingerprint(self.spec.sort, by_score(self.spec))
        return cursor.encode(self.hits[-1].sort_key, fingerprint, self.spec.snapshot)

    @property
    def has_next(self) -> bool:
        return self.page < self.num_pages

    @property
    def has_previous(self) -> bool:
        return self.page > 1

    def objects(self) -> list[Any]:
        """Source objects (model instances) for the hits, in hit order."""
        return self.index.load_objects([hit.id for hit in self.hits])

    async def aobjects(self) -> list[Any]:
        return await self.index.aload_objects([hit.id for hit in self.hits])

    def suggest(self, *, verify: bool = True) -> "Suggestion | None":
        """Spelling suggestion ("did you mean"): the typed text, corrected, or None.

        The correction is searched for first, with this search's fields,
        filters and other options, and only given if that finds something
        (``python_sift.query.corrections``). ``verify=False`` skips that
        search and corrects from every searchable field.

        When phrases of the input became filters (``python_sift.interpret``),
        the suggestion is the whole input, with those phrases as typed.
        There is none if the corrected input would lose one of the filters.

        None also when the backend has no suggestions (``Feature.TEXT_SUGGEST``),
        there was no text, or the results were pickled, which leaves out the
        search to verify with (and, for ``verify=False``, the filter
        phrases). Each corrected word missing from the first
        matching hit can take another lookup, so call it when the search
        found little, e.g. ``if not results.total``.
        """
        backend = self._suggesting_backend()
        if backend is None or self.query_text is None:
            return None
        if verify:
            from python_sift.backends.base.steps import run

            return run(self._verified(self.query_text))
        fields = [boost.field for boost in self.index.searchable_fields()]
        return self._as_typed(backend.suggest(self.index, self.query_text, fields))

    async def asuggest(self, *, verify: bool = True) -> "Suggestion | None":
        backend = self._suggesting_backend()
        if backend is None or self.query_text is None:
            return None
        if verify:
            from python_sift.backends.base.steps import arun

            return await arun(self._verified(self.query_text))
        fields = [boost.field for boost in self.index.searchable_fields()]
        return self._as_typed(
            await backend.asuggest(self.index, self.query_text, fields)
        )

    def _as_typed(self, suggestion: "Suggestion | None") -> "Suggestion | None":
        typed = self._search._interpretation if self._search is not None else None
        if suggestion is None or typed is None:
            return suggestion
        return typed.corrected(suggestion)

    def _verified(self, text: str) -> "Steps[Suggestion | None]":
        from python_sift.query import corrections

        if self._search is None:
            return None
        suggestion = yield from corrections.verified(self._search, text)
        typed = self._search._interpretation
        if suggestion is None or typed is None:
            return suggestion
        return (yield from typed.verified(self._search, suggestion))

    def _suggesting_backend(self) -> Any:
        from python_sift.backends.base.features import Feature
        from python_sift.backends.base.handler import backends

        if not self.alias or not self.query_text:
            return None
        backend = backends[self.alias]
        return backend if backend.features.has(Feature.TEXT_SUGGEST) else None

    def to_json(self, fields: Collection[str] | None = None) -> dict[str, Any]:
        """Hits, totals, paging and facets as JSON-compatible data; see ``Hit.to_json``."""
        return {
            "total": self.total,
            "total_is_exact": self.total_is_exact,
            "page": self.page,
            "page_size": self.page_size,
            "num_pages": self.num_pages,
            "next_cursor": self.next_cursor,
            "hits": [hit.to_json(fields) for hit in self.hits],
            "facets": {name: self._facet_json(name) for name in self.facets},
            "stats": {
                name: {
                    "min": self._json_value(name, result.stats.min),
                    "max": self._json_value(name, result.stats.max),
                }
                for name, result in self.facets.items()
                if result.stats is not None
            },
        }

    def _json_value(self, name: str, value: Any) -> Any:
        """A facet value as JSON; range buckets' ``(lower, upper)`` become a pair."""
        field = self.index.get_field(name)
        element = field.element
        if isinstance(value, tuple):
            return [element.to_json(bound) for bound in value]
        return element.to_json(value)

    def _facet_json(self, name: str) -> list[dict[str, Any]]:
        return [
            {
                "value": self._json_value(name, bucket.value),
                "count": bucket.count,
                "selected": bucket.selected,
            }
            for bucket in self.facets[name].buckets
        ]


def trimmed[I: "Index"](
    results: Results[I], fields: tuple[str, ...] | None
) -> Results[I]:
    """``results`` with only ``fields`` left in each document, for backends
    that can't return fewer (``Search.only()``)."""
    if fields is None:
        return results
    hits = tuple(
        replace(
            hit,
            doc=type(hit.doc)(
                {name: hit.doc._data.get(name) for name in fields}, id=hit.id
            ),
        )
        for hit in results.hits
    )
    return replace(results, hits=hits)
