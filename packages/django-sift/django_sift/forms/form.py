"""``SearchForm``: dispatches to its search fields, and knows what the
request ticked (the active filters, removing them, the query string)."""

import copy
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from django import forms
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.http import QueryDict
from django.utils.translation import gettext as _

from django_sift.forms import managed
from django_sift.forms.fields import (
    BoundsField,
    FacetField,
    QueryField,
    SearchInput,
    SortField,
)
from python_sift import params
from python_sift.params import SearchParams
from python_sift.query.search import Search
from python_sift.results import Results
from python_sift.schema.index import Index


@dataclass(frozen=True)
class Selected:
    """One active filter, as visitors see it above the results: “Colour:
    Blue ×”. ``remove`` is what a ``sift_remove`` button sends to drop it;
    ``params`` the query string without it, for front ends that build their
    own requests."""

    name: str
    field: str
    label: str
    remove: str
    params: str


REMOVE = "sift_remove"
"""A submit button's name for dropping filters: ``color=Blue`` drops one
value, ``price`` a whole filter, ``*`` all of them. Buttons rather than
links, so crawlers following links never find filtered pages."""
CLEAR = "*"
RESET = ("page", "cursor")
"""Paging that starts over when filters change."""
MAX_FILTERS = 30


class SearchForm(forms.Form):
    """A form whose search fields build a ``Search`` for ``Meta.index``.

    Bind it to ``request.GET``. Invalid fields are left out of the search
    (and show their errors) instead of failing the whole page.

    With ``Meta.manageable = True`` and a stable ``Meta.key``, the admin can
    adjust the form on top of its code; see ``django_sift.forms.managed``.

    Facets on two or more sub-fields of a nested field pick within one
    element: "red" and "M" find a red M variant, and the counts follow
    (``python_sift.query.picking``). ``Meta.pick_within`` lists the nested fields that do
    (``[]``: none), and the admin can switch it per form.
    """

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        meta = getattr(cls, "Meta", None)
        if getattr(meta, "manageable", False) and not getattr(meta, "generated", False):
            managed.register(cls)

    def __init__(
        self, *args: Any, context: Mapping[str, Any] | None = None, **kwargs: Any
    ) -> None:
        super().__init__(*args, **kwargs)
        self.context: Mapping[str, Any] = context or {}
        """What the page is about, e.g. ``{"category": "shoes"}`` on a
        category page: the admin's rules for the form (``models.FormRule``)
        read it along with what the visitor picked. Views pass their URL's
        values (``SearchView.get_form_context()``)."""
        if getattr(getattr(self, "Meta", None), "manageable", False):
            managed.adjust(self)
        self.removed = False
        """Whether the request dropped filters (``sift_remove``): views then
        redirect to the clean URL, ``self.data``."""
        if self.is_bound and REMOVE in self.data:
            self.data = self._without_removed(self.query())
            self.removed = True

    @property
    def max_filters(self) -> int:
        """How many filter values one request may set (``Meta.max_filters``,
        default 30): crafted URLs with hundreds can't make every search costly."""
        return int(getattr(getattr(self, "Meta", None), "max_filters", MAX_FILTERS))

    def _filter_keys(self, name: str, field: Any) -> list[str]:
        """The query keys a filter field reads, with the form's prefix."""
        key = self.add_prefix(name)
        if isinstance(field, BoundsField):
            return field.keys(key)
        return [key]

    def _filters(self) -> dict[str, Any]:
        return {
            name: field
            for name, field in self.fields.items()
            if isinstance(field, FacetField | BoundsField)
        }

    def _without_removed(self, data: QueryDict) -> QueryDict:
        for token in data.getlist(REMOVE):
            name, _sep, key = token.partition("=")
            dropped = self._filters() if token == CLEAR else {}
            if name in self._filters() and token != CLEAR:
                dropped = {name: self.fields[name]}
            for each, field in dropped.items():
                for query_key in self._filter_keys(each, field):
                    kept = (
                        [v for v in data.getlist(query_key) if v != key]
                        if key and isinstance(field, FacetField)
                        else []
                    )
                    if kept:
                        data.setlist(query_key, kept)
                    else:
                        data.pop(query_key, None)
        data.pop(REMOVE, None)
        for key in RESET:
            data.pop(key, None)
        # A plain form submission sends every empty input; the clean URL doesn't.
        for key in list(data):
            kept = [value for value in data.getlist(key) if value != ""]
            if kept:
                data.setlist(key, kept)
            else:
                data.pop(key)
        return data

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or {}
        filters = self._filters()
        count = sum(
            len(value) if isinstance(value, list) else 1
            for name, value in cleaned.items()
            if name in filters and value
        )
        if count > self.max_filters:
            for name in filters:
                cleaned.pop(name, None)
            raise ValidationError(
                _("Too many filters at once (%(count)d); at most %(limit)d."),
                code="max_filters",
                params={"count": count, "limit": self.max_filters},
            )
        return cleaned

    @classmethod
    def get_index(cls) -> type[Index]:
        """``Meta.index``: what views, the API and checks search with this form."""
        index = getattr(getattr(cls, "Meta", None), "index", None)
        if index is None:
            raise ImproperlyConfigured(f"{cls.__name__} needs Meta.index.")
        return index

    @property
    def index(self) -> type[Index]:
        return self.get_index()

    def typed(self) -> str:
        """The text the visitor searched for, from the search boxes."""
        if not self.is_valid():
            return ""
        return " ".join(
            str(self.cleaned_data.get(name) or "")
            for name, field in self.fields.items()
            if isinstance(field, QueryField)
        ).strip()

    def search_values(self) -> dict[str, Any]:
        if not self.is_bound:
            return {}
        self.is_valid()
        return self.cleaned_data

    def apply_to(self, search: Search[Any] | None = None) -> Search[Any]:
        """``search`` (default: ``Meta.index.search()``) with every search
        field applied. Views call it from ``build_search(form)``."""
        search = search if search is not None else self.index.search()
        # Facets on a nested field's sub-fields may pick within one element.
        search = params.pick_within(
            search,
            self,
            [
                field.param.field.name
                for field in self.fields.values()
                if isinstance(field, FacetField)
            ],
            managed.picking(self),
        )
        values = self.search_values()
        for name, field in self.fields.items():
            if isinstance(field, SearchInput):
                search = field.apply(search, values.get(name))
        return search

    def selected(self, *, reset: Sequence[str] = RESET) -> list[Selected]:
        """The active filters: every picked facet value and every range,
        each with what drops just it. Paging (``reset``) starts over when a
        filter goes. Render them with ``sift/selected.html``, or your own."""
        if not self.is_bound:
            return []
        values = self.search_values()
        found: list[Selected] = []
        for name, field in self._filters().items():
            label = str(self[name].label)
            if isinstance(field, FacetField):
                keys = [k for k in self.query().getlist(self.add_prefix(name)) if k]
                chip = getattr(field.widget, "chip", None)
                for value in values.get(name) or ():
                    key = field.param.key(value)
                    shown = (chip(field, value) if chip else None) or label
                    found.append(
                        Selected(
                            name,
                            label,
                            str(shown),
                            f"{name}={key}",
                            self._params(
                                reset,
                                {self.add_prefix(name): [k for k in keys if k != key]},
                            ),
                        )
                    )
            elif values.get(name):
                lower, upper = values[name]
                shown = (
                    f"{lower} – {upper}"
                    if lower is not None and upper is not None
                    else _("from %(value)s") % {"value": lower}
                    if lower is not None
                    else _("up to %(value)s") % {"value": upper}
                )
                found.append(
                    Selected(
                        name,
                        label,
                        shown,
                        name,
                        self._params(
                            reset, dict.fromkeys(self._filter_keys(name, field), [])
                        ),
                    )
                )
        return found

    def clear_filters(self, *, reset: Sequence[str] = RESET) -> str:
        """The query string with no filters: the search and sorting stay."""
        return self._params(
            reset,
            {
                key: []
                for name, field in self._filters().items()
                for key in self._filter_keys(name, field)
            },
        )

    def query(self) -> QueryDict:
        """The bound data as a query, whatever it was given as."""
        if isinstance(self.data, QueryDict):
            return self.data.copy()
        data = QueryDict(mutable=True)
        for key, value in self.data.items():
            data.setlist(
                key, list(value) if isinstance(value, list | tuple) else [value]
            )
        return data

    def _params(self, reset: Sequence[str], changes: dict[str, list[str]]) -> str:
        data = self.query()
        for key in reset:
            data.pop(key, None)
        for key, kept in changes.items():
            if kept:
                data.setlist(key, kept)
            else:
                data.pop(key, None)
        return "?" + data.urlencode()

    def update_from(self, results: Results[Any]) -> None:
        """Let fields reflect the results, e.g. facet choices and counts."""
        values = self.search_values()
        for name, field in self.fields.items():
            if isinstance(field, SearchInput):
                field.update_from(results, values.get(name))

    @classmethod
    def params(cls) -> type[SearchParams]:
        """The form's fields as ``SearchParams``, e.g. for OpenAPI or other frameworks."""
        attrs: dict[str, Any] = {
            name: copy.copy(param)
            for name, field in cls.base_fields.items()
            if isinstance(param := getattr(field, "param", None), params.Param)
        }
        for name, param in attrs.items():
            param.name = name
        index = getattr(getattr(cls, "Meta", None), "index", None)
        attrs["Meta"] = type("Meta", (), {"index": index})
        return type(f"{cls.__name__}Params", (SearchParams,), attrs)

    def describe(self) -> dict[str, dict[str, Any]]:
        """The fields as JSON, so a JavaScript front end can render the form
        (labels, sort options, current values) without repeating it.

        ``kind`` is ``query``, ``facet`` (its values and counts are in the
        results' facets), ``range`` or ``period`` (inputs ``names``), ``sort`` (with
        ``choices``), ``boolean`` or ``other``.
        """
        described: dict[str, dict[str, Any]] = {}
        for name, field in self.fields.items():
            bound = self[name]
            entry: dict[str, Any] = {"label": str(bound.label)}
            if isinstance(field, QueryField):
                entry.update(kind="query", value=bound.value() or "")
            elif isinstance(field, FacetField):
                entry.update(
                    kind="facet",
                    widget=getattr(field.widget, "name", ""),
                    options=getattr(field.widget, "configured", {}),
                    searchable=getattr(field.widget, "searchable", False),
                )
            elif isinstance(field, BoundsField):
                raw = bound.value() or ["", ""]
                entry.update(
                    kind=field.kind,
                    names=field.keys(bound.html_name),
                    values=[value or "" for value in raw],
                )
            elif isinstance(field, SortField):
                entry.update(
                    kind="sort",
                    value=bound.value() or next(iter(field.param.labels), ""),
                    choices=[
                        {"value": key, "label": str(label)}
                        for key, label in field.param.labels.items()
                    ],
                )
            elif isinstance(field, forms.BooleanField):
                entry.update(kind="boolean", value=bool(bound.value()))
            else:
                entry.update(kind="other", value=bound.value())
            described[name] = entry
        return described

    def facet_fields(self) -> list[forms.BoundField]:
        """The bound facet fields, for templates that render them apart."""
        return [
            self[name]
            for name, field in self.fields.items()
            if isinstance(field, FacetField)
        ]

    def other_fields(self) -> list[forms.BoundField]:
        """The bound fields that aren't facets, the search box or sorting:
        ranges, custom inputs. With ``facet_fields``, a template can render
        whatever the form holds, including what the admin adds."""
        return [
            self[name]
            for name, field in self.fields.items()
            if not isinstance(field, FacetField | QueryField | SortField)
        ]
