"""The Fields tab's value-group editor: every raw value with its count and
the group it lands in, a preview of the facet visitors will see, and
suggestions to start from.

The server does the matching (``python_sift.schema.grouping``, as indexing does), so
what the editor shows is what the index will hold.
"""

import re
from collections import Counter
from itertools import batched, islice
from typing import Any

from django.http import HttpRequest

from django_sift import configuration
from django_sift.console.base import console_search
from python_sift.display.looks import FAMILIES
from python_sift.query.facets import TermsFacet
from python_sift.schema.fields import ListField
from python_sift.schema.grouping import Grouping, normalized
from python_sift.schema.index import Index

MAX_VALUES = 1000
MAX_DOCUMENTS = 2000
BATCH_SIZE = 200
"""Documents prepared at once: a model index loads related rows per batch."""


def raw_values(
    index: type[Index], request: HttpRequest, name: str, backend: str
) -> tuple[list[tuple[str, int]], str]:
    """The field's values with their document counts, most common first:
    from the engine when the field is a facet, else from the documents."""
    declared = index.get_fields()[name]
    if declared.facetable:
        results = (
            console_search(index, request)
            .using(backend)
            .cache(False)
            .page(1, size=1)
            .facet(TermsFacet(name, size=MAX_VALUES))
            .execute()
        )
        return [(str(b.value), b.count) for b in results.facets[name].buckets], "index"
    counts: Counter[str] = Counter()
    documents = index.iterate_objects(index.get_documents(), batch_size=BATCH_SIZE)
    read = islice(documents, MAX_DOCUMENTS)
    for batch in batched(read, BATCH_SIZE):
        for document in index.prepare_many(batch, embed=False):
            value = document.data.get(name)
            values = value if isinstance(value, list) else [value]
            counts.update({str(v) for v in values if v not in (None, "")})
    return counts.most_common(MAX_VALUES), "documents"


def preview(
    index: type[Index],
    request: HttpRequest,
    name: str,
    raw: list[dict[str, Any]],
    backend: str,
) -> dict[str, Any]:
    """Each raw value with its group, and the facet the groups make, with
    the colours set under how values look."""
    grouping = Grouping.from_json(raw)
    values, source = raw_values(index, request, name, backend)
    rows: list[dict[str, Any]] = [
        {"value": value, "count": count, "group": grouping.group_of(value)}
        for value, count in values
    ]
    facet: dict[str, dict[str, Any]] = {}
    colours = configuration.value_looks(index._meta.name, name).get("colour", {})
    for row in rows:
        label = str(row["group"] or row["value"])
        entry = facet.setdefault(
            label,
            {"label": label, "count": 0, "values": 0, "group": bool(row["group"])},
        )
        entry["count"] += row["count"]
        entry["values"] += 1
        if label in colours:
            entry["colour"] = colours[label]
    many = isinstance(index.get_fields()[name], ListField)
    return {
        "values": rows,
        "facet": sorted(
            facet.values(), key=lambda item: (-item["count"], item["label"])
        ),
        "source": source,
        # Summed per value: a document with two values of one group is
        # counted twice here, once in the index.
        "exact": not many,
        "ungrouped": sum(1 for row in rows if not row["group"]),
    }


def suggest(
    index: type[Index], request: HttpRequest, name: str, backend: str
) -> list[dict[str, Any]]:
    """Colour families when the values look like colours, and spelling
    variants ("XL", "xl", "X-L") of the same value."""
    values, _ = raw_values(index, request, name, backend)
    groups: list[dict[str, Any]] = []
    covered: set[str] = set()
    for label, (swatch, words) in FAMILIES.items():
        used = []
        for word in words:
            pattern = re.compile(rf"(?<!\w){re.escape(word)}(?!\w)")
            matched = [
                v
                for v, _ in values
                if normalized(v) not in covered and pattern.search(normalized(v))
            ]
            if matched:
                used.append(word)
                covered.update(normalized(v) for v in matched)
        if used:
            groups.append(
                {"label": label, "values": [], "contains": used, "colour": swatch}
            )
    variants: dict[str, list[tuple[str, int]]] = {}
    for value, count in values:
        if normalized(value) in covered:
            continue
        key = re.sub(r"[\W_]+", "", normalized(value))
        if key:
            variants.setdefault(key, []).append((value, count))
    for spellings in variants.values():
        if len(spellings) > 1:
            label = max(spellings, key=lambda item: item[1])[
                0
            ]  # the commonest spelling
            groups.append(
                {
                    "label": label,
                    "values": [v for v, _ in spellings],
                    "contains": [],
                }
            )
    return groups
