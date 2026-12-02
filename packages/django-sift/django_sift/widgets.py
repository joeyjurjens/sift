"""How a facet shows its values: checkboxes, one toggle, colour swatches, a
dropdown. Each is a Django widget with a template for the whole facet
(``{{ field.as_field_group }}``), so pages render any facet with one line,
and a project can override a widget's templates or register its own.

A facet picks its widget in code (``FacetField(field, widget="swatches")``)
or in the admin, per search page. The JSON a form describes names the
widget, for front ends rendering in JavaScript.
"""

from typing import TYPE_CHECKING, Any, ClassVar

from django import forms
from django.utils.translation import gettext_lazy as _

from sift.fields import Field, ListField
from sift.params import label_of
from sift.query.facets import Bucket

if TYPE_CHECKING:
    from django_sift.forms import FacetField


class FacetWidget(forms.CheckboxSelectMultiple):
    """Checkboxes, one per value: the default."""

    name: ClassVar[str] = "checkboxes"
    title: ClassVar[Any] = _("Checkboxes")
    description: ClassVar[Any] = _("A box per value; visitors tick several.")
    field_template: ClassVar[str] = "sift/widgets/checkboxes.html"

    @classmethod
    def fits(cls, source: Field[Any], *, bucketed: bool) -> bool:
        """Whether this widget can show a facet of ``source``; ``bucketed``
        when its values are named ranges."""
        return True

    def facet_choices(
        self, field: "FacetField", buckets: tuple[Bucket, ...]
    ) -> list[Any]:
        """The ``(value, label)`` choices for the facet's buckets."""
        return [
            (field.param.key(bucket.value), field.label_for(bucket))
            for bucket in buckets
        ]


class Swatches(FacetWidget):
    """A checkbox per value, each carrying its colour (``data-swatch`` and
    the ``--sift-swatch`` custom property) for the page's CSS to show."""

    name = "swatches"
    title = _("Colour swatches")
    description = _(
        "A dot in each value's colour, set under how values look on the field."
    )
    field_template = "sift/widgets/swatches.html"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.swatches: dict[str, str] = {}

    @classmethod
    def fits(cls, source: Field[Any], *, bucketed: bool) -> bool:
        return not bucketed and _inner(source).type_name == "keyword"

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


class Toggle(FacetWidget):
    """One checkbox for a yes/no field: “In stock (241)”, not True and False."""

    name = "toggle"
    title = _("One checkbox")
    description = _(
        "For yes/no fields: a single box with the field's label, ticked for yes."
    )
    field_template = "sift/widgets/toggle.html"

    @classmethod
    def fits(cls, source: Field[Any], *, bucketed: bool) -> bool:
        return not bucketed and _inner(source).type_name == "boolean"

    def facet_choices(
        self, field: "FacetField", buckets: tuple[Bucket, ...]
    ) -> list[Any]:
        yes = next((bucket for bucket in buckets if bucket.value is True), None)
        if yes is None:
            return []
        label = str(field.label or field.param.help or label_of(field.param.field))
        shown = f"{label} ({yes.count})" if field.show_counts else label
        return [(field.param.key(True), shown)]


class Dropdown(forms.Select):
    """One value at a time, from a list: for long lists of exclusive values."""

    name: ClassVar[str] = "dropdown"
    title: ClassVar[Any] = _("Dropdown")
    description: ClassVar[Any] = _("Pick one value from a list.")
    field_template: ClassVar[str] = "sift/widgets/dropdown.html"

    @classmethod
    def fits(cls, source: Field[Any], *, bucketed: bool) -> bool:
        return True

    def facet_choices(
        self, field: "FacetField", buckets: tuple[Bucket, ...]
    ) -> list[Any]:
        return [
            ("", _("Any")),
            *(
                (field.param.key(bucket.value), field.label_for(bucket))
                for bucket in buckets
            ),
        ]

    def value_from_datadict(self, data: Any, files: Any, name: str) -> Any:
        # The facet takes a list, like checkboxes give.
        value = data.get(name)
        return [value] if value else []

    def format_value(self, value: Any) -> list[str]:
        return [str(v) for v in value or []][:1]


WIDGETS: dict[str, type[Any]] = {}


def register(widget: type[Any]) -> type[Any]:
    """Make a widget choosable by name, in code and in the admin. It needs
    ``name``, ``title``, ``description``, ``field_template``, ``fits()`` and
    ``facet_choices()``, like ``FacetWidget``."""
    WIDGETS[widget.name] = widget
    return widget


for builtin in (FacetWidget, Swatches, Toggle, Dropdown):
    register(builtin)


def default_for(source: Field[Any], *, bucketed: bool) -> str:
    return "toggle" if Toggle.fits(source, bucketed=bucketed) else "checkboxes"


def choices_for(source: Field[Any], *, bucketed: bool) -> list[type[Any]]:
    """The widgets that can show a facet of ``source``."""
    return [w for w in WIDGETS.values() if w.fits(source, bucketed=bucketed)]


def _inner(source: Field[Any]) -> Field[Any]:
    return source.inner if isinstance(source, ListField) else source
