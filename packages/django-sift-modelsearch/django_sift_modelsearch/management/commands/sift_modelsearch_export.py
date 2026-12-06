"""Print the sift index made from a model's ``search_fields`` as code, to
own it: put it in a ``sift.py`` module, register it, and change it as sift
allows (variants, profiles, value groups...)."""

from typing import Any

from django.apps import apps
from django.core.management.base import BaseCommand, CommandError

from django_sift_modelsearch import indexes


class Command(BaseCommand):
    help = "Print the sift index made from a model's search_fields, as code."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument(
            "model", help="The model, e.g. shop.Product (or wagtailcore.Page)."
        )

    def handle(self, *args: Any, model: str, **options: Any) -> None:
        try:
            found = apps.get_model(model)
        except (LookupError, ValueError) as exc:
            raise CommandError(str(exc)) from exc
        if not indexes.is_indexed(found):
            raise CommandError(f"{model} has no search_fields to start from.")
        root = indexes.root_of(found)
        spec = indexes.spec_for(root)
        self.stdout.write(render(root, spec))


def render(root: Any, spec: indexes.Spec) -> str:
    lines = [
        "import django_sift as sift",
        "from django_sift_modelsearch.indexes import (",
        "    ModelSearchIndex,",
        "    read_search_field,",
        "    types_of,",
        ")",
        f"from {root.__module__} import {root.__name__}",
        "",
        "",
        "@sift.register",
        f"class {root.__name__}Index(ModelSearchIndex):",
        f'    """Made from {root._meta.label}\'s search_fields."""',
        "",
    ]
    for name, code in spec.declared.items():
        lines.append(f"    {name} = {code}")
    lines += ["", "    class Meta:", f"        model = {root.__name__}", ""]
    lines += [
        "    # Values read as modelsearch reads them (searchable content, tags,",
        "    # the most specific instance); drop a method where the attribute will do.",
    ]
    for name in spec.declared:
        if name == indexes.TYPES:
            lines += [
                "",
                f"    def prepare_{name}(self, obj):",
                f"        return types_of(obj, {root.__name__})",
            ]
            continue
        lines += [
            "",
            f"    def prepare_{name}(self, obj):",
            f'        return read_search_field({root.__name__}, "{name}", obj)',
        ]
    return "\n".join(lines) + "\n"
