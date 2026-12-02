"""Django forms that turn request parameters into searches.

The search fields wrap py-sift's parameters (``sift.params``): conversion,
validation and the request limits (text length, facet selections) are
theirs, and the fields add Django widgets, labels and error messages. A form
can be declared field by field, or generated from a ``SearchParams`` class
with ``form_for()`` so Django pages and other frameworks share one
definition.

A ``SearchForm`` only dispatches: each of its search fields applies its own
value to the search (``apply``) and, for facets, fills its own choices from
the results (``update_from``). Custom fields plug in by mixing in
``SearchInput`` and implementing those methods::

    class InStockField(SearchInput, forms.BooleanField):
        def apply(self, search, value):
            return search.filter(ProductIndex.stock > 0) if value else search

    class ProductSearchForm(SearchForm):
        q = QueryField()
        brand = FacetField(ProductIndex.brand)
        price = RangeField(ProductIndex.price)
        in_stock = InStockField(required=False)
        sort = SortField({"relevance": ("Relevance", score.desc()),
                          "cheapest": ("Cheapest first", ProductIndex.price.asc())})

        class Meta:
            index = ProductIndex
"""

import copy
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol

from django import forms
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.utils.functional import Promise

from sift import params
from sift.fields import Field, ListField
from sift.index import Index
from sift.params import ParamError, SearchParams
from sift.query.facets import Bucket, TermsFacet
from sift.query.nodes import FieldBoost, Range
from sift.query.search import Search
from sift.query.sorting import Sort
from sift.results import Results

type Labels = Mapping[Any, str] | Callable[[Any], str]


class TermsField(Protocol):
    """Index fields that can be faceted by value: keywords, numbers, booleans, lists."""

    name: str

    def terms(self, *, size: int = ..., multi: bool = ...) -> TermsFacet: ...


class RangedField(Protocol):
    """Index fields with ranges: numbers and dates."""

    name: str
    type_name: str

    def range(self, lower: Any, upper: Any) -> Range: ...


class SearchInput:
    """Mixin for form fields that take part in a search."""

    def apply(self, search: Search[Any], value: Any) -> Search[Any]:
        """Return ``search`` with this field's cleaned ``value`` applied."""
        return search

    def update_from(self, results: Results[Any], value: Any) -> None:
        """Adjust the field after the search ran, e.g. to show facet counts."""


def _element(field: Any) -> Field[Any]:
    return field.inner if isinstance(field, ListField) else field


def _invalid(error: ParamError) -> ValidationError:
    return ValidationError(error.message, code=error.code, params=error.params)


class QueryField(SearchInput, forms.CharField):
    """Free-text input. ``fields`` limits and weights where text is matched.

    ``autocomplete_url`` (e.g. ``reverse_lazy("article-autocomplete")``) is
    rendered as ``data-autocomplete-url`` for front-end code to use.

    ``max_length`` defaults to 200 characters, so request input can't make
    for arbitrarily large queries.
    """

    def __init__(
        self,
        *,
        fields: Sequence[Field[Any] | FieldBoost] | None = None,
        autocomplete_url: str | Promise | None = None,
        syntax: bool = False,
        param: params.Text | None = None,
        **kwargs: Any,
    ) -> None:
        self.param = param or params.Text(
            fields=fields,
            max_length=kwargs.get("max_length", params.MAX_TEXT_LENGTH),
            syntax=syntax,
        )
        kwargs.setdefault("required", False)
        kwargs.setdefault("max_length", self.param.max_length)
        attrs: dict[str, Any] = {"type": "search"}
        if (
            autocomplete_url is not None
        ):  # may be lazy (reverse_lazy); render resolves it
            # For front-end code; the browser's own autocomplete would compete.
            attrs |= {"data-autocomplete-url": autocomplete_url, "autocomplete": "off"}
        kwargs.setdefault("widget", forms.TextInput(attrs=attrs))
        super().__init__(**kwargs)

    def apply(self, search: Search[Any], value: Any) -> Search[Any]:
        return self.param.apply(search, value)


class SwatchCheckboxSelectMultiple(forms.CheckboxSelectMultiple):
    """Checkboxes whose values can carry a colour: ``data-swatch`` and a
    ``--sift-swatch`` custom property on the input, for CSS to show."""

    swatches: dict[str, str]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.swatches = {}

    def create_option(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        option = super().create_option(*args, **kwargs)
        swatch = self.swatches.get(str(option["value"]))
        if swatch:
            option["attrs"] = {
                **option["attrs"],
                "data-swatch": swatch,
                "style": f"--sift-swatch: {swatch}",
            }
        return option


class FacetField(SearchInput, forms.MultipleChoiceField):
    """Checkboxes for a facet; choices and counts come from the results.

    ``multi=True`` (the default) makes the facet disjunctive, so users can
    tick several values, at most ``max_selected`` (default 20). ``labels`` maps values to display text (a mapping
    or a callable); counts are appended unless ``show_counts=False``. After
    the search, ``buckets`` holds the raw ``Bucket``s for custom rendering.
    """

    def __init__(
        self,
        field: TermsField | None = None,
        *,
        multi: bool = True,
        size: int = 10,
        labels: Labels | None = None,
        show_counts: bool = True,
        max_selected: int = params.MAX_SELECTED,
        param: params.Facet | None = None,
        **kwargs: Any,
    ) -> None:
        if param is None:
            if field is None:
                raise ImproperlyConfigured("FacetField needs an index field.")
            param = params.Facet(
                field, multi=multi, size=size, labels=labels, max_selected=max_selected
            )
        self.param = param
        kwargs.setdefault("required", False)
        kwargs.setdefault("widget", SwatchCheckboxSelectMultiple)
        super().__init__(**kwargs)
        self.show_counts = show_counts
        self.buckets: tuple[Bucket, ...] = ()

    @property
    def index_field(self) -> Any:
        return self.param.field

    def valid_value(self, value: str) -> bool:
        # Choices only exist after the search runs, so any value is accepted
        # here; to_python() checks that it fits the index field's type.
        return True

    def to_python(self, value: Any) -> list[Any]:
        raw = [item for item in super().to_python(value) if item != ""]
        try:
            return self.param.convert(raw) if raw else []
        except ParamError as error:
            raise _invalid(error) from error

    def validate(self, value: Any) -> None:
        if self.required and not value:
            raise ValidationError(self.error_messages["required"], code="required")

    def apply(self, search: Search[Any], value: Any) -> Search[Any]:
        return self.param.apply(search, value)

    def update_from(self, results: Results[Any], value: Any) -> None:
        self.buckets = self.param.buckets(results)
        self.choices = [
            (self.param.key(bucket.value), self.label_for(bucket))
            for bucket in self.buckets
        ]
        if isinstance(self.widget, SwatchCheckboxSelectMultiple):
            self.widget.swatches = {
                self.param.key(value): colour
                for value, colour in self.param.swatches.items()
            }

    def label_for(self, bucket: Bucket) -> str:
        label = self.param.label(bucket.value)
        return f"{label} ({bucket.count})" if self.show_counts else label


class RangeWidget(forms.MultiWidget):
    def __init__(self, input_type: str = "text") -> None:
        super().__init__(
            {
                "min": forms.TextInput(attrs={"type": input_type}),
                "max": forms.TextInput(attrs={"type": input_type}),
            }
        )

    def decompress(self, value: Any) -> list[Any]:
        return list(value) if value else [None, None]


class RangeField(SearchInput, forms.MultiValueField):
    """Min/max inputs (``<name>_min``, ``<name>_max``) for a number or date field."""

    def __init__(
        self,
        field: RangedField | None = None,
        *,
        param: params.Range | None = None,
        **kwargs: Any,
    ) -> None:
        if param is None:
            try:
                param = params.Range(field)
            except TypeError as exc:
                raise ImproperlyConfigured(
                    f"RangeField needs a number or date field, not {type(field).__name__}."
                ) from exc
        self.param = param
        input_type = {"date": "date", "datetime": "datetime-local"}.get(
            param.field.type_name, "number"
        )
        kwargs.setdefault("required", False)
        kwargs.setdefault("require_all_fields", False)
        kwargs.setdefault("widget", RangeWidget(input_type))
        super().__init__(
            fields=(forms.CharField(required=False), forms.CharField(required=False)),
            **kwargs,
        )

    @property
    def index_field(self) -> Any:
        return self.param.field

    def compress(self, data_list: list[Any]) -> tuple[Any, Any] | None:
        bounds = (list(data_list or []) + ["", ""])[:2]
        if not any(bounds):
            return None
        try:
            return self.param.convert(bounds)
        except ParamError as error:
            raise _invalid(error) from error

    def apply(self, search: Search[Any], value: Any) -> Search[Any]:
        return self.param.apply(search, value)


class SortField(SearchInput, forms.ChoiceField):
    """A choice of sort orders: ``{key: (label, sort or [sorts])}``; the first is the default."""

    def __init__(
        self,
        options: Mapping[str, tuple[str, Sort | Sequence[Sort]]] | None = None,
        *,
        param: params.Sort | None = None,
        **kwargs: Any,
    ) -> None:
        if param is None:
            if options is None:
                raise ImproperlyConfigured("SortField needs its options.")
            param = params.Sort(options)
        self.param = param
        kwargs.setdefault("required", False)
        super().__init__(choices=list(param.labels.items()), **kwargs)

    @property
    def options(self) -> dict[str, tuple[Sort, ...]]:
        return self.param.options

    def apply(self, search: Search[Any], value: Any) -> Search[Any]:
        return self.param.apply(search, value)


class SearchForm(forms.Form):
    """A form whose search fields build a ``Search`` for ``Meta.index``.

    Bind it to ``request.GET``. Invalid fields are left out of the search
    (and show their errors) instead of failing the whole page.
    """

    @property
    def index(self) -> type[Index]:
        index = getattr(getattr(self, "Meta", None), "index", None)
        if index is None:
            raise ImproperlyConfigured(f"{type(self).__name__} needs Meta.index.")
        return index

    def search_values(self) -> dict[str, Any]:
        if not self.is_bound:
            return {}
        self.is_valid()
        return self.cleaned_data

    def get_search(self, search: Search[Any] | None = None) -> Search[Any]:
        """Apply every search field to ``search`` (default: ``Meta.index.search()``)."""
        search = search if search is not None else self.index.search()
        values = self.search_values()
        for name, field in self.fields.items():
            if isinstance(field, SearchInput):
                search = field.apply(search, values.get(name))
        return search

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
        results' facets), ``range`` (inputs ``names``), ``sort`` (with
        ``choices``), ``boolean`` or ``other``.
        """
        described: dict[str, dict[str, Any]] = {}
        for name, field in self.fields.items():
            bound = self[name]
            entry: dict[str, Any] = {"label": str(bound.label)}
            if isinstance(field, QueryField):
                entry.update(kind="query", value=bound.value() or "")
            elif isinstance(field, FacetField):
                entry["kind"] = "facet"
            elif isinstance(field, RangeField):
                raw = bound.value() or ["", ""]
                entry.update(
                    kind="range",
                    names=[f"{name}_min", f"{name}_max"],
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


def formfield_for(param: params.Param[Any]) -> forms.Field | None:
    """The Django form field for a search parameter; None for paging, which views handle."""
    label = param.help if param.help and len(param.help) < 40 else None
    if isinstance(param, params.Text):
        return QueryField(param=param, label=label or "Text")
    if isinstance(param, params.Facet):
        return FacetField(param=param, label=label)
    if isinstance(param, params.Range):
        return RangeField(param=param, label=label or f"{param.name} range")
    if isinstance(param, params.Sort):
        return SortField(param=param, label=label)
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


_configured: dict[type[Index], tuple[Any, type[SearchForm]]] = {}


def configured_form(index: type[Index]) -> type[SearchForm]:
    """A ``SearchForm`` for ``index`` as its configuration (the admin) says.

    Like ``searchform_factory``, with the fields shown in forms (``in_form``),
    in their configured order, labelled as configured and with their facet
    sizes. Keyword, boolean and text fields become checkbox facets; number
    and date fields become ranges, or checkboxes of named ranges when they
    have buckets. The form is rebuilt when the
    configuration changes, so a facet turned on in the admin appears on
    pages using it without a deploy.
    """
    from django_sift import configuration as admin_configuration
    from sift import configuration

    entries = admin_configuration.form_entries(index)
    positions = admin_configuration.default_positions(index)
    settings = configuration.settings_for(index)
    key = (settings.version if settings else "", tuple(sorted(entries.items())))
    cached = _configured.get(index)
    if cached is not None and cached[0] == key:
        return cached[1]
    fields = index.get_fields()
    declared_order = list(fields)
    default = admin_configuration.FormEntry()

    def entry(name: str) -> Any:
        return entries.get(name, default)

    def position(name: str) -> int:
        configured = entries.get(name)
        return configured.position if configured else positions.get(name, 0)

    grouped = {
        declared.grouped_from: declared
        for declared in fields.values()
        if declared.grouped_from
    }
    ordered = sorted(
        (
            name
            for name in fields
            if entry(name).in_form and not fields[name].grouped_from
        ),
        key=lambda name: (position(name), declared_order.index(name)),
    )
    ranged = {
        name
        for name in ordered
        if fields[name].type_name in params.RANGED_TYPES
        and not isinstance(fields[name], ListField)
    }
    banded = {}
    for name in ordered:
        stored = entry(name).buckets
        if stored and admin_configuration.can_have_buckets(fields[name]):
            try:
                banded[name] = admin_configuration.bands(fields[name], stored)
            except (TypeError, ValueError):
                continue  # reported in the admin; the plain range still works
    definition = SearchParams.for_index(
        index,
        facets=[name for name in ordered if name not in ranged],
        ranges=[name for name in ordered if name in ranged],
        sorts=ordered,
        buckets=banded,
    )
    for name, grouped_field in grouped.items():
        if isinstance(definition.params.get(name), params.Facet):
            # Visitors pick groups; the URL keeps the field's own name.
            facet = params.Facet(
                grouped_field,
                name=name,
                help=params.label_of(fields[name]),
                swatches=grouped_field.grouping.swatches(),
            )
            definition.params[name] = facet
            setattr(definition, name, facet)
    for name, param in definition.params.items():
        size = entry(name).facet_size
        if (
            isinstance(param, params.Facet)
            and not isinstance(param, params.Buckets)
            and size
        ):
            param.size = size
    form = form_for(definition)
    # Search box first, then facets and ranges as configured, then sorting.
    names = ["q", *ordered, "sort"]
    form.base_fields = {
        name: form.base_fields[name] for name in names if name in form.base_fields
    }
    form.__name__ = f"{index.__name__}ConfiguredSearchForm"
    _configured[index] = (key, form)
    return form
