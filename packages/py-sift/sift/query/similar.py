"""More like this: documents similar to given ones, by their text.

Elasticsearch and OpenSearch run their native ``more_like_this`` query. On
every other backend sift emulates it: it reads the documents, takes their
``terms`` most frequent words (three letters or more, stopwords left out),
and searches those words, leaving out the documents themselves.
"""

import re
from collections import Counter
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from sift.query import stopwords
from sift.query.nodes import DocumentIds, Match, Not, SimilarTo

if TYPE_CHECKING:
    from sift.backends.base.base import BaseBackend
    from sift.query.search import SearchSpec
    from sift.schema.index import Index

_WORD = re.compile(r"\w{3,}")
# A small, language-neutral-ish default; admin or code stopwords add to it.
COMMON = frozenset(
    "the and for with that this from are was were has have had not but you your "
    "our their they them his her its will can all any into about over more than "
    "een het van voor met dat die zijn niet aan ook als bij der und die das mit".split()
)


def find(spec: "SearchSpec") -> SimilarTo | None:
    return spec.query if isinstance(spec.query, SimilarTo) else None


def emulate(
    backend: "BaseBackend", index: type["Index"], spec: "SearchSpec"
) -> "SearchSpec":
    """``spec`` with its ``SimilarTo`` replaced by a word search."""
    node = find(spec)
    assert node is not None
    fields = [boost.field for boost in node.fields] or [
        boost.field for boost in index.searchable_fields()
    ]
    from sift.query.search import SearchSpec

    lookup = SearchSpec(filters=(DocumentIds(node.ids),), page_size=len(node.ids))
    found = backend.execute(index, lookup)
    common = COMMON | stopwords.rules.for_index(index)
    counts: Counter[str] = Counter()
    for hit in found.hits:
        for name in fields:
            value: Any = hit.doc._data.get(name)
            values = value if isinstance(value, list | tuple) else [value]
            for item in values:
                if item is None:
                    continue
                counts.update(
                    word
                    for word in (w.lower() for w in _WORD.findall(str(item)))
                    if word not in common and not word.isdigit()
                )
    words = [word for word, _ in counts.most_common(node.terms)]
    excluded = Not(DocumentIds(node.ids))
    if not words:
        return replace(spec, query=None, filters=(*spec.filters, DocumentIds(())))
    query = Match(" ".join(words), fields=node.fields)
    return replace(spec, query=query, filters=(*spec.filters, excluded))
