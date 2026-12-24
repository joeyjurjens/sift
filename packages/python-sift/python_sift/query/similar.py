"""More like this: documents similar to given ones, by their text.

Elasticsearch and OpenSearch run their native ``more_like_this`` query. On
every other backend sift emulates it: it reads the documents, takes their
``terms`` most frequent words (three letters or more, stopwords left out),
and searches those words, leaving out the documents themselves.
"""

from collections import Counter
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from python_sift.query import stopwords
from python_sift.query.nodes import DocumentIds, Match, Not, SimilarTo
from python_sift.text.words import COMMON, words

if TYPE_CHECKING:
    from python_sift.backends.base.base import BaseBackend
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index

MIN_LENGTH = 3
"""Shorter words say too little about a text to find others like it."""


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
    from python_sift.query.search import SearchSpec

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
                    for word in words(str(item))
                    if len(word) >= MIN_LENGTH
                    and word not in common
                    and not word.isdigit()
                )
    # Meilisearch ignores the words of a query after the tenth.
    most = min(node.terms, 10) if backend.family == "meilisearch" else node.terms
    frequent = [word for word, _ in counts.most_common(most)]
    excluded = Not(DocumentIds(node.ids))
    if not frequent:
        return replace(spec, query=None, filters=(*spec.filters, DocumentIds(())))
    query = Match(" ".join(frequent), fields=node.fields)
    return replace(spec, query=query, filters=(*spec.filters, excluded))
