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
from collections.abc import Callable, Sequence
from typing import Any, Protocol, runtime_checkable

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
    """Remembers the vectors of the last ``size`` texts (per process)."""

    def __init__(self, embedder: Embedder, *, size: int = 1024) -> None:
        self.embedder = embedder
        self.size = size
        self._cache: OrderedDict[str, Vector] = OrderedDict()
        self._lock = threading.Lock()

    @property
    def dims(self) -> int:
        return self.embedder.dims

    def embed(self, texts: Sequence[str]) -> list[Vector]:
        with self._lock:
            missing = list(dict.fromkeys(t for t in texts if t not in self._cache))
        if missing:
            fresh = self.embedder.embed(missing)
            with self._lock:
                for text, vector in zip(missing, fresh, strict=True):
                    self._cache[text] = vector
                    self._cache.move_to_end(text)
                while len(self._cache) > self.size:
                    self._cache.popitem(last=False)
        with self._lock:
            vectors = [self._cache.get(text) for text in texts]
        if any(vector is None for vector in vectors):
            return self.embedder.embed(list(texts))  # evicted meanwhile
        return [vector for vector in vectors if vector is not None]
