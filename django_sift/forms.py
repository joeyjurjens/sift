"""Django forms that turn request parameters into searches.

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

from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol, cast

from django import forms
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.utils.functional import Promise

from django_sift.core.fields import Field, ListField
from django_sift.core.index import Index
from django_sift.core.query.facets import Bucket, TermsFacet
from django_sift.core.query.nodes import FieldBoost, Range
from django_sift.core.query.search import Search
from django_sift.core.query.sorting import Sort, score
from django_sift.core.results import Results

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


def _element(field: object) -> Field[Any]:
    field = cast(Field[Any], field)
    return field.inner if isinstance(field, ListField) else field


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
        **kwargs: Any,
    ) -> None:
        kwargs.setdefault("required", False)
        kwargs.setdefault("max_length", 200)
        attrs: dict[str, Any] = {"type": "search"}
        if (
            autocomplete_url is not None
        ):  # may be lazy (reverse_lazy); render resolves it
            # For front-end code; the browser's own autocomplete would compete.
            attrs |= {"data-autocomplete-url": autocomplete_url, "autocomplete": "off"}
        kwargs.setdefault("widget", forms.TextInput(attrs=attrs))
        super().__init__(**kwargs)
        self.search_fields = fields

    def apply(self, search: Search[Any], value: Any) -> Search[Any]:
        return search.query(value, fields=self.search_fields) if value else search


class FacetField(SearchInput, forms.MultipleChoiceField):
    """Checkboxes for a facet; choices and counts come from the results.

    ``multi=True`` (the default) makes the facet disjunctive, so users can
    tick several values, at most ``max_selected`` (default 20). ``labels`` maps values to display text (a mapping
    or a callable); counts are appended unless ``show_counts=False``. After
    the search, ``buckets`` holds the raw ``Bucket``s for custom rendering.
    """

    def __init__(
        self,
        field: TermsField,
        *,
        multi: bool = True,
        size: int = 10,
        labels: Labels | None = None,
        show_counts: bool = True,
        max_selected: int = 20,
        **kwargs: Any,
    ) -> None:
        kwargs.setdefault("required", False)
        kwargs.setdefault("widget", forms.CheckboxSelectMultiple)
        super().__init__(**kwargs)
        self.max_selected = max_selected
        self.index_field = field
        self.multi = multi
        self.size = size
        self.labels = labels
        self.show_counts = show_counts
        self.buckets: tuple[Bucket, ...] = ()

    def valid_value(self, value: str) -> bool:
        # Choices only exist after the search runs, so any value is accepted
        # here; to_python() checks that it fits the index field's type.
        return True

    def to_python(self, value: Any) -> list[Any]:
        element = _element(self.index_field)
        try:
            return [element.from_json(item) for item in super().to_python(value)]
        except (TypeError, ValueError) as exc:
            raise ValidationError(
                self.error_messages["invalid_choice"], code="invalid_choice"
            ) from exc

    def validate(self, value: Any) -> None:
        if self.required and not value:
            raise ValidationError(self.error_messages["required"], code="required")
        if value and len(value) > self.max_selected:
            raise ValidationError(
                "Select at most %(limit)d values.",
                code="max_selected",
                params={"limit": self.max_selected},
            )

    def apply(self, search: Search[Any], value: Any) -> Search[Any]:
        facet = self.index_field.terms(size=self.size, multi=self.multi)
        return search.facet(facet.select(*(value or ())))

    def update_from(self, results: Results[Any], value: Any) -> None:
        self.buckets = results.facets[self.index_field.name].buckets
        element = _element(self.index_field)
        self.choices = [
            (str(element.to_json(bucket.value)), self.label_for(bucket))
            for bucket in self.buckets
        ]

    def label_for(self, bucket: Bucket) -> str:
        if isinstance(self.labels, Mapping):
            label = self.labels.get(bucket.value, str(bucket.value))
        elif self.labels is not None:
            label = self.labels(bucket.value)
        else:
            label = str(bucket.value)
        return f"{label} ({bucket.count})" if self.show_counts else label


_RANGE_INPUTS: dict[str, type[forms.Field]] = {
    "integer": forms.IntegerField,
    "float": forms.FloatField,
    "decimal": forms.DecimalField,
    "date": forms.DateField,
    "datetime": forms.DateTimeField,
}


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

    def __init__(self, field: RangedField, **kwargs: Any) -> None:
        input_class = _RANGE_INPUTS.get(field.type_name)
        if input_class is None:
            raise ImproperlyConfigured(
                f"RangeField needs a number or date field, not {type(field).__name__}."
            )
        input_type = {"date": "date", "datetime": "datetime-local"}.get(
            field.type_name, "number"
        )
        kwargs.setdefault("required", False)
        kwargs.setdefault("require_all_fields", False)
        kwargs.setdefault("widget", RangeWidget(input_type))
        super().__init__(
            fields=(input_class(required=False), input_class(required=False)), **kwargs
        )
        self.index_field = field

    def compress(self, data_list: list[Any]) -> tuple[Any, Any] | None:
        lower, upper = (data_list or [None, None])[:2]
        return None if lower is None and upper is None else (lower, upper)

    def apply(self, search: Search[Any], value: Any) -> Search[Any]:
        if not value:
            return search
        return search.filter(self.index_field.range(*value))


class SortField(SearchInput, forms.ChoiceField):
    """A choice of sort orders: ``{key: (label, sort or [sorts])}``; the first is the default."""

    def __init__(
        self, options: Mapping[str, tuple[str, Sort | Sequence[Sort]]], **kwargs: Any
    ) -> None:
        kwargs.setdefault("required", False)
        super().__init__(
            choices=[(key, label) for key, (label, _) in options.items()], **kwargs
        )
        self.options = {
            key: (sorts,) if isinstance(sorts, Sort) else tuple(sorts)
            for key, (_, sorts) in options.items()
        }

    def apply(self, search: Search[Any], value: Any) -> Search[Any]:
        key = value or next(iter(self.options), None)
        return search.order_by(*self.options[key]) if key else search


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

    def facet_fields(self) -> list[forms.BoundField]:
        """The bound facet fields, for templates that render them apart."""
        return [
            self[name]
            for name, field in self.fields.items()
            if isinstance(field, FacetField)
        ]


def searchform_factory(
    index: type[Index],
    *,
    facets: Sequence[str] | None = None,
    ranges: Sequence[str] | None = None,
    sorts: Sequence[str] | None = None,
    form: type[SearchForm] = SearchForm,
) -> type[SearchForm]:
    """A ``SearchForm`` for ``index`` generated from its fields, like ``modelform_factory``.

    Includes a ``q`` text field, a ``FacetField`` per facetable field, a
    ``RangeField`` per filterable number or date field and a ``sort`` choice
    over the sortable fields. ``facets``, ``ranges`` and ``sorts`` limit them
    to the named fields.
    """
    fields = index.get_fields()

    def chosen(
        names: Sequence[str] | None, eligible: Callable[[Field[Any]], bool]
    ) -> list[str]:
        return [
            name
            for name, field in fields.items()
            if eligible(field) and (names is None or name in names)
        ]

    attrs: dict[str, Any] = {"q": QueryField(label="Text")}
    for name in chosen(
        facets, lambda field: field.facetable and hasattr(field, "terms")
    ):
        attrs[name] = FacetField(cast(TermsField, fields[name]))
    for name in chosen(
        ranges,
        lambda field: (
            field.filterable
            and field.type_name in _RANGE_INPUTS
            and not isinstance(field, ListField)
        ),
    ):
        attrs[f"{name}_range" if name in attrs else name] = RangeField(
            cast(RangedField, fields[name]), label=f"{name} range"
        )
    options: dict[str, tuple[str, Sort | Sequence[Sort]]] = {
        "": ("Default", ()),
        "relevance": ("Relevance", score.desc()),
    }
    for name in chosen(sorts, lambda field: field.sortable):
        options[name] = (f"{name} ↑", Sort(name))
        options[f"-{name}"] = (f"{name} ↓", Sort(name, descending=True))
    attrs["sort"] = SortField(options)
    attrs["Meta"] = type("Meta", (), {"index": index})
    return type(f"{index.__name__}SearchForm", (form,), attrs)
