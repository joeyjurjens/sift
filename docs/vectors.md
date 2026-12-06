# Vector and hybrid search

A `VectorField` stores an embedding, and `nearest()` finds the documents closest to a query vector:

```python
class ArticleIndex(sift.ModelIndex):
    title = sift.TextField()
    category = sift.KeywordField(filterable=True)
    embedding = sift.VectorField(dims=384)  # similarity=sift.Similarity.COSINE

    def prepare_embedding(self, article):
        return model.encode(article.title + "\n" + article.body)


query_vector = model.encode("quiet place by the sea")
ArticleIndex.search().query(ArticleIndex.embedding.nearest(query_vector, k=20))
ArticleIndex.search().query(ArticleIndex.embedding.nearest(query_vector, k=20)).filter(
    ArticleIndex.category == "travel"
)
```

You can bring the vectors yourself, as above, or let the field embed its text with an **embedder**.

## Embedders

```python
from sift.schema.embedders import CachedEmbedder, SentenceTransformerEmbedder

embedder = CachedEmbedder(SentenceTransformerEmbedder("all-MiniLM-L6-v2"))


class ArticleIndex(sift.ModelIndex):
    title = sift.TextField()
    body = sift.TextField()
    embedding = sift.VectorField(
        dims=384, embedder=embedder, embed_from=["title", "body"]
    )


ArticleIndex.search().query(
    ArticleIndex.embedding.nearest_text("quiet place by the sea", k=20)
)
```

- **What gets embedded.** `embed_from` names the fields whose text is embedded, joined by new lines. Alternatively, a `prepare_<field>()` hook can return text, and that text is embedded.
- **Batches.** Documents are embedded a batch at a time, in one embedder call per indexing batch, never one call per document.
- **When.** Documents are embedded when they're written (`sift.indexing`, Django's syncing), per backend, so a backend whose engine embeds the field gets the text instead.
- **Queries.** `nearest_text(text, k=)` embeds the query with the same embedder. In hybrid search: `search.hybrid("sea", ArticleIndex.embedding.nearest_text("sea"))`.
- **`CachedEmbedder`** remembers recent texts per process, so a popular query isn't embedded again on every search.

| Embedder | Install | Notes |
|---|---|---|
| `SentenceTransformerEmbedder(model, normalize=True)` | `py-sift[sentence-transformers]` | A local model, loaded on first use; `dims` comes from the model |
| `OpenAIEmbedder(model="text-embedding-3-small", dims=1536)` | `py-sift[openai]` | OpenAI's API, or a compatible one through `client=`. Extra keyword arguments go to `openai.OpenAI` (`api_key=`, `base_url=`). |
| `FunctionEmbedder(fn, dims=)` | | Any function from a list of texts to a list of vectors, e.g. another provider's API |

An embedder is any object with `dims` and `embed(texts) -> list of vectors`, so writing your own takes a few lines.

## Embedding in the engine

Meilisearch, Typesense and OpenSearch can embed text themselves. Turn it on per engine in the field's `options`; sift then sends text instead of vectors, both for documents and for `nearest_text()` queries, and the engine embeds it the way it does natively:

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

| Engine | Option | `True` means | Other settings | How sift uses it |
|---|---|---|---|---|
| Meilisearch | `{"embedder": ...}` | `huggingFace` with `BAAI/bge-small-en-v1.5`, run by Meilisearch | Meilisearch's own embedder settings: `{"source": "openAi", "model": "text-embedding-3-small", "apiKey": "..."}`, `ollama`, `rest`, ... | An embedder per vector field. Its `documentTemplate` reads the text sift stores in `sift_text_<field>`, unless you give your own template. Queries are `q` with `hybrid` |
| Typesense | `{"embed": ...}` | the built-in `ts/all-MiniLM-L12-v2` | a `model_config`: `{"model_name": "openai/text-embedding-3-small", "api_key": "..."}`, other built-in or remote models | An auto-embedding field that embeds `sift_text_<field>`. Queries are `q` on the embedding field |
| OpenSearch | `{"model": ...}` | the pretrained `huggingface/sentence-transformers/all-MiniLM-L6-v2` (384 dims), registered and deployed by sift on first use | a deployed model's id (`"model": "<id>"`, with `dims=` on the field), or another pretrained model (`{"name", "version", "model_format", "dims"}`) | An ingest pipeline with a `text_embedding` processor, as the index's default pipeline. Queries are `neural` queries |
| Elasticsearch | | | | Not available: its inference API needs a paid licence (the free Basic licence refuses it), so Elasticsearch uses Python embedders |
| PostgreSQL, SQLite, memory | | | | Python embedders |

- **Defaults need no API key.** The default models are small and run inside the engine, downloaded the first time.
- **Both at once.** With engine options and a Python `embedder`, each backend uses its engine where it embeds and the embedder elsewhere. Without an embedder, a backend that can't embed raises `ConfigurationError` when documents with text reach it.
- **`dims`** may be left out when an embedder or the engine's model knows it. OpenSearch needs it for a model given by id.
- **Vectors from your code** for an engine-embedded field: on Meilisearch, a vector instead of text is stored as is (`regenerate: false`).
- **Changing the model** changes the vectors, so rebuild the index. Typesense collections and OpenSearch pipelines get the model when they're created.
- **Slow first start.** Creating the index downloads the model. Typesense's `model_timeout` option (default 600 seconds) and OpenSearch's (the same) say how long sift waits for it.
- **OpenSearch cluster settings.** Models run on ML nodes. On a cluster without them, allow data nodes: `plugins.ml_commons.only_run_on_ml_node: false`.
- **Meilisearch** embeds at most `documentTemplateMaxBytes` (400 by default) of each text; raise it in the embedder settings for long texts.

- **Filters first.** Filters are applied before the `k` nearest are picked, so a filtered search still finds up to `k` hits instead of fewer.
- **Results.** You get at most `k` hits, closest first, and `total` is at most `k`. Pages go through those `k` hits.
- **Scores.** Higher is closer, with Elasticsearch's scale on every backend: cosine `(1 + cos) / 2`, dot product `(1 + dot) / 2`, L2 `1 / (1 + distance²)`.
- **Similarity.** It is part of the field, because engines build their vector indexes for one metric. Changing it needs a rebuild.

| Backend | How |
|---|---|
| Memory, SQLite | exact, by scanning (fine for small indexes) |
| PostgreSQL | `pgvector`, with an HNSW index per index and vector field; set `OPTIONS["vectors"] = True`. With pgvector 0.8+, filtered searches use iterative index scans, so they still find `k` hits. |
| Elasticsearch | `dense_vector` + `knn` query (vectors are kept in `_source`) |
| OpenSearch | `knn_vector` (Lucene HNSW) + `knn` query |
| Meilisearch | a `userProvided` embedder per vector field; cosine only |
| Typesense | `float[]` field with `num_dim`; cosine or inner product |

**Hybrid search** combines text relevance and vector nearness:

```python
ArticleIndex.search().hybrid(
    "quiet place by the sea",
    ArticleIndex.embedding.nearest(query_vector, k=50),
    semantic_ratio=0.5,  # 0 = text only, 1 = vector only
).filter(ArticleIndex.category == "travel")
```

It works on every backend with both text and vector search, the way each engine does it:

| Backend | Hybrid search |
|---|---|
| Meilisearch | native: `q` plus `hybrid.semanticRatio`, with your vector or the engine's embedding |
| Typesense | native for engine-embedded fields: keywords and the embedding in `query_by`, `alpha` as the ratio. With your own vectors, sift fuses |
| OpenSearch | native: a `hybrid` query with a search pipeline in the request, scores normalised (min-max) and weighted by the ratio. Sift fuses for ratios of exactly 0 or 1, and with sorting, cursors, collapsing, boosts or pins |
| Others | sift runs the text search and the vector search with the same filters, then fuses the two rankings with reciprocal rank fusion. RRF only looks at positions, so the incomparable scores of the two sides don't matter |

So scores and the exact order differ per engine; the ratio means the same everywhere (0 text only, 1 vector only).

- Hybrid searches always rank by relevance, so `order_by()` and cursors raise.
- With sift's fusion: facets and highlights come from the text side, and `total` counts the text matches plus the vector hits the text didn't find. Native hybrid searches use the engine's facets and totals.
- Synonyms expand the text side, and curations can pin results on top.

