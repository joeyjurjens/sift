"""Query rewriting: transforms applied to every search before it runs.

Rewriters receive the index and the ``SearchSpec`` and return a (possibly)
new spec; synonyms and curations are built on this. Because rewriting
happens before the backend sees the search, it works the same on every
backend, and the result cache keys on the rewritten search, so changing a
rule changes which entries are used.
"""

from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from django_sift.core.index import Index
    from django_sift.core.query.search import SearchSpec

type Rewriter = Callable[[type["Index"], "SearchSpec"], "SearchSpec"]

rewriters: list[Rewriter] = []


def register_rewriter(rewriter: Rewriter) -> Rewriter:
    if rewriter not in rewriters:
        rewriters.append(rewriter)
    return rewriter


def rewrite(index: type["Index"], spec: "SearchSpec") -> "SearchSpec":
    if not spec.rewrite:
        return spec
    for rewriter in rewriters:
        spec = rewriter(index, spec)
    return spec
