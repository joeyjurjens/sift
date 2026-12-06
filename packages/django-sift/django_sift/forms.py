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
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from django import forms
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.forms.boundfield import BoundWidget
from django.http import QueryDict
from django.template.loader import render_to_string
from django.utils.functional import Promise
from django.utils.translation import gettext as _

from django_sift import managed_forms
from django_sift import widgets as sift_widgets
from sift import params
from sift.params import ParamError, SearchParams
from sift.query.facets import Bucket, TermsFacet
from sift.query.nodes import FieldBoost, Range
from sift.query.search import Search
from sift.query.sorting import Sort
from sift.results import Results
from sift.schema.fields import Field, ListField
from sift.schema.index import Index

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
    """Free-text input. ``fields`` limits and weights where text is matched;
    ``profile`` names the search profile it's read with instead
    (``sift.query.profiles``; default ``main``).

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
        profile: str | None = None,
        param: params.Text | None = None,
        **kwargs: Any,
    ) -> None:
        self.param = param or params.Text(
            fields=fields,
            max_length=kwargs.get("max_length", params.MAX_TEXT_LENGTH),
            syntax=syntax,
            profile=profile,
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


class FacetField(SearchInput, forms.MultipleChoiceField):
    """Checkboxes for a facet; choices and counts come from the results.

    ``multi=True`` (the default) makes the facet disjunctive, so users can
    tick several values, at most ``max_selected`` (default 20). ``labels``
    maps values to display text (a mapping or a callable); counts are
    appended unless ``show_counts=False``. ``widget`` is how the values
    show, by name (``"checkboxes"``, ``"toggle"``,
    ``"dropdown"``; see ``django_sift.widgets``) or as a widget; yes/no
    fields default to one checkbox. A facet without values for the search,
    and nothing ticked, isn't rendered (``hide_empty=False`` shows it). ``widget_options`` sets the widget's
    options, e.g. ``{"visible": 5, "search": "always"}`` for checkboxes.
    Render the whole facet with
    ``{{ field.as_field_group }}``. After the search, ``buckets`` holds the
    raw ``Bucket``s for custom rendering.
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
        widget_options: Mapping[str, Any] | None = None,
        hide_empty: bool = True,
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
        self.chosen_widget = kwargs.get("widget") is not None
        """Whether the code chose the widget, rather than taking the default."""
        kwargs["widget"] = (
            sift_widgets.WIDGETS[kwargs.get("widget") or self._default_widget()]
            if isinstance(kwargs.get("widget"), str | None)
            else kwargs["widget"]
        )
        super().__init__(**kwargs)
        self.template_name = getattr(self.widget, "field_template", None)
        self.show_counts = show_counts
        self.buckets: tuple[Bucket, ...] = ()
        self.ticked: set[str] = set()
        """The keys of the values ticked in this request."""
        self.hide_empty = hide_empty
        """Leave the facet out when the search has no values for it and
        nothing in it is ticked, rather than showing it empty."""
        if widget_options:
            try:
                self.configure_widget(widget_options)
            except ValidationError as error:
                raise ImproperlyConfigured(
                    f"widget_options: {' '.join(error.messages)}"
                ) from error

    @property
    def shown(self) -> bool:
        """Whether the facet renders: it has values, something in it is
        ticked, or it shows even when empty (``hide_empty=False``)."""
        return not self.hide_empty or bool(self.buckets) or bool(self.ticked)

    @property
    def bucketed(self) -> bool:
        """Whether the values are named ranges (``params.Buckets``)."""
        return isinstance(self.param, params.Buckets)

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
        self.ticked = {self.param.key(item) for item in value or ()}
        self.show(self.param.buckets(results))

    def show(self, buckets: tuple[Bucket, ...]) -> None:
        """Offer ``buckets`` as the choices, with their looks: the facet's
        values after a search, or those a search box found."""
        self.buckets = buckets
        options = getattr(self.widget, "facet_choices", None)
        self.choices = (
            options(self, self.buckets)
            if options is not None
            else [
                (self.param.key(bucket.value), self.label_for(bucket))
                for bucket in self.buckets
            ]
        )
        shown = [
            k for k in getattr(self.widget, "shows", ()) if k in self.param.kinds()
        ]
        if shown:
            self.widget.looks = {
                self.param.key(bucket.value): {
                    kind: found
                    for kind in shown
                    if (found := self.param.look(kind, bucket.value)) is not None
                }
                for bucket in self.buckets
            }

    def _default_widget(self) -> str:
        return sift_widgets.default_for(self.param.field, bucketed=self.bucketed)

    def use_widget(self, name: str) -> None:
        """Show the facet with the widget registered as ``name``."""
        self.widget = sift_widgets.WIDGETS[name]()
        self.template_name = self.widget.field_template
        self.chosen_widget = True

    def configure_widget(
        self, options: Mapping[str, Any], *, strict: bool = True
    ) -> None:
        """Set the widget's options (see ``widgets.clean_options``)."""
        configure = getattr(self.widget, "configure", None)
        if configure is not None:
            configure(
                sift_widgets.clean_options(type(self.widget), options, strict=strict)
            )

    def option_html(self, bound: forms.BoundField) -> dict[str, str]:
        """Each current choice's markup by its value, from the widget's
        ``option_template``: what a search box adds to the list."""
        template = getattr(self.widget, "option_template", None)
        if template is None:
            return {}
        # Without ids: the page already has its own options' ids, and each
        # label wraps its box.
        choices = (
            BoundWidget(self.widget, option, bound.form.renderer)
            for option in self.widget.subwidgets(bound.html_name, bound.value(), {})
        )
        return {
            str(choice.data["value"]): render_to_string(template, {"choice": choice})
            for choice in choices
        }

    def label_for(self, bucket: Bucket) -> str:
        label = self.param.label(bucket.value)
        return f"{label} ({bucket.count})" if self.show_counts else label


class RangeWidget(forms.MultiWidget):
    """Two inputs, each named for screen readers: one ``<label>`` can't name
    both, so each says which end it is, with the field's label."""

    def __init__(
        self,
        input_type: str = "text",
        ends: Sequence[tuple[str, str, str]] | None = None,
    ) -> None:
        # (suffix, what the end is, placeholder) per input.
        self.ends = list(
            ends or (("min", _("minimum"), _("min")), ("max", _("maximum"), _("max")))
        )
        super().__init__(
            {
                suffix: forms.TextInput(attrs={"type": input_type})
                for suffix, _end, _short in self.ends
            }
        )

    def get_context(
        self, name: str, value: Any, attrs: dict[str, Any] | None
    ) -> dict[str, Any]:
        context = super().get_context(name, value, attrs)
        label = getattr(self, "field_label", "") or name.replace("_", " ")
        for widget, (_suffix, end, short) in zip(
            context["widget"]["subwidgets"], self.ends, strict=True
        ):
            widget["attrs"].setdefault("aria-label", f"{label}, {end}")
            widget["attrs"].setdefault("placeholder", short)
        return context

    def decompress(self, value: Any) -> list[Any]:
        return list(value) if value else [None, None]


class BoundsField(SearchInput, forms.MultiValueField):
    """Two inputs for the ends of a span (``<name>_<suffix>`` each), either
    left empty: what ranges and periods share. Forms read ``suffixes`` for
    the query keys a filter takes, to show, remove and count it."""

    param: params.Range | params.Period
    suffixes: tuple[str, str]
    kind: str
    """What ``SearchForm.describe()`` calls it, for JavaScript front ends."""

    def __init__(
        self, *, input_type: str, ends: Sequence[tuple[str, str, str]], **kwargs: Any
    ) -> None:
        kwargs.setdefault("required", False)
        kwargs.setdefault("require_all_fields", False)
        kwargs.setdefault("widget", RangeWidget(input_type, ends))
        super().__init__(
            fields=(forms.CharField(required=False), forms.CharField(required=False)),
            **kwargs,
        )

    @property
    def index_field(self) -> Any:
        return self.param.field

    def keys(self, name: str) -> list[str]:
        """The query keys for this field as ``name`` (with the form's prefix)."""
        return [f"{name}_{suffix}" for suffix in self.suffixes]

    def get_bound_field(
        self, form: forms.BaseForm, field_name: str
    ) -> forms.BoundField:
        # The label as it is when rendered: the admin may have changed it.
        if isinstance(self.widget, RangeWidget):
            self.widget.field_label = str(self.label or field_name.replace("_", " "))
        return super().get_bound_field(form, field_name)

    def compress(self, data_list: list[Any]) -> tuple[Any, Any] | None:
        ends = (list(data_list or []) + ["", ""])[:2]
        if not any(ends):
            return None
        try:
            return self.param.convert(ends)
        except ParamError as error:
            raise _invalid(error) from error

    def apply(self, search: Search[Any], value: Any) -> Search[Any]:
        return self.param.apply(search, value)


class RangeField(BoundsField):
    """Min/max inputs (``<name>_min``, ``<name>_max``) for a number or date field."""

    suffixes = ("min", "max")
    kind = "range"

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
        super().__init__(
            input_type=input_type,
            ends=(("min", _("minimum"), _("min")), ("max", _("maximum"), _("max"))),
            **kwargs,
        )


class PeriodField(BoundsField):
    """First and last day inputs (``<name>_from``, ``<name>_to``) for a
    period field (``sift.Period``): one period must cover the days, or
    overlap them or lie within them (``relation``)."""

    suffixes = ("from", "to")
    kind = "period"

    def __init__(
        self,
        field: Any = None,
        *,
        relation: Literal["covers", "overlaps", "within"] = "covers",
        param: params.Period | None = None,
        **kwargs: Any,
    ) -> None:
        if param is None:
            try:
                param = params.Period(field, relation=relation)
            except TypeError as exc:
                raise ImproperlyConfigured(
                    f"PeriodField needs a sift.Period field, not {field!r}."
                ) from exc
        self.param = param
        input_type = (
            "datetime-local" if param.field.start.type_name == "datetime" else "date"
        )
        super().__init__(
            input_type=input_type,
            ends=(("from", _("first day"), _("from")), ("to", _("last day"), _("to"))),
            **kwargs,
        )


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
    adjust the form on top of its code; see ``django_sift.managed_forms``.

    Facets on two or more sub-fields of a nested field pick within one
    element: "red" and "M" find a red M variant, and the counts follow
    (``sift.query.picking``). ``Meta.pick_within`` lists the nested fields that do
    (``[]``: none), and the admin can switch it per form.
    """

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        meta = getattr(cls, "Meta", None)
        if getattr(meta, "manageable", False) and not getattr(meta, "generated", False):
            managed_forms.register(cls)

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
            managed_forms.adjust(self)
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

    def get_search(self, search: Search[Any] | None = None) -> Search[Any]:
        """Apply every search field to ``search`` (default: ``Meta.index.search()``)."""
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
            managed_forms.picking(self),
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


def formfield_for(param: params.Param[Any]) -> forms.Field | None:
    """The Django form field for a search parameter; None for paging, which views handle."""
    label = param.help if param.help and len(param.help) < 40 else None
    if isinstance(param, params.Text):
        return QueryField(param=param, label=label or "Text")
    if isinstance(param, params.Facet):
        return FacetField(param=param, label=label)
    if isinstance(param, params.Range):
        return RangeField(param=param, label=label or f"{param.name} range")
    if isinstance(param, params.Period):
        return PeriodField(param=param, label=label or param.name)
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
