import datetime as dt
from types import SimpleNamespace

import pytest

import python_sift as sift
from python_sift.backends.elasticsearch import ElasticsearchBackend
from python_sift.exceptions import ConfigurationError, DocumentError, FieldError
from python_sift.query.nodes import Within
from python_sift.results import document_json


class Author(sift.Object):
    name = sift.KeywordField(filterable=True, source="full_name")
    joined = sift.DateField(null=True, filterable=True)


class Variant(sift.Object):
    color = sift.KeywordField(filterable=True, facetable=True)
    stock = sift.IntegerField(filterable=True)


class BookIndex(sift.Index):
    title = sift.TextField()
    author = sift.ObjectField(Author, source="writer")
    variants = sift.NestedField(Variant, source="editions.all")

    class Meta:
        name = "objects_books"


def book(**extra):
    editions = [SimpleNamespace(color="red", stock=1), {"color": "blue", "stock": 0}]
    return SimpleNamespace(
        id=1,
        title="Dune",
        writer=SimpleNamespace(full_name="Frank Herbert", joined=dt.date(1965, 8, 1)),
        editions=SimpleNamespace(all=lambda: editions),
        **extra,
    )


def test_sub_fields_are_fields_of_the_index():
    assert list(BookIndex.get_fields()) == [
        "title",
        "author.name",
        "author.joined",
        "variants",
        "variants.color",
        "variants.stock",
    ]
    assert BookIndex.author.name.name == "author.name"
    assert BookIndex.get_field("variants.stock").filterable


def test_prepare_follows_sources_and_callables():
    data = BookIndex.prepare(book()).data
    assert data["author.name"] == "Frank Herbert"
    assert data["author.joined"] == dt.date(1965, 8, 1)
    assert data["variants"] == [
        {"color": "red", "stock": 1},
        {"color": "blue", "stock": 0},
    ]
    assert data["variants.color"] == ["red", "blue"]


def test_missing_object_needs_null():
    obj = book()
    obj.writer = None
    with pytest.raises(DocumentError, match="author is None"):
        BookIndex.prepare(obj)


def test_missing_element_value_needs_null():
    obj = book()
    obj.editions = SimpleNamespace(all=lambda: [{"color": "red"}])
    with pytest.raises(DocumentError, match="variants.stock is None"):
        BookIndex.prepare(obj)


def test_documents_expose_typed_objects():
    doc = BookIndex.from_document(BookIndex.prepare(book()))
    assert doc.author.name == "Frank Herbert"
    assert [v.color for v in doc.variants] == ["red", "blue"]
    assert document_json(BookIndex, doc._data, ["author", "variants"]) == {
        "author": {"name": "Frank Herbert", "joined": "1965-08-01"},
        "variants": [{"color": "red", "stock": 1}, {"color": "blue", "stock": 0}],
    }


def test_from_json_derives_sub_fields_from_elements():
    stored = BookIndex.to_json(BookIndex.prepare(book()).data)
    del stored["variants.color"], stored["variants.stock"]
    assert BookIndex.from_json(stored)["variants.color"] == ["red", "blue"]


def test_match_builds_a_within_node():
    variants = BookIndex.variants
    node = variants.match((variants.color == "red") & (variants.stock > 0))
    assert isinstance(node, Within)
    assert node.path == "variants"


def test_match_only_on_nested_fields_and_their_own_fields():
    with pytest.raises(FieldError, match="needs a nested field"):
        BookIndex.author.match(BookIndex.author.name == "x")
    with pytest.raises(FieldError, match="can't filter 'title'"):
        BookIndex.variants.match(sift.Q(title="x"))


def test_objects_cant_contain_objects():
    with pytest.raises(ConfigurationError):

        class Outer(sift.Object):
            inner = sift.ObjectField(Author)


def test_elasticsearch_maps_elements_as_nested():
    backend = ElasticsearchBackend("test", {})
    properties = backend.mapping_for(BookIndex)["properties"]
    assert properties["variants"]["type"] == "nested"
    assert properties["variants"]["include_in_root"] is True
    assert set(properties["variants"]["properties"]) == {"color", "stock"}
    assert "variants.color" not in properties
    assert properties["author.name"]["type"] == "keyword"
    [source] = backend.sources_for(BookIndex, [BookIndex.prepare(book())])
    assert "variants.color" not in source
    assert source["variants"][0] == {"color": "red", "stock": 1}
