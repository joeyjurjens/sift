"""Variants the engine fills itself (``Feature.NATIVE_VARIANTS``).

A variant (``Field(variant_of="title")``) stores its field's value another
way. sift fills it when indexing, so a document carries the value twice;
engines that can derive one field from another (Elasticsearch and
OpenSearch: a multi-field of the source, Solr: a ``copyField``) store it
once and fill the variant themselves.

Only where the results are the same either way: **text** variants, of a
text or keyword field holding as many values (one, or a list), outside
nested fields, and not grouped. The rest stay filled by sift:

- keyword variants: the engine copies an empty value as ``""`` where sift
  stores none, so ``""`` would become a facet value, sort first and count
  as present;
- normalized keyword variants, whose engine-side folding differs from
  Python's (``ß``, ``ø``), so stored and searched values could disagree;
- grouped fields (value groups), which are computed;
- variants inside nested fields.

Hits still show natively filled variants: the backend fills them from the
source's value when reading them back (``filled``), as indexing would.
"""

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from sift.schema.fields import Field, ListField, VectorField
from sift.schema.objects import ElementsField, nested_parent

if TYPE_CHECKING:
    from sift.schema.index import Index


def _element(field: Field[Any]) -> Field[Any]:
    return field.inner if isinstance(field, ListField) else field


def native_variants(index: type["Index"]) -> dict[str, str]:
    """The variants an engine can fill itself: variant name → its field's."""
    fields = index.get_fields()
    found = {}
    for name, field in fields.items():
        source = fields.get(field.variant_of) if field.variant_of else None
        if (
            source is None
            or field.grouping is not None
            or isinstance(field, ElementsField | VectorField)
            or isinstance(source, ElementsField | VectorField)
            or nested_parent(field) is not None
            or nested_parent(source) is not None
            or isinstance(field, ListField) != isinstance(source, ListField)
            or _element(field).type_name != "text"
            or _element(source).type_name not in ("text", "keyword")
        ):
            continue
        found[name] = source.name
    return found


def without(data: Mapping[str, Any], natives: Mapping[str, str]) -> dict[str, Any]:
    """Document data as the engine gets it: natively filled variants left out."""
    return {name: value for name, value in data.items() if name not in natives}


def filled(
    index: type["Index"], decoded: dict[str, Any], natives: Mapping[str, str]
) -> dict[str, Any]:
    """Decoded document data with natively filled variants put back, from
    their field's value, as indexing fills them."""
    for name in natives:
        decoded[name] = index.variant_value(name, decoded)
    return decoded
