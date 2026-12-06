"""How a facet shows its values: checkboxes, one box for yes/no, a
dropdown. Colours and images set for values (``sift.display.looks``) show beside
the labels of whichever widget lists them. Each is a Django widget with a template for the whole facet
(``{{ field.as_field_group }}``), so pages render any facet with one line,
and a project can override a widget's templates or register its own.

A facet picks its widget in code (``FacetField(field, widget="dropdown")``)
or in the admin, per search page. The JSON a form describes names the
widget, for front ends rendering in JavaScript.

A widget's options (how many values show before “Show more”, a search box,
stars out of how many) are a small Django form, ``options_form``, so the
admin, the assistant and code check them the same way:
``FacetField(field, widget="checkboxes", widget_options={"visible": 5})``.
"""

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, ClassVar, Protocol

from django import forms
from django.utils.translation import gettext_lazy as _

from sift.display.looks import COLOUR, IMAGE, SYMBOL
from sift.query.facets import Bucket
from sift.schema.fields import Field, ListField

if TYPE_CHECKING:
    from django_sift.forms import FacetField


class ListOptions(forms.Form):
    visible = forms.IntegerField(
        label=_("Shown at first"),
        required=False,
        min_value=1,
        max_value=100,
        help_text=_(
            "How many values show before a “Show more” that opens the rest; "
            "empty shows them all. Works without JavaScript."
        ),
    )
    search = forms.ChoiceField(
        label=_("Search box"),
        required=False,
        choices=[
            ("auto", _("When the list is cut short")),
            ("always", _("Always")),
            ("never", _("Never")),
        ],
        initial="auto",
        help_text=_(
            "A box above the values to find the ones the list leaves out, e.g. "
            "a brand among hundreds. “When the list is cut short”: when the facet "
            "shows as many values as its size allows. Needs the page's "
            "JavaScript (sift.js); without it the box stays hidden."
        ),
    )

    def clean_search(self) -> str:
        return self.cleaned_data.get("search") or "auto"


class StarsOptions(forms.Form):
    out_of = forms.IntegerField(
        label=_("Stars"),
        required=False,
        min_value=1,
        max_value=10,
        help_text=_("How many stars a rating is out of; empty is 5."),
    )


def clean_options(
    widget: type[Any], options: Mapping[str, Any], *, strict: bool = True
) -> dict[str, Any]:
    """``options`` checked by ``widget``'s ``options_form``, without the
    empty ones. ``strict`` raises ``ValidationError`` naming what's wrong;
    otherwise wrong ones are left out (stored options a later widget
    doesn't take)."""
    form_class = getattr(widget, "options_form", None)
    if form_class is None:
        if strict and options:
            raise forms.ValidationError(
                _("%(widget)s has no options."), params={"widget": widget.name}
            )
        return {}
    unknown = set(options) - set(form_class.base_fields)
    if strict and unknown:
        raise forms.ValidationError(
            _("%(widget)s has no option %(names)s; it has %(known)s."),
            params={
                "widget": widget.name,
                "names": ", ".join(sorted(unknown)),
                "known": ", ".join(form_class.base_fields),
            },
        )
    form = form_class(data={k: v for k, v in options.items() if k not in unknown})
    if strict and not form.is_valid():
        raise forms.ValidationError(
            [f"{name}: {' '.join(messages)}" for name, messages in form.errors.items()]
        )
    form.is_valid()
    return {
        name: value
        for name, value in form.cleaned_data.items()
        if name in options and value not in (None, "")
    }


class FacetWidget(Protocol):
    """What a Django widget needs to show facets and be chosen by name, in
    code and in the admin (``register``). ``Checkboxes`` and ``Dropdown``
    are examples to start from."""

    name: ClassVar[str]
    title: ClassVar[Any]
    """Shown in the admin; may be lazily translated."""
    description: ClassVar[Any]
    field_template: ClassVar[str]
    """The whole facet's template, for ``{{ field.as_field_group }}``."""
    option_template: ClassVar[str | None]
    """One value's markup, also sent for values a search box finds; None
    when the widget can't add values (a dropdown)."""
    shows: ClassVar[tuple[str, ...]]
    """The kinds of look (``sift.display.looks``) shown beside each label."""
    options_form: ClassVar[type[forms.Form] | None]
    """The widget's options as a form (``clean_options``); None for none."""
    searchable: bool
    """Whether the facet offers a search box over its values, as shown now."""

    @classmethod
    def fits(cls, source: Field[Any], *, bucketed: bool) -> bool:
        """Whether this widget can show a facet of ``source``; ``bucketed``
        when its values are named ranges."""
        ...

    def facet_choices(
        self, field: "FacetField", buckets: tuple[Bucket, ...]
    ) -> list[Any]:
        """The ``(value, label)`` choices for the facet's buckets."""
        ...

    def chip(self, field: "FacetField", value: Any) -> str | None:
        """How a selected value reads among the active filters; ``None``
        leaves just the field's label."""
        ...

    def configure(self, options: Mapping[str, Any]) -> None:
        """Take options as ``clean_options()`` gives them."""
        ...

    @property
    def configured(self) -> dict[str, Any]:
        """The options as set, for the JSON a form describes."""
        ...


class Checkboxes(forms.CheckboxSelectMultiple):
    """Checkboxes, one per value: the default. A value with a colour, an
    image or a symbol (a flag) shows it beside its label, the checkbox staying a checkbox; the
    facet hands each option's looks over in ``looks``, by choice value."""

    name: ClassVar[str] = "checkboxes"
    title: ClassVar[Any] = _("Checkboxes")
    description: ClassVar[Any] = _(
        "A box per value; visitors tick several. Values with a colour, an "
        "image or a symbol (a flag) show it beside their label."
    )
    field_template: ClassVar[str] = "sift/widgets/checkboxes.html"
    option_template: ClassVar[str | None] = "sift/widgets/option.html"
    """One value's markup, also sent for values a search box finds."""
    shows: ClassVar[tuple[str, ...]] = (COLOUR, IMAGE, SYMBOL)
    """The kinds of look (``sift.display.looks``) shown beside each label."""
    options_form: ClassVar[type[forms.Form] | None] = ListOptions
    visible: int | None = None
    search: str = "auto"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.looks: dict[str, dict[str, Any]] = {}
        self.searchable = False
        """Whether this facet offers a search box over its values, as shown now."""
        self.more_open = False
        """Whether a value past ``visible`` is ticked, so “Show more” starts open."""

    def configure(self, options: Mapping[str, Any]) -> None:
        """Take options as ``clean_options()`` gives them."""
        for name, value in options.items():
            setattr(self, name, value)

    @property
    def configured(self) -> dict[str, Any]:
        """The options as set, for the JSON a form describes. (Not
        ``options``: Django's choice widgets use that name.)"""
        form_class = self.options_form
        if form_class is None:
            return {}
        return {name: getattr(self, name, None) for name in form_class.base_fields}

    @classmethod
    def fits(cls, source: Field[Any], *, bucketed: bool) -> bool:
        """Whether this widget can show a facet of ``source``; ``bucketed``
        when its values are named ranges."""
        return True

    def facet_choices(
        self, field: "FacetField", buckets: tuple[Bucket, ...]
    ) -> list[Any]:
        """The ``(value, label)`` choices for the facet's buckets."""
        size = getattr(field.param, "size", None)
        self.searchable = not field.bucketed and (
            self.search == "always"
            or (self.search == "auto" and size is not None and len(buckets) >= size)
        )
        self.more_open = bool(self.visible) and any(
            field.param.key(bucket.value) in field.ticked
            for bucket in buckets[self.visible :]
        )
        return [
            (field.param.key(bucket.value), field.label_for(bucket))
            for bucket in buckets
        ]

    def chip(self, field: "FacetField", value: Any) -> str | None:
        """How a selected value reads among the active filters; ``None``
        leaves just the field's label."""
        return field.param.label(value)

    def create_option(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        option = super().create_option(*args, **kwargs)
        # In templates: {{ choice.data.looks.colour }}, {{ choice.data.looks.image }}.
        option["looks"] = self.looks.get(str(option["value"]), {})
        return option


class Toggle(Checkboxes):
    """One checkbox for a yes/no field, under the field's heading: the box
    says what yes means (“In stock (241)”), not True and False."""

    name = "toggle"
    title = _("One checkbox")
    description = _(
        "For yes/no fields: one box under the field's heading, labelled with "
        "what yes means (set under how values look), ticked for yes."
    )
    field_template = "sift/widgets/toggle.html"
    options_form = None

    @classmethod
    def fits(cls, source: Field[Any], *, bucketed: bool) -> bool:
        return not bucketed and _element(source).type_name == "boolean"

    def facet_choices(
        self, field: "FacetField", buckets: tuple[Bucket, ...]
    ) -> list[Any]:
        yes = next((bucket for bucket in buckets if bucket.value is True), None)
        if yes is None:
            return []
        # The yes value's own label (“In stock”, “Op voorraad”), else “Yes”.
        named = field.param.label(True)
        label = named if named not in ("True", "true") else str(_("Yes"))
        shown = f"{label} ({yes.count})" if field.show_counts else label
        return [(field.param.key(True), shown)]

    def chip(self, field: "FacetField", value: Any) -> str | None:
        """What yes means (“In stock”), else nothing: the field's own label
        says it then."""
        named = field.param.label(value)
        return named if named not in ("True", "true") else None


class Stars(Checkboxes):
    """Rating buckets as stars: “★★★★☆ & up (136)” for a band from 4. The
    stars are drawn from each band's lower bound; the band's label stays for
    screen readers."""

    name = "stars"
    title = _("Stars")
    description = _(
        "For ratings in buckets (“4 & up”): each shown as stars from its lower bound."
    )
    field_template = "sift/widgets/stars.html"
    option_template = None
    shows = ()
    options_form = StarsOptions
    out_of: int = 5

    @classmethod
    def fits(cls, source: Field[Any], *, bucketed: bool) -> bool:
        return bucketed and _element(source).type_name in (
            "integer",
            "float",
            "decimal",
        )

    def facet_choices(
        self, field: "FacetField", buckets: tuple[Bucket, ...]
    ) -> list[Any]:
        self.counts = {
            field.param.key(bucket.value): bucket.count if field.show_counts else None
            for bucket in buckets
        }
        return [
            (field.param.key(bucket.value), field.param.label(bucket.value))
            for bucket in buckets
        ]

    def create_option(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        option = super().create_option(*args, **kwargs)
        lower = str(option["value"]).partition("..")[0]
        try:
            filled = max(0, min(self.out_of, round(float(lower))))
        except ValueError:
            filled = 0
        option["stars"] = [n < filled for n in range(self.out_of)]
        option["count"] = getattr(self, "counts", {}).get(str(option["value"]))
        option["open"] = str(option["value"]).endswith("..")
        return option


class Dropdown(forms.Select):
    """One value at a time, from a list: for long lists of exclusive values."""

    name: ClassVar[str] = "dropdown"
    title: ClassVar[Any] = _("Dropdown")
    description: ClassVar[Any] = _("Pick one value from a list.")
    field_template: ClassVar[str] = "sift/widgets/dropdown.html"
    option_template: ClassVar[str | None] = None
    shows: ClassVar[tuple[str, ...]] = ()
    options_form: ClassVar[type[forms.Form] | None] = None
    searchable: bool = False

    @classmethod
    def fits(cls, source: Field[Any], *, bucketed: bool) -> bool:
        return True

    def configure(self, options: Mapping[str, Any]) -> None:
        pass

    @property
    def configured(self) -> dict[str, Any]:
        return {}

    def facet_choices(
        self, field: "FacetField", buckets: tuple[Bucket, ...]
    ) -> list[Any]:
        # An option is text only: a symbol (a flag) goes in front of it.
        return [
            ("", _("Any")),
            *(
                (
                    field.param.key(bucket.value),
                    " ".join(
                        filter(
                            None,
                            (
                                field.param.look(SYMBOL, bucket.value),
                                str(field.label_for(bucket)),
                            ),
                        )
                    ),
                )
                for bucket in buckets
            ),
        ]

    def chip(self, field: "FacetField", value: Any) -> str:
        return field.param.label(value)

    def value_from_datadict(self, data: Any, files: Any, name: str) -> Any:
        # The facet takes a list, like checkboxes give.
        value = data.get(name)
        return [value] if value else []

    def format_value(self, value: Any) -> list[str]:
        return [str(v) for v in value or []][:1]


WIDGETS: dict[str, type[FacetWidget]] = {}


def register[W: type[FacetWidget]](widget: W) -> W:
    """Make a widget (a Django widget implementing ``FacetWidget``)
    choosable by name, in code and in the admin."""
    WIDGETS[widget.name] = widget
    return widget


for builtin in (Checkboxes, Toggle, Stars, Dropdown):
    register(builtin)


def default_for(source: Field[Any], *, bucketed: bool) -> str:
    """The widget a facet gets when nobody chose one: one box for yes/no,
    checkboxes otherwise."""
    return Toggle.name if Toggle.fits(source, bucketed=bucketed) else Checkboxes.name


def choices_for(source: Field[Any], *, bucketed: bool) -> list[type[FacetWidget]]:
    """The widgets that can show a facet of ``source``."""
    return [w for w in WIDGETS.values() if w.fits(source, bucketed=bucketed)]


def _element(source: Field[Any]) -> Field[Any]:
    return source.inner if isinstance(source, ListField) else source
