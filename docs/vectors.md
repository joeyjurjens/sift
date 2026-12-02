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

You bring the embeddings, from any model or API, in a `prepare_<field>()` hook and at query time. sift doesn't pick a model for you.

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

