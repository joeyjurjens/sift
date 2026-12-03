"""Shared helpers for the tests."""

from typing import Any

from django_sift.models import FieldConfig


def added_field(**values: Any) -> FieldConfig:
    """A field added from an attribute source, as the console adds one:
    filterable and a facet, keyword values, unless ``values`` say otherwise."""
    return FieldConfig.objects.create(
        **{
            "origin": FieldConfig.Origin.ATTRIBUTE,
            "type": FieldConfig.Type.KEYWORD,
            "searchable": False,
            "filterable": True,
            "facetable": True,
            "sortable": False,
            "boost": 1.0,
            **values,
        }
    )
