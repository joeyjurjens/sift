"""Embedders turn text into vectors, for ``VectorField(embedder=...)``.

Any object with ``dims`` and ``embed(texts) -> vectors`` works. Ready-made:

- ``SentenceTransformerEmbedder("all-MiniLM-L6-v2")``: a local model
  (``pip install sentence-transformers``);
- ``OpenAIEmbedder("text-embedding-3-small")``: the OpenAI API
  (``pip install openai``);
- ``FunctionEmbedder(fn, dims=...)``: your own function, e.g. another API.

Wrap one in ``CachedEmbedder`` to remember recent texts, so repeated
searches don't pay for embedding the same query again.
"""

import importlib
import threading
from collections import OrderedDict
from collections.abc import Callable, Collection, Sequence
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from python_sift.exceptions import ConfigurationError

if TYPE_CHECKING:
    from python_sift.schema.index import Document, Index

type Vector = Sequence[float]


@runtime_checkable
class Embedder(Protocol):
    dims: int

    def embed(self, texts: Sequence[str]) -> list[Vector]:
        """One vector per text, in order."""
        ...


class FunctionEmbedder:
    """Any function from a list of texts to a list of vectors."""

    def __init__(
        self, function: Callable[[list[str]], Sequence[Vector]], *, dims: int
    ) -> None:
        self.function = function
        self.dims = dims

    def embed(self, texts: Sequence[str]) -> list[Vector]:
        return list(self.function(list(texts)))


class SentenceTransformerEmbedder:
    """A local sentence-transformers model, loaded on first use.

    ``normalize=True`` makes vectors unit length, which suits cosine and
    dot-product similarity.
    """

    def __init__(
        self,
        model: str = "all-MiniLM-L6-v2",
        *,
        dims: int | None = None,
        normalize: bool = True,
        batch_size: int = 32,
        **options: Any,
    ) -> None:
        self.model_name = model
        self.normalize = normalize
        self.batch_size = batch_size
        self.options = options
        self._model: Any = None
        self._lock = threading.Lock()
        self._dims = dims

    @property
    def model(self) -> Any:
        if self._model is None:
            with self._lock:
                if self._model is None:
                    # Optional, so imported by name: pip install sentence-transformers
                    module = importlib.import_module("sentence_transformers")
                    self._model = module.SentenceTransformer(
                        self.model_name, **self.options
                    )
        return self._model

    @property
    def dims(self) -> int:
        if self._dims is None:
            self._dims = int(self.model.get_sentence_embedding_dimension())
        return self._dims

    def embed(self, texts: Sequence[str]) -> list[Vector]:
        vectors = self.model.encode(
            list(texts),
            batch_size=self.batch_size,
            normalize_embeddings=self.normalize,
        )
        return [list(map(float, vector)) for vector in vectors]


class OpenAIEmbedder:
    """OpenAI's embeddings API (or a compatible one, through ``client``)."""

    def __init__(
        self,
        model: str = "text-embedding-3-small",
        *,
        dims: int = 1536,
        batch_size: int = 256,
        client: Any = None,
        **options: Any,
    ) -> None:
        self.model = model
        self.dims = dims
        self.batch_size = batch_size
        self.options = options
        self._client = client

    @property
    def client(self) -> Any:
        if self._client is None:
            # Optional, so imported by name: pip install openai
            self._client = importlib.import_module("openai").OpenAI(**self.options)
        return self._client

    def embed(self, texts: Sequence[str]) -> list[Vector]:
        vectors: list[Vector] = []
        texts = list(texts)
        for start in range(0, len(texts), self.batch_size):
            response = self.client.embeddings.create(
                model=self.model,
                input=texts[start : start + self.batch_size],
                dimensions=self.dims,
            )
            vectors.extend(item.embedding for item in response.data)
        return vectors


class CachedEmbedder:
    """Remembers the vectors of the ``size`` texts used last (per process)."""

    def __init__(self, embedder: Embedder, *, size: int = 1024) -> None:
        self.embedder = embedder
        self.size = size
        self._cache: OrderedDict[str, Vector] = OrderedDict()
        self._lock = threading.Lock()

    @property
    def dims(self) -> int:
        return self.embedder.dims

    def embed(self, texts: Sequence[str]) -> list[Vector]:
        found: dict[str, Vector] = {}
        with self._lock:
            for text in dict.fromkeys(texts):
                vector = self._cache.get(text)
                if vector is not None:
                    self._cache.move_to_end(text)
                    found[text] = vector
        missing = [text for text in dict.fromkeys(texts) if text not in found]
        if missing:
            # Answered from the fresh vectors, not the cache: a batch larger
            # than the cache would evict its own first texts.
            fresh = dict(zip(missing, self.embedder.embed(missing), strict=True))
            found.update(fresh)
            with self._lock:
                self._cache.update(fresh)
                for text in fresh:
                    self._cache.move_to_end(text)
                while len(self._cache) > self.size:
                    self._cache.popitem(last=False)
        return [found[text] for text in texts]


def embed_documents(
    index: type["Index"], docs: Sequence["Document"], *, skip: Collection[str] = ()
) -> list["Document"]:
    """``docs`` with the text of ``index``'s vector fields embedded by their
    Python embedders, one batch per field, except fields in ``skip`` (those
    the engine embeds).

    Returns new documents; ``docs`` keep their text, so one prepared batch
    can go to backends that embed differently.
    """
    from python_sift.schema.fields import VectorField
    from python_sift.schema.index import Document

    pending_fields = {
        name: field
        for name, field in index.get_fields().items()
        if isinstance(field, VectorField) and name not in skip
    }
    if not pending_fields:
        return list(docs)
    embedded = [Document(doc.id, dict(doc.data)) for doc in docs]
    for name, field in pending_fields.items():
        pending = [doc for doc in embedded if isinstance(doc.data.get(name), str)]
        if not pending:
            continue
        if field.embedder is None:
            raise ConfigurationError(
                f"{index._meta.name}.{name} has text to embed but no Python "
                "embedder, and this backend's engine doesn't embed it."
            )
        vectors = field.embedder.embed([doc.data[name] for doc in pending])
        for doc, vector in zip(pending, vectors, strict=True):
            doc.data[name] = field.normalize(vector)  # ty: ignore[invalid-assignment]
    return embedded
