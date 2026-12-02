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
from sift.looks import COLOUR, IMAGE
from sift.query.facets import Bucket

if TYPE_CHECKING:
    from django_sift.forms import FacetField


class FacetWidget(forms.CheckboxSelectMultiple):
    """Checkboxes, one per value: the default. ``draws`` names the kind of
    look (``sift.looks``) a widget shows besides the label; the facet hands
    each option's looks over in ``looks``, by choice value."""

    name: ClassVar[str] = "checkboxes"
    title: ClassVar[Any] = _("Checkboxes")
    description: ClassVar[Any] = _("A box per value; visitors tick several.")
    field_template: ClassVar[str] = "sift/widgets/checkboxes.html"
    draws: ClassVar[str | None] = None

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.looks: dict[str, Any] = {}

    def drawn(self, option: dict[str, Any]) -> Any:
        """The look this widget draws for an option, if it has one."""
        return self.looks.get(str(option["value"])) if self.draws else None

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
    draws = COLOUR

    @classmethod
    def fits(cls, source: Field[Any], *, bucketed: bool) -> bool:
        return not bucketed

    def create_option(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        option = super().create_option(*args, **kwargs)
        colour = self.drawn(option)
        if colour:
            option["attrs"] = {
                **option["attrs"],
                "data-swatch": colour,
                "style": f"--sift-swatch: {colour}",
            }
        return option


class Images(FacetWidget):
    """A checkbox per value with its image beside the label: brand logos,
    flags, icons."""

    name = "images"
    title = _("Images")
    description = _(
        "Each value's image beside its label: a logo, a flag. Set images under "
        "how values look on the field."
    )
    field_template = "sift/widgets/images.html"
    draws = IMAGE

    @classmethod
    def fits(cls, source: Field[Any], *, bucketed: bool) -> bool:
        return not bucketed

    def create_option(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        option = super().create_option(*args, **kwargs)
        option["image"] = self.drawn(option) or ""
        return option


class Toggle(FacetWidget):
    """One checkbox for a yes/no field, under the field's heading: the box
    says what yes means (“In stock (241)”), not True and False."""

    name = "toggle"
    title = _("One checkbox")
    description = _(
        "For yes/no fields: one box under the field's heading, labelled with "
        "what yes means (set under how values look), ticked for yes."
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
        # The yes value's own label (“In stock”, “Op voorraad”), else “Yes”.
        named = field.param.label(True)
        label = named if named not in ("True", "true") else str(_("Yes"))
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


for builtin in (FacetWidget, Swatches, Images, Toggle, Dropdown):
    register(builtin)


def default_for(source: Field[Any], *, bucketed: bool, kinds: set[str]) -> str:
    """The widget a facet gets when nobody chose one: one box for yes/no,
    swatches when its values have colours, images when they have images."""
    if Toggle.fits(source, bucketed=bucketed):
        return Toggle.name
    for widget in WIDGETS.values():
        drawn = getattr(widget, "draws", None)
        if drawn in kinds and widget.fits(source, bucketed=bucketed):
            return widget.name
    return FacetWidget.name


def choices_for(source: Field[Any], *, bucketed: bool) -> list[type[Any]]:
    """The widgets that can show a facet of ``source``."""
    return [w for w in WIDGETS.values() if w.fits(source, bucketed=bucketed)]


def _inner(source: Field[Any]) -> Field[Any]:
    return source.inner if isinstance(source, ListField) else source
