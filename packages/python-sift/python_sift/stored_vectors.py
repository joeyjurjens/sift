"""Indexing documents again without paying for their vectors again.

A document written for another reason than its text, such as its popularity,
needs the vector it already has. ``StoredVectors`` takes that from the index,
where the vector still belongs to the text: the fields a vector is made from
(``embed_from``) are stored next to it, and say the same as they do now.

Any other text is embedded, as always:

- text a ``prepare_<name>()`` hook gives. Nothing stored tells which text its
  vector was made from;
- every text while the index is being rebuilt, which may be to embed it with
  another model;
- that of documents that come back without a vector: new ones, and those of
  engines that keep it to themselves.

Fields the engine embeds aren't sift's to reuse.
"""

from collections.abc import Collection, Iterable, Mapping, Sequence
from itertools import batched
from typing import TYPE_CHECKING, Any

from python_sift.backends.base.steps import Call, Offload, Steps
from python_sift.backends.base.writes import WriteResult
from python_sift.exceptions import DocumentError
from python_sift.query.nodes import DocumentIds
from python_sift.query.search import SearchSpec, stored_names
from python_sift.schema.embedders import embed_documents
from python_sift.schema.fields import Field, VectorField
from python_sift.schema.index import Document

if TYPE_CHECKING:
    from python_sift.backends.base.base import BaseBackend
    from python_sift.schema.index import Index


type _Vectors = dict[tuple[str, str], tuple[str, Any]]
"""Per field and document: a text, and its vector."""


class StoredVectors:
    """The vectors of some documents of ``index``, kept while they're
    written to one backend after another."""

    def __init__(self, index: type["Index"]) -> None:
        self.index = index
        self._embedded: _Vectors = {}
        """Those made here, which any backend can have."""
        self._read: dict[str, _Vectors] = {}
        """Those each backend held, only for itself: another may have been
        rebuilt with another model since."""
        self._rebuilt: set[str] = set()
        """The backends being rebuilt, whose vectors aren't read."""

    def write(
        self, backend: "BaseBackend", docs: Sequence[Document]
    ) -> Steps[list[WriteResult]]:
        """Upsert ``docs``, with vectors for the texts ``backend`` can't
        embed itself."""
        results: list[WriteResult] = []
        while True:
            if (yield from backend._rebuilding(self.index)) is not None:
                self._rebuilt.add(backend.alias)
                self._read.pop(backend.alias, None)
            filled = yield from self._filled(backend, docs)
            results.append(
                (
                    yield Call(
                        lambda: backend.upsert(self.index, filled),
                        lambda: backend.aupsert(self.index, filled),
                    )
                )
            )
            # A rebuild that began meanwhile got these documents too.
            if (
                not self._read.get(backend.alias)
                or (yield from backend._rebuilding(self.index)) is None
            ):
                return results

    def _filled(
        self, backend: "BaseBackend", docs: Sequence[Document]
    ) -> Steps[list[Document]]:
        skip = backend.engine_embedded(self.index)
        names = [
            name
            for name, declared in self.index.get_fields().items()
            if isinstance(declared, VectorField) and name not in skip
        ]
        sources = {
            name: found
            for name in names
            if (found := _sources(self.index, name)) is not None
        }
        own = self._read.setdefault(backend.alias, {})
        unread = {
            doc.id: doc
            for doc in docs
            if any(
                isinstance(doc.data.get(name), str)
                and (name, doc.id) not in own
                and (name, doc.id) not in self._embedded
                for name in sources
            )
        }
        if unread and backend.alias not in self._rebuilt:
            stored = yield from _stored(self.index, backend, unread, sources)
            for doc_id, data in stored.items():
                self._learn(own, sources, unread[doc_id], data)
        filled = [self._with_known(own, names, doc) for doc in docs]
        done = yield Offload(lambda: embed_documents(self.index, filled, skip=skip))
        for doc, given in zip(done, filled, strict=True):
            for name in names:
                if isinstance(text := given.data.get(name), str):
                    self._embedded[name, doc.id] = (text, doc.data[name])
        return done

    def _learn(
        self,
        own: _Vectors,
        sources: Mapping[str, Collection[str]],
        doc: Document,
        stored: Mapping[str, Any],
    ) -> None:
        fields = self.index.get_fields()
        for name, made_from in sources.items():
            text, vector = doc.data.get(name), stored.get(name)
            if (
                not isinstance(text, str)
                or not vector
                or (name, doc.id) in own
                or any(
                    _plain(fields[source], doc.data.get(source))
                    != _plain(fields[source], stored.get(source))
                    for source in made_from
                )
            ):
                continue
            try:
                vector = fields[name].normalize(vector)
            except DocumentError:
                continue  # another model's, from before a rebuild
            own[name, doc.id] = (text, vector)

    def _with_known(
        self, own: _Vectors, names: Iterable[str], doc: Document
    ) -> Document:
        data = dict(doc.data)
        for name in names:
            for known in (own, self._embedded):
                text, vector = known.get((name, doc.id), (None, None))
                if text is not None and data.get(name) == text:
                    data[name] = vector
        return Document(doc.id, data)


def _sources(index: type["Index"], name: str) -> tuple[str, ...] | None:
    """The fields ``name``'s text is made from; None when only code knows."""
    fields = index.get_fields()
    declared = fields[name]
    if (
        not isinstance(declared, VectorField)
        or not declared.embed_from
        or declared.variant_of
        or hasattr(index, f"prepare_{name}")
    ):
        return None
    return tuple(source for source in declared.embed_from if source in fields)


def _plain(declared: Field[Any], value: Any) -> Any:
    """A value as documents store it. Engines give nothing back for an empty
    one, whichever it was."""
    return None if value in (None, "", [], ()) else declared.to_json(value)


def _stored(
    index: type["Index"],
    backend: "BaseBackend",
    ids: Collection[str],
    sources: Mapping[str, Collection[str]],
) -> Steps[dict[str, Mapping[str, Any]]]:
    """The vectors ``sources`` names and what they're made from, as the index
    holds them for the documents ``ids``: as many a request as the engine
    gives."""
    read = [source for made_from in sources.values() for source in made_from]
    fields = stored_names(index, [*sources, *read])
    limits = backend.features.limits
    size = limits.page_size(min(len(ids), limits.max_total_hits or len(ids)))
    found: dict[str, Mapping[str, Any]] = {}
    for chunk in batched(ids, size):
        spec = SearchSpec(
            filters=(DocumentIds(chunk),),
            fields=fields,
            page_size=len(chunk),
            cache=False,
            rewrite=False,
            ranked=False,
        )
        results = yield Call(
            lambda: backend.execute(index, spec), lambda: backend.aexecute(index, spec)
        )
        found.update((hit.id, hit.doc._data) for hit in results.hits)
    return found
