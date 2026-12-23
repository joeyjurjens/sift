"""The search fields: each wraps a python-sift parameter (``python_sift.params``),
which converts, validates and applies the value, and adds a Django widget,
a label and error messages."""

import datetime as dt
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from django import forms
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.forms.boundfield import BoundWidget
from django.forms.utils import from_current_timezone
from django.template.loader import render_to_string
from django.utils.functional import Promise
from django.utils.translation import gettext as _

from django_sift import widgets as sift_widgets
from python_sift import params
from python_sift.display.looks import ValueLabels
from python_sift.exceptions import FieldError, ParamError
from python_sift.interpret import QueryFilters
from python_sift.query.nodes import FieldBoost
from python_sift.query.search import Search
from python_sift.query.sorting import Sort
from python_sift.results import Bucket, Results
from python_sift.schema.fields import Field, Filterable, Ordered


class SearchInput:
    """Mixin for form fields that take part in a search."""

    def apply(self, search: Search[Any], value: Any) -> Search[Any]:
        """Return ``search`` with this field's cleaned ``value`` applied."""
        return search

    def update_from(self, results: Results[Any], value: Any) -> None:
        """Adjust the field after the search ran, e.g. to show facet counts."""


def _invalid(error: ParamError) -> ValidationError:
    return ValidationError(error.message, code=error.code, params=error.params)


class QueryField(SearchInput, forms.CharField):
    """Free-text input. ``fields`` limits and weights where text is matched;
    ``profile`` names the search profile it's read with instead
    (``python_sift.query.profiles``; default ``main``).

    ``autocomplete_url`` (e.g. ``reverse_lazy("article-autocomplete")``) is
    rendered as ``data-autocomplete-url`` for front-end code to use.

    The last word also matches as the start of a word, so a page that
    searches as people type finds "train" from "trai"; whole words rank
    first. ``prefix_last=False`` matches whole words only.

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
        prefix_last: bool = True,
        min_prefix_length: int = 1,
        extract: QueryFilters | None = None,
        param: params.Query | None = None,
        **kwargs: Any,
    ) -> None:
        self.param = param or params.Query(
            fields=fields,
            max_length=kwargs.get("max_length", params.MAX_TEXT_LENGTH),
            syntax=syntax,
            profile=profile,
            prefix_last=prefix_last,
            min_prefix_length=min_prefix_length,
            extract=extract,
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
        field: Filterable[Any] | None = None,
        *,
        multi: bool = True,
        size: int = 10,
        labels: ValueLabels | None = None,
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
        return sift_widgets.default_for(
            self.param.field.element, bucketed=self.bucketed
        )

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

    param: params.Range | params.DateRange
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
            lowest, highest = self.param.convert(ends)
        except ParamError as error:
            raise _invalid(error) from error
        # Typed moments are in the current time zone, as in Django's own
        # forms; sift reads naive ones as UTC.
        return _in_current_zone(lowest), _in_current_zone(highest)

    def apply(self, search: Search[Any], value: Any) -> Search[Any]:
        return self.param.apply(search, value)


def _in_current_zone(value: Any) -> Any:
    if isinstance(value, dt.datetime):
        return from_current_timezone(value)
    return value


class RangeField(BoundsField):
    """Min/max inputs (``<name>_min``, ``<name>_max``) for a number or date field."""

    suffixes = ("min", "max")
    kind = "range"

    def __init__(
        self,
        field: Ordered[Any] | None = None,
        *,
        param: params.Range | None = None,
        **kwargs: Any,
    ) -> None:
        if param is None:
            if field is None:
                raise ImproperlyConfigured("RangeField needs an index field.")
            try:
                param = params.Range(field)
            except FieldError as exc:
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


class DateRangeField(BoundsField):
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
        param: params.DateRange | None = None,
        **kwargs: Any,
    ) -> None:
        if param is None:
            try:
                param = params.DateRange(field, relation=relation)
            except FieldError as exc:
                raise ImproperlyConfigured(
                    f"DateRangeField needs a sift.Period field, not {field!r}."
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
