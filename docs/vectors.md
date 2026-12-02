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
from sift.embedders import CachedEmbedder, SentenceTransformerEmbedder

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
- **Queries.** `nearest_text(text, k=)` embeds the query with the same embedder. In hybrid search: `search.hybrid("sea", ArticleIndex.embedding.nearest_text("sea"))`.
- **`CachedEmbedder`** remembers recent texts per process, so a popular query isn't embedded again on every search.

| Embedder | Install | Notes |
|---|---|---|
| `SentenceTransformerEmbedder(model, normalize=True)` | `py-sift[sentence-transformers]` | A local model, loaded on first use; `dims` comes from the model |
| `OpenAIEmbedder(model="text-embedding-3-small", dims=1536)` | `py-sift[openai]` | OpenAI's API, or a compatible one through `client=`. Extra keyword arguments go to `openai.OpenAI` (`api_key=`, `base_url=`). |
| `FunctionEmbedder(fn, dims=)` | | Any function from a list of texts to a list of vectors, e.g. another provider's API |

An embedder is any object with `dims` and `embed(texts) -> list of vectors`, so writing your own takes a few lines.

**Engine-side embedding.** Meilisearch, Typesense and Elasticsearch can also embed text themselves, with their own embedder or inference settings. sift doesn't configure those: it embeds on the Python side, so the same vectors work on every backend. You can still use the engines' own embedding through `native()` and `index_settings`.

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

It works on every backend with both text and vector search. sift runs the text search and the vector search with the same filters, then fuses the two rankings with reciprocal rank fusion. RRF only looks at positions, so the incomparable scores of the two sides don't matter.

- Hybrid searches always rank by relevance, so `order_by()` and cursors raise.
- Facets and highlights come from the text side.
- `total` counts the text matches plus the vector hits the text didn't find.
- Synonyms expand the text side, and curations can pin results on top.

