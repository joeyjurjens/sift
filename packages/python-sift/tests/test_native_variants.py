"""Variants the engine fills itself: which ones, and what Elasticsearch,
OpenSearch and Solr are sent (the document carries the value once)."""

import json

import python_sift as sift
from python_sift.backends.base import variants
from python_sift.backends.elasticsearch import ElasticsearchBackend
from python_sift.backends.esfamily.mapping import concrete_name
from python_sift.backends.solr.schema import copy_fields_for, to_solr
from python_sift.testing import TITLED, ConformanceTitledIndex


class Shapes(sift.Index):
    title = sift.TextField()
    title_words = sift.TextField(variant_of="title", searchable=True)
    title_exact = sift.KeywordField(variant_of="title", filterable=True)
    title_insensitive = sift.KeywordField(
        variant_of="title", filterable=True, normalizer=sift.Normalizer("lowercase")
    )
    code = sift.KeywordField()
    code_words = sift.TextField(variant_of="code", searchable=True)
    tags = sift.ListField(sift.KeywordField())
    tag_words = sift.ListField(sift.TextField(), variant_of="tags", searchable=True)

    class Meta:
        name = "native_variant_shapes"


def test_text_variants_go_native_keyword_ones_stay_with_sift():
    assert variants.native_variants(Shapes) == {
        "title_words": "title",
        "code_words": "code",
        "tag_words": "tags",
    }


def test_elasticsearch_maps_a_multi_field_and_an_alias():
    backend = ElasticsearchBackend("test", {})
    mapping = backend.mapping_for(ConformanceTitledIndex)["properties"]
    assert mapping["title_words"] == {"type": "alias", "path": "title.title_words"}
    assert mapping["title"]["fields"]["title_words"]["type"] == "text"
    assert mapping["tag_words"] == {"type": "alias", "path": "tags.tag_words"}
    # As you type stays sift's: its shingle subfields aren't reachable by alias.
    assert mapping["title_typed"]["type"] == "search_as_you_type"
    assert mapping["title_exact"]["type"] == "keyword"
    assert concrete_name(ConformanceTitledIndex, "title_words") == "title.title_words"


def test_elasticsearch_documents_carry_the_value_once():
    doc = ConformanceTitledIndex.prepare(TITLED[0])
    backend = ElasticsearchBackend("test", {})
    [source] = backend.sources_for(ConformanceTitledIndex, [doc])
    assert "title_words" not in source and "tag_words" not in source
    assert source["title"] == "Copper kettle" and source["title_exact"]


def test_solr_copies_text_variants_and_leaves_them_out_of_documents():
    assert {"source": "title", "dest": "title_words"} in copy_fields_for(
        ConformanceTitledIndex
    )
    body = to_solr(
        ConformanceTitledIndex,
        ConformanceTitledIndex.prepare(TITLED[0]),
        variants.native_variants(ConformanceTitledIndex),
    )
    assert "title_words" not in body and "tag_words" not in body
    kept = json.loads(body["sift_source"])
    assert "title_words" not in kept and kept["title"] == "Copper kettle"


def test_hits_get_natively_filled_variants_back_as_indexing_fills_them():
    doc = Shapes.prepare(
        {"id": 1, "title": "Desk lamp", "code": "AB-1", "tags": ["red", ""]}
    )
    stored = variants.without(
        Shapes.to_json(doc.data), variants.native_variants(Shapes)
    )
    back = variants.filled(
        Shapes, Shapes.from_json(stored), variants.native_variants(Shapes)
    )
    assert {
        name: back[name] for name in ("title_words", "code_words", "tag_words")
    } == {name: doc.data[name] for name in ("title_words", "code_words", "tag_words")}
