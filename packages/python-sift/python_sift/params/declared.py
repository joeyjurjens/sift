"""Declared parameters: a ``SearchParams`` class, and request data parsed
with it (``ParsedParams``)."""

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, Self, cast

from python_sift.backends.base.steps import Call, Steps, arun, run
from python_sift.exceptions import (
    ConfigurationError,
    FieldError,
    InvalidParams,
    ParamError,
)
from python_sift.params.base import Param, QueryData, as_query_data
from python_sift.params.filters import Band, Buckets, Facet, Query, Range, can_range
from python_sift.params.paging import Cursor, Page, Sort
from python_sift.query import picking, sorting
from python_sift.query.sorting import score
from python_sift.schema.fields import Field, Filterable, Numeric, Temporal
from python_sift.schema.popularity import PopularityField

if TYPE_CHECKING:
    from python_sift.query.search import Search
    from python_sift.results import Results
    from python_sift.schema.index import Index


def _sort_labels(declared: Field[Any]) -> tuple[str, str]:
    """Names for sorting by a field, ascending and descending."""
    label = declared.display_label
    if isinstance(declared.element, Temporal):
        return f"{label}, oldest first", f"{label}, newest first"
    if isinstance(declared.element, Numeric):
        return f"{label}, low to high", f"{label}, high to low"
    return f"{label}, A–Z", f"{label}, Z–A"


class SearchParams:
    """A set of parameters for searching ``Meta.index``; see the module docs."""

    params: ClassVar[dict[str, Param[Any]]] = {}

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        collected: dict[str, Param[Any]] = {}
        for base in reversed(cls.__mro__[1:]):
            collected.update(getattr(base, "params", {}))
        for name, value in vars(cls).items():
            if isinstance(value, Param):
                collected[name] = value
        cls.params = collected
        seen: dict[str, str] = {}
        for name, param in collected.items():
            for key in param.keys():
                if key in seen:
                    raise ConfigurationError(
                        f"{cls.__name__}: {name} and {seen[key]} both read {key!r}."
                    )
                seen[key] = name

    @classmethod
    def index(cls) -> type["Index"]:
        index = getattr(getattr(cls, "Meta", None), "index", None)
        if index is None:
            raise ConfigurationError(f"{cls.__name__} needs Meta.index.")
        return index

    @classmethod
    def validate_extraction(cls) -> None:
        """Check all query filter rules once the index's fields are configured."""
        index = cls.index()
        for param in cls.params.values():
            if isinstance(param, Query) and param.extract is not None:
                param.extract.validate(index)

    @classmethod
    def parse(
        cls, data: QueryData | Mapping[str, Any] | None, *, strict: bool = False
    ) -> "ParsedParams":
        """Read and check request data; ``strict`` raises ``InvalidParams`` on errors."""
        query = as_query_data(data)
        values: dict[str, Any] = {}
        errors: dict[str, list[ParamError]] = {}
        for name, param in cls.params.items():
            try:
                values[name] = param.parse(query)
            except ParamError as error:
                errors[name] = [error]
        parsed = ParsedParams(cls, values, errors)
        if strict and errors:
            raise InvalidParams(errors)
        return parsed

    @classmethod
    def openapi(cls) -> list[dict[str, Any]]:
        """OpenAPI query parameter objects for every parameter."""
        return [spec for param in cls.params.values() for spec in param.openapi()]

    @classmethod
    def for_index(
        cls,
        index: type["Index"],
        *,
        facets: Sequence[str] | None = None,
        ranges: Sequence[str] | None = None,
        sorts: Sequence[str] | None = None,
        page: Page | None = None,
        buckets: Mapping[str, Sequence["Band | tuple[str, Any, Any]"]] | None = None,
    ) -> type[Self]:
        """Parameters generated from an index's fields.

        A ``q`` text parameter, a facet per facetable field, a range per
        filterable number or date field and a ``sort`` over the sortable
        fields; ``facets``, ``ranges`` and ``sorts`` limit them to the named
        fields, and ``page`` adds paging. ``buckets`` gives number or date
        fields named ranges (``{"rating": [("4 stars & up", 4, None)]}``),
        which replace that field's facet and range.
        """
        fields = index.public_fields()
        banded = dict(buckets or {})
        unknown = [name for name in banded if name not in fields]
        if unknown:
            raise FieldError(f"No field {', '.join(unknown)} on {index.__name__}.")

        def chosen(
            names: Sequence[str] | None, eligible: Callable[[Field[Any]], bool]
        ) -> Iterator[str]:
            return (
                name
                for name, declared in fields.items()
                if eligible(declared) and (names is None or name in names)
            )

        attrs: dict[str, Any] = {"q": Query()}
        for name, bands in banded.items():
            declared = fields[name]
            if not can_range(declared):
                raise FieldError(
                    f"{index.__name__}.{name} isn't a number or date field; "
                    "named ranges need one."
                )
            attrs[name] = Buckets(
                declared, bands, name=name, help=declared.display_label
            )
        for name in chosen(
            facets,
            lambda f: (
                f.facetable and isinstance(f, Filterable) and f.name not in banded
            ),
        ):
            declared = fields[name]
            assert isinstance(declared, Filterable)
            attrs[name] = Facet(declared, help=declared.display_label)
        for name in chosen(
            ranges, lambda f: f.filterable and can_range(f) and f.name not in banded
        ):
            declared = fields[name]
            assert can_range(declared)
            key = f"{name}_range" if name in attrs else name
            attrs[key] = Range(declared, name=key, help=declared.display_label)
        options: dict[str, tuple[str, Any]] = {
            "": ("Default", ()),
            "relevance": ("Relevance", score.desc()),
        }
        for name in chosen(sorts, lambda f: f.sortable):
            if isinstance(fields[name], PopularityField):
                # Nobody looks for what others left alone.
                options[f"-{name}"] = (
                    fields[name].label or "Most popular",
                    sorting.Sort(name, descending=True),
                )
                continue
            up, down = _sort_labels(fields[name])
            options[name] = (up, sorting.Sort(name))
            options[f"-{name}"] = (down, sorting.Sort(name, descending=True))
        attrs["sort"] = Sort(options)
        if page is not None:
            attrs["page"] = page
        attrs["Meta"] = type("Meta", (), {"index": index})
        return cast(type[Self], type(f"{index.__name__}Params", (cls,), attrs))


def pick_within(
    search: "Search[Any]",
    owner: Any,
    faceted: Iterable[str],
    chosen: Mapping[str, bool] | None = None,
) -> "Search[Any]":
    """``search`` with the nested fields whose facets pick within one
    element (``Search.pick_within``; see ``python_sift.query.picking``).

    It matters where a form has facets on two or more sub-fields of one
    nested field (``faceted`` names the form's facet fields). There, a
    visitor ticking "red" and "M" wants a red M variant, so that's the
    default; ``owner.Meta.pick_within`` (names of nested fields) decides
    instead when declared, and ``chosen`` (the admin's say, by name) over
    both.
    """
    declared = getattr(getattr(owner, "Meta", None), "pick_within", None)
    counts = picking.facets_per_nested(search.index, faceted)
    names = [
        name
        for name, count in counts.items()
        if count >= 2
        and (
            chosen[name]
            if chosen and name in chosen
            else (name in declared if declared is not None else True)
        )
    ]
    if not names:
        return search
    return search.pick_within(*(getattr(search.index, name) for name in names))


@dataclass
class ParsedParams:
    """Parsed request data: values, errors, and the search they make."""

    definition: type[SearchParams]
    values: dict[str, Any]
    errors: dict[str, list[ParamError]]

    @property
    def is_valid(self) -> bool:
        return not self.errors

    def search(self, search: "Search[Any] | None" = None) -> "Search[Any]":
        """Apply the valid values to ``search`` (default: ``Meta.index.search()``):
        pass the search your code scoped for the request (published only, the
        user's own), and the parameters narrow it further. Raises
        ``ParamError`` only for values that can't be checked before applying,
        like a cursor made for another sort.
        """
        index = self.definition.index()
        search = search if search is not None else index.search()
        search = pick_within(
            search,
            self.definition,
            [
                param.field.name
                for param in self.definition.params.values()
                if isinstance(param, Facet)
            ],
        )
        # Paging last: a cursor is checked against the sort it continues.
        ordered = sorted(
            self.definition.params.items(),
            key=lambda item: isinstance(item[1], Page | Cursor),
        )
        for name, param in ordered:
            # An invalid value is dropped: the parameter applies as if it
            # wasn't given (the first page, the default sort).
            value = None if name in self.errors else self.values.get(name)
            search = param.apply(search, value)
        return search

    def facets(self, results: "Results[Any]") -> dict[str, list[dict[str, Any]]]:
        """Each facet parameter's buckets with labels, as JSON."""
        return {
            name: param.describe(results)
            for name, param in self.definition.params.items()
            if isinstance(param, Facet) and param.field.name in results.facets
        }

    def to_json(
        self, results: "Results[Any]", *, fields: Sequence[str] | None
    ) -> dict[str, Any]:
        """Results as JSON: hits limited to ``fields``, plus labelled facets.

        ``fields`` must be given (``None`` means every field), so a public
        endpoint never publishes internal fields by accident.
        """
        return run(self._json(results, fields))

    async def ato_json(
        self, results: "Results[Any]", *, fields: Sequence[str] | None
    ) -> dict[str, Any]:
        """``to_json()`` for async code: the suggestion is awaited."""
        return await arun(self._json(results, fields))

    def _json(
        self, results: "Results[Any]", fields: Sequence[str] | None
    ) -> Steps[dict[str, Any]]:
        data = results.to_json(fields)
        data["facets"] = self.facets(results)
        # "Did you mean" when nothing was found and the backend can suggest:
        # an extra request.
        suggestion = (
            None if results.total else (yield Call(results.suggest, results.asuggest))
        )
        data["suggestion"] = suggestion.text if suggestion is not None else None
        data["errors"] = {
            name: [{"code": e.code, "message": str(e)} for e in errors]
            for name, errors in self.errors.items()
        }
        return data
