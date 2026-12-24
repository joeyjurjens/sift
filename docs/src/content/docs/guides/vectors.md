---
title: Vectors and hybrid search
description: Find documents by meaning instead of by shared words, and combine both in hybrid search.
---

Text search finds documents that share words with the query. A search for "quiet place by the sea" doesn't find "Peaceful beach house", because none of the words match. Vector search finds it, because the meanings are close.

This page explains how vector search works in sift, how to get vectors into an index, and how to combine vector and text search.

```python
import python_sift as sift
from python_sift.schema.embedders import SentenceTransformerEmbedder


class RentalIndex(sift.Index):
    title = sift.TextField()
    description = sift.TextField()
    city = sift.KeywordField(filterable=True)
    embedding = sift.VectorField(
        embedder=SentenceTransformerEmbedder("all-MiniLM-L6-v2"),
        embed_from=["title", "description"],
    )

    class Meta:
        name = "rentals"


RentalIndex.search().query(
    RentalIndex.embedding.nearest_text("quiet place by the sea", k=20)
)
```

## How vector search works

An embedding model reads a piece of text and returns a list of numbers, called a vector. A typical model returns 384 numbers between -1 and 1. Texts with a similar meaning get vectors that are close together. "Beach house" and "cottage by the sea" end up near each other, while "tax return" ends up far away.

Vector search stores a vector for each document. At search time, the query text is turned into a vector with the same model. The engine then returns the `k` documents whose vectors are closest to it. `k` and the dimension count must be positive integers. Vectors must contain only finite numbers, including those returned by a Python embedder.

sift doesn't include a model. You plug one in with an embedder, or let the search engine run one.

## When to use vector search

| Use | When |
|---|---|
| Text search | People search for names, codes and exact terms, such as product names, SKUs, people and places. Results must contain the words. |
| Vector search | People describe what they want in their own words, such as "something warm for winter hikes". Matching the meaning matters more than matching the words. |
| Hybrid search | Both of the above. Most site search boxes do best with hybrid search. Exact matches still rank high, and descriptive queries still find something. |

Vectors cost more than text search. Each document is embedded when it's indexed, which is a call to the model. Each query is embedded at search time. The engine also needs memory for its vector index.

A good approach is to start with text search. Add vectors when you see searches that should find something but don't.

## Getting vectors into the index

There are three ways to get vectors into an index. sift can call an embedder in Python, the engine can run a model, or you can compute the vectors yourself.

### 1. An embedder in Python

An embedder turns text into vectors. sift calls it when documents are indexed, and when you search with `nearest_text()`.

```python
import python_sift as sift
from python_sift.schema.embedders import CachedEmbedder, SentenceTransformerEmbedder

embedder = CachedEmbedder(SentenceTransformerEmbedder("all-MiniLM-L6-v2"))


class ArticleIndex(sift.Index):
    title = sift.TextField()
    body = sift.TextField()
    embedding = sift.VectorField(embedder=embedder, embed_from=["title", "body"])

    class Meta:
        name = "articles"
```

`embed_from` names the fields whose text is embedded. Their values are joined with new lines. Instead, a `prepare_<field>()` method may return the text to embed.

Documents are embedded in batches, not with one call per document.

sift includes these embedders:

| Embedder | Install | Notes |
|---|---|---|
| `SentenceTransformerEmbedder(model="all-MiniLM-L6-v2", normalize=True)` | `python-sift[sentence-transformers]` | Runs a local model, loaded on first use. `dims` comes from the model. `normalize=True` makes vectors unit length, which suits cosine and dot product similarity. |
| `OpenAIEmbedder(model="text-embedding-3-small", dims=1536)` | `python-sift[openai]` | Calls OpenAI's API, or a compatible API through `client=`. Extra keyword arguments such as `api_key=` and `base_url=` are passed to `openai.OpenAI`. |
| `FunctionEmbedder(fn, dims=)` | | Calls any function that takes a list of texts and returns a list of vectors |
| `CachedEmbedder(embedder, size=1024)` | | Wraps another embedder and remembers the vectors of the last `size` texts, so a popular query isn't embedded again on every search |

You can also write your own. An embedder is any object with a `dims` attribute and an `embed(texts)` method that returns a list of vectors.

### 2. The engine embeds

Meilisearch, Typesense and OpenSearch can run a model themselves. You turn this on per engine in the field's `options`. sift then sends text instead of vectors, both for documents and for `nearest_text()` queries.

```python
import python_sift as sift

embedding = sift.VectorField(
    embed_from=["title", "body"],
    options={
        "meilisearch": {"embedder": True},
        "typesense": {"embed": True},
        "opensearch": {"model": True},
    },
    embedder=SentenceTransformerEmbedder(),  # optional, for the other backends
)
```

| Engine | Option | With `True` | Other values |
|---|---|---|---|
| Meilisearch | `{"embedder": ...}` | The Hugging Face model `BAAI/bge-small-en-v1.5`, run by Meilisearch | Meilisearch's embedder settings, such as `{"source": "openAi", "model": "text-embedding-3-small", "apiKey": "..."}` |
| Typesense | `{"embed": ...}` | The built-in model `ts/all-MiniLM-L12-v2` | A `model_config`, such as `{"model_name": "openai/text-embedding-3-small", "api_key": "..."}` |
| OpenSearch | `{"model": ...}` | `huggingface/sentence-transformers/all-MiniLM-L6-v2` (384 dimensions), registered and deployed by sift on first use | The id of a deployed model, with `dims=` on the field, or a dict with `name`, `version`, `model_format` and `dims` |

The default models need no API key. They are small, and the engine downloads them the first time.

A field can have engine options and a Python `embedder` at the same time. Each backend then uses its engine where it can, and the embedder elsewhere. Without an embedder, a backend that can't embed raises `ConfigurationError`.

Elasticsearch's inference API needs a paid licence, so use a Python embedder with Elasticsearch.

Creating the index downloads the model, which can take a while. On Typesense and OpenSearch, the `model_timeout` option limits the wait. It defaults to 600 seconds.

OpenSearch runs models on ML nodes. On a cluster without ML nodes, set `plugins.ml_commons.only_run_on_ml_node: false`.

Meilisearch embeds at most `documentTemplateMaxBytes` of each text, which defaults to 400 bytes. For long texts, raise it in the embedder settings.

### 3. Vectors you compute

If you compute vectors yourself, for example for images, declare the field with `dims`. Return the vector from `prepare_<field>()`, and search with `nearest()`:

```python
import python_sift as sift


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

`nearest_text()` embeds the text and finds the closest documents. `nearest()` does the same for a vector you already have. With `VectorField(null=True)`, documents without a vector don't take up any of the `k` places. On Meilisearch, rebuild existing indexes with nullable vectors to populate the per-field presence flag.

Both combine with filters:

```python
RentalIndex.search().query(
    RentalIndex.embedding.nearest_text("quiet place by the sea", k=20)
).filter(RentalIndex.city == "Zandvoort")
```

Filters are applied first, so a filtered search still finds up to `k` hits. The same goes for values and ranges selected on a facet: with "Zandvoort" selected, the search returns the `k` closest documents in Zandvoort.

A multi-select facet counts its own values without its own selection. In a vector search, those counts come from the `k` closest documents without that selection, so the visitor can see what else is nearby. Each multi-select facet with a selection takes one extra search, and more if a selected value is too rare for the facet's list.

A vector search returns at most `k` hits, closest first. `total` is at most `k`, and pages go through those hits.

A higher score means closer. Scores use the same scale on every backend:

| Similarity | Score |
|---|---|
| Cosine | `(1 + cos) / 2` |
| Dot product | `(1 + dot) / 2` |
| L2 | `1 / (1 + distance²)` |

The similarity is part of the field, for example `VectorField(similarity=sift.Similarity.DOT_PRODUCT)`. The default is cosine. Changing the similarity or the model needs a rebuild.

## Hybrid search

Hybrid search ranks by text relevance and vector closeness together:

```python
RentalIndex.search().hybrid(
    "beach house",
    RentalIndex.embedding.nearest_text("beach house", k=50),
    semantic_ratio=0.5,
)
```

`semantic_ratio` sets the balance. At 0 sift runs just the text search. At 1 it runs just the vector search, including its limit of `k` neighbours. The unused side adds no hits or facet counts, also when results are pinned. The default is 0.5.

| Backend | How |
|---|---|
| Meilisearch | Native, with `q` and `hybrid.semanticRatio`. Each page fetches the same window (`max_total_hits`) because Meilisearch can omit semantic hits on smaller requests. For nullable vectors, sift fuses the two rankings so documents without vectors can still match the text. |
| Typesense | Native for fields the engine embeds, searched with `nearest_text()`. In other cases sift fuses the results. |
| OpenSearch | A native `hybrid` query, with scores normalised and weighted by the ratio. sift fuses the results itself when the search uses collapsing or boosts. |
| Others | sift runs the text search and the vector search with the same filters, then merges the two rankings with reciprocal rank fusion |

When sift fuses results, it reads the nearest `k` neighbours and follows the text ranking until it knows where each neighbour ranks or runs out of text matches. This keeps small pages in the same order as one large page. Both sides respect facet selections. Facet counts and highlights come from the text search. `total` counts the text matches plus the vector hits the text search didn't find.

This can require several requests. If fusion needs more than 10,000 hits on either side, reaches a lower engine limit or gets an inexact total, sift raises `UnsupportedFeature`. Narrow the search with filters or reduce `k`.

Scores and the exact order differ per engine, but the ratio means the same everywhere.

Hybrid searches always rank by relevance, so `order_by()` and cursors raise `InvalidSearch`. Synonyms expand the text side, and curations can pin results on top.

Pinned documents come before the nearest ones, as long as they pass the filters. They come on top of the `k` neighbours, and a pinned document that is also a neighbour appears once. Meilisearch can't pin results of a vector search itself, and Typesense counts pinned neighbours twice and leaves pins out of some facet counts. On both, sift looks up the pinned documents, reads all `k` neighbours and counts the facets from those documents. These searches refuse `native()` hooks, because a hook on the vector query wouldn't apply to the pinned documents. Use `filter()` instead.

## Backends

| Backend | Vector search |
|---|---|
| Memory, SQLite | Exact. Every candidate is scored, which is fine for small indexes. |
| PostgreSQL | Exact by default: SQL compares the vector of every document that passes the filters. Set `vectors` to use `pgvector` with an HNSW index. With pgvector 0.8 or later, filtered searches use iterative scans and still find `k` hits. |
| Elasticsearch | `dense_vector` and the `knn` query |
| OpenSearch | `knn_vector` (Lucene HNSW) and the `knn` query |
| Meilisearch | A `userProvided` embedder per field. Cosine only. |
| Typesense | A `float[]` field. Cosine or inner product. |
| Solr | `DenseVectorField` and the `knn` query parser |

## See also

- [Searching](searching.md)
- [Relevance](relevance.md)
- [Features per backend](../reference/backends/index.md)
