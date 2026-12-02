"""The Fields tab's value-group editor: every raw value with its count and
the group it lands in, a preview of the facet visitors will see, and
suggestions to start from.

The server does the matching (``sift.grouping``, as indexing does), so
what the editor shows is what the index will hold.
"""

import re
from collections import Counter
from typing import Any

from django_sift import configuration
from sift.grouping import Grouping, normalized
from sift.index import Index
from sift.query.facets import TermsFacet

MAX_VALUES = 1000
MAX_DOCUMENTS = 2000

# Colour families with a colour and the words that mean them, for
# suggestions; the colours go to value display when the groups are saved. Only words a field's values actually use end up in a group.
COLOURS: dict[str, tuple[str, tuple[str, ...]]] = {
    "Red": (
        "#dc2626",
        (
            "red",
            "burgundy",
            "maroon",
            "crimson",
            "ruby",
            "scarlet",
            "cherry",
            "wine",
            "bordeaux",
        ),
    ),
    "Orange": (
        "#ea580c",
        ("orange", "coral", "apricot", "rust", "terracotta", "peach"),
    ),
    "Yellow": ("#eab308", ("yellow", "mustard", "lemon", "ochre")),
    "Green": (
        "#16a34a",
        ("green", "olive", "mint", "sage", "emerald", "lime", "forest"),
    ),
    "Blue": (
        "#2563eb",
        (
            "blue",
            "navy",
            "marine",
            "azure",
            "cobalt",
            "denim",
            "indigo",
            "sky",
            "teal",
            "turquoise",
            "aqua",
            "petrol",
        ),
    ),
    "Purple": (
        "#7c3aed",
        ("purple", "violet", "lilac", "lavender", "plum", "mauve", "aubergine"),
    ),
    "Pink": ("#ec4899", ("pink", "rose", "fuchsia", "magenta", "blush", "salmon")),
    "Brown": (
        "#92400e",
        (
            "brown",
            "chocolate",
            "coffee",
            "cognac",
            "tan",
            "camel",
            "caramel",
            "walnut",
            "mocha",
        ),
    ),
    "Beige": (
        "#d6c7a1",
        ("beige", "cream", "sand", "khaki", "taupe", "ecru", "natural", "nude"),
    ),
    "White": ("#ffffff", ("white", "ivory", "snow")),
    "Grey": (
        "#6b7280",
        ("grey", "gray", "charcoal", "anthracite", "slate", "graphite"),
    ),
    "Black": ("#111827", ("black", "jet", "ebony", "onyx")),
    "Gold": ("#d4a017", ("gold", "golden", "brass")),
    "Silver": ("#c0c0c0", ("silver", "chrome")),
}


def raw_values(
    index: type[Index], name: str, backend: str
) -> tuple[list[tuple[str, int]], str]:
    """The field's values with their document counts, most common first:
    from the engine when the field is a facet, else from the documents."""
    declared = index.get_fields()[name]
    if declared.facetable:
        results = (
            index.search()
            .using(backend)
            .cache(False)
            .page(1, size=1)
            .facet(TermsFacet(name, size=MAX_VALUES))
            .execute()
        )
        return [(str(b.value), b.count) for b in results.facets[name].buckets], "index"
    counts: Counter[str] = Counter()
    for position, obj in enumerate(index.get_documents()):
        if position >= MAX_DOCUMENTS:
            break
        value = index.prepare_many([obj], embed=False)[0].data.get(name)
        values = value if isinstance(value, list) else [value]
        counts.update({str(v) for v in values if v not in (None, "")})
    return counts.most_common(MAX_VALUES), "documents"


def preview(
    index: type[Index], name: str, raw: list[dict[str, Any]], backend: str
) -> dict[str, Any]:
    """Each raw value with its group, and the facet the groups make, with
    the colours set under how values look."""
    grouping = Grouping.from_json(raw)
    values, source = raw_values(index, name, backend)
    rows: list[dict[str, Any]] = [
        {"value": value, "count": count, "group": grouping.group_of(value)}
        for value, count in values
    ]
    facet: dict[str, dict[str, Any]] = {}
    swatches = {
        value: swatch
        for value, (_, swatch) in configuration.value_display(
            index._meta.name, name
        ).items()
        if swatch
    }
    for row in rows:
        label = str(row["group"] or row["value"])
        entry = facet.setdefault(
            label,
            {"label": label, "count": 0, "values": 0, "group": bool(row["group"])},
        )
        entry["count"] += row["count"]
        entry["values"] += 1
        if label in swatches:
            entry["swatch"] = swatches[label]
    many = getattr(index.get_fields()[name], "inner", None) is not None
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


def suggest(index: type[Index], name: str, backend: str) -> list[dict[str, Any]]:
    """Colour families when the values look like colours, and spelling
    variants ("XL", "xl", "X-L") of the same value."""
    values, _ = raw_values(index, name, backend)
    groups: list[dict[str, Any]] = []
    covered: set[str] = set()
    for label, (swatch, words) in COLOURS.items():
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
                {"label": label, "values": [], "contains": used, "swatch": swatch}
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
