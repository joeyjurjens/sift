---
title: Vectors and hybrid search
description: Find documents by meaning instead of by shared words, and mix both.
---

Text search finds documents that share words with the query. "Quiet place by the sea" doesn't find "Peaceful beach house", because no word matches. Vector search finds it, because the meaning is close.

```python
from python_sift.schema.embedders import SentenceTransformerEmbedder


class RentalIndex(sift.ModelIndex):
    title = sift.TextField()
    description = sift.TextField()
    embedding = sift.VectorField(
        embedder=SentenceTransformerEmbedder("all-MiniLM-L6-v2"),
        embed_from=["title", "description"],
    )

    class Meta:
        model = Rental


RentalIndex.search().query(
    RentalIndex.embedding.nearest_text("quiet place by the sea", k=20)
)
```

## What a vector is

An **embedding model** reads a piece of text and returns a list of numbers, a **vector**, such as 384 numbers between -1 and 1. Texts with similar meaning get vectors that are close together. "Beach house" and "cottage by the sea" end up near each other; "tax return" ends up far away.

Vector search stores a vector per document. At search time, the query text is turned into a vector with the same model, and the engine returns the `k` documents whose vectors are closest.

The model is what makes it work. sift doesn't include one. You plug one in with an **embedder**, or let the engine run one.

## When to use it

| Use | When |
|---|---|
| Text search | People search for names, codes, exact terms: product names, SKUs, people, places. Results must contain the words. |
| Vector search | People describe what they want in their own words: "something warm for winter hikes". Matching meaning matters more than matching words. |
| Hybrid search | Both. Most site search boxes do best here: exact matches still rank high, and descriptive queries find something. |

Vectors cost more: each document is embedded when indexed (a model call), each query is embedded at search time, and the engine needs memory for a vector index. Start with text search, and add vectors when you see searches that should find something but don't.

## Getting vectors into the index

There are three ways.

### 1. An embedder in Python

An embedder turns text into vectors when documents are indexed and when you search with `nearest_text()`:

```python
from python_sift.schema.embedders import CachedEmbedder, SentenceTransformerEmbedder

embedder = CachedEmbedder(SentenceTransformerEmbedder("all-MiniLM-L6-v2"))


class ArticleIndex(sift.ModelIndex):
    title = sift.TextField()
    body = sift.TextField()
    embedding = sift.VectorField(embedder=embedder, embed_from=["title", "body"])

    class Meta:
        model = Article
```

| Embedder | Install | Notes |
|---|---|---|
| `SentenceTransformerEmbedder(model, normalize=True)` | `python-sift[sentence-transformers]` | A local model, loaded on first use. `dims` comes from the model. |
| `OpenAIEmbedder(model="text-embedding-3-small", dims=1536)` | `python-sift[openai]` | OpenAI's API, or a compatible one through `client=`. Extra keyword arguments go to `openai.OpenAI`, such as `api_key=` and `base_url=`. |
| `FunctionEmbedder(fn, dims=)` | | Any function from a list of texts to a list of vectors |
| `CachedEmbedder(embedder)` | | Wraps another embedder and remembers recent texts, so a popular query isn't embedded on every search |

- `embed_from` names the fields whose text is embedded, joined by new lines. A `prepare_<field>()` method may return text instead, which is then embedded.
- Documents are embedded one batch at a time, never one call per document.
- An embedder is any object with a `dims` attribute and an `embed(texts)` method that returns a list of vectors.

### 2. The engine embeds

Meilisearch, Typesense and OpenSearch can run a model themselves. Turn it on per engine in the field's `options`. sift then sends text instead of vectors, for documents and for `nearest_text()` queries:

```python
embedding = sift.VectorField(
    embed_from=["title", "body"],
    options={
        "meilisearch": {"embedder": True},
        "typesense": {"embed": True},
        "opensearch": {"model": True},
    },
    embedder=SentenceTransformerEmbedder(),  # optional: for the other backends
)
```

| Engine | Option | `True` means | Other values |
|---|---|---|---|
| Meilisearch | `{"embedder": ...}` | Hugging Face `BAAI/bge-small-en-v1.5`, run by Meilisearch | Meilisearch's embedder settings, such as `{"source": "openAi", "model": "text-embedding-3-small", "apiKey": "..."}` |
| Typesense | `{"embed": ...}` | The built-in `ts/all-MiniLM-L12-v2` | A `model_config`, such as `{"model_name": "openai/text-embedding-3-small", "api_key": "..."}` |
| OpenSearch | `{"model": ...}` | `huggingface/sentence-transformers/all-MiniLM-L6-v2` (384 dims), registered and deployed by sift on first use | A deployed model's id (with `dims=` on the field), or `{"name", "version", "model_format", "dims"}` |

- The defaults need no API key. The models are small and downloaded the first time.
- With engine options and a Python `embedder`, each backend uses its engine where it can and the embedder elsewhere. Without an embedder, a backend that can't embed raises `ConfigurationError`.
- Elasticsearch's inference API needs a paid licence, so on Elasticsearch use a Python embedder.
- Creating the index downloads the model, which can be slow. The `model_timeout` option on Typesense and OpenSearch (600 seconds) bounds the wait.
- OpenSearch runs models on ML nodes. On a cluster without them, set `plugins.ml_commons.only_run_on_ml_node: false`.
- Meilisearch embeds at most `documentTemplateMaxBytes` (400) of each text. Raise it in the embedder settings for long texts.

### 3. Vectors you compute

Return the vector from `prepare_<field>()` and search with `nearest()`:

```python
class ImageIndex(sift.Index):
    caption = sift.TextField()
    embedding = sift.VectorField(dims=512)

    class Meta:
        name = "images"

    def prepare_embedding(self, image):
        return clip_model.encode(image["pixels"])


ImageIndex.search().query(ImageIndex.embedding.nearest(query_vector, k=20))
```

## Searching

```python
RentalIndex.search().query(
    RentalIndex.embedding.nearest_text("quiet place by the sea", k=20)
).filter(RentalIndex.city == "Zandvoort")
```

- **Filters apply first**, so a filtered search still finds up to `k` hits.
- **Results:** at most `k` hits, closest first. `total` is at most `k`, and pages go through those hits.
- **Scores:** higher is closer, on the same scale everywhere: cosine `(1 + cos) / 2`, dot product `(1 + dot) / 2`, L2 `1 / (1 + distance²)`.
- **Similarity** is part of the field: `VectorField(similarity=sift.Similarity.DOT_PRODUCT)`. The default is cosine. Changing it, or the model, needs a rebuild.

## Hybrid search

Hybrid search ranks by text relevance and vector closeness together:

```python
RentalIndex.search().hybrid(
    "beach house",
    RentalIndex.embedding.nearest_text("beach house", k=50),
    semantic_ratio=0.5,  # 0 is text only, 1 is vectors only
)
```

| Backend | How |
|---|---|
| Meilisearch | Native: `q` with `hybrid.semanticRatio` |
| Typesense | Native for engine-embedded fields with `nearest_text()`. Otherwise sift fuses. |
| OpenSearch | Native `hybrid` query, scores normalised and weighted by the ratio. sift fuses for ratios of exactly 0 or 1, and with sorting, cursors, collapsing or boosts. |
| Others | sift runs the text search and the vector search with the same filters, then merges the two rankings with reciprocal rank fusion |

When sift fuses:

- It's two searches instead of one.
- Facets and highlights come from the text side.
- `total` counts the text matches plus the vector hits the text didn't find.

Scores and the exact order differ per engine. The ratio means the same everywhere. Hybrid searches always rank by relevance, so `order_by()` and cursors raise `InvalidSearch`. Synonyms expand the text side, and curations can pin results on top.

## Backends

| Backend | Vector search |
|---|---|
| Memory, SQLite | Exact: every candidate is scored. Fine for small indexes. |
| PostgreSQL | `pgvector` with an HNSW index. Set the `vectors` option. With pgvector 0.8+, filtered searches use iterative scans and still find `k` hits. |
| Elasticsearch | `dense_vector` and the `knn` query |
| OpenSearch | `knn_vector` (Lucene HNSW) and the `knn` query |
| Meilisearch | A `userProvided` embedder per field. Cosine only. |
| Typesense | A `float[]` field. Cosine or inner product. |
| Solr | `DenseVectorField` and the `knn` query parser |

## Next

- [Searching](searching.md)
- [Relevance](relevance.md)
- [Features per backend](../reference/backends/index.md)
