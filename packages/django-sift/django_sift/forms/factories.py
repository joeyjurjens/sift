"""Search forms generated from definitions, like ``modelform_factory``:
from a ``SearchParams`` class, or from an index's fields."""

from collections.abc import Mapping, Sequence
from typing import Any

from django import forms
from django.utils.translation import gettext_lazy as _

from django_sift.forms.fields import (
    DateRangeField,
    FacetField,
    QueryField,
    RangeField,
    SortField,
)
from django_sift.forms.form import SearchForm
from python_sift import params
from python_sift.params import SearchParams
from python_sift.schema.index import Index


def formfield_for(param: params.Param[Any]) -> forms.Field | None:
    """The Django form field for a search parameter; None for paging, which views handle."""
    # A short help ("Length") names the field; a sentence ("Text to search
    # for.", the defaults) explains it instead.
    help = param.help or ""
    label = help if help and len(help) < 40 and not help.endswith(".") else None
    if isinstance(param, params.Query):
        return QueryField(param=param, label=label or _("Search"))
    if isinstance(param, params.Facet):
        return FacetField(param=param, label=label)
    if isinstance(param, params.Range):
        return RangeField(param=param, label=label or f"{param.name} range")
    if isinstance(param, params.DateRange):
        return DateRangeField(param=param, label=label or param.name)
    if isinstance(param, params.Sort):
        return SortField(param=param, label=label or _("Sort"))
    return None


def form_for(
    definition: type[SearchParams], *, form: type[SearchForm] = SearchForm
) -> type[SearchForm]:
    """A ``SearchForm`` with a field per parameter of ``definition``."""
    attrs: dict[str, Any] = {}
    for name, param in definition.params.items():
        field = formfield_for(param)
        if field is not None:
            attrs[name] = field
    attrs["Meta"] = type("Meta", (), {"index": definition.index()})
    return type(f"{definition.__name__}Form", (form,), attrs)


def searchform_factory(
    index: type[Index],
    *,
    facets: Sequence[str] | None = None,
    ranges: Sequence[str] | None = None,
    sorts: Sequence[str] | None = None,
    buckets: Mapping[str, Sequence[params.Band | tuple[str, Any, Any]]] | None = None,
    form: type[SearchForm] = SearchForm,
) -> type[SearchForm]:
    """A ``SearchForm`` for ``index`` generated from its fields, like ``modelform_factory``.

    Includes a ``q`` text field, a ``FacetField`` per facetable field, a
    ``RangeField`` per filterable number or date field and a ``sort`` choice
    over the sortable fields (see ``SearchParams.for_index``). ``facets``,
    ``ranges`` and ``sorts`` limit them to the named fields. ``buckets``
    turns number or date fields into checkboxes of named ranges, e.g.
    ``{"rating": [("4 stars & up", 4, None), ("3 stars & up", 3, None)]}``.
    """
    definition = SearchParams.for_index(
        index, facets=facets, ranges=ranges, sorts=sorts, buckets=buckets
    )
    generated = form_for(definition, form=form)
    generated.__name__ = f"{index.__name__}SearchForm"
    return generated
