"""modelsearch searching with sift, no Wagtail: indexes made from
search_fields, queries and fields as modelsearch has them, the queryset's
filters on the engine (or the database, when the engine can't apply them
exactly), modelsearch's rebuild command, and an index printed as code."""

import pickle
from io import StringIO
from typing import Any

from django.core.management import call_command

import pytest
from modelsearch import query as ms_query
from modelsearch.backends import get_search_backend
from modelsearch.backends.base import SearchFieldError

from django_sift_modelsearch import checks, indexes
from django_sift_modelsearch.backend import SearchBackend
from python_sift import configuration, indexing
from python_sift.configuration import FieldSettings, IndexSettings
from python_sift.exceptions import UnsupportedFeature
from python_sift.query.nodes import And, FieldBoost, Fuzzy
from python_sift.registry import registry
from tests.shop.models import Brand, Country, Ebook, Product

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def empty_indexes():
    for index in registry:
        indexing.clear(index)
    yield
    for index in registry:
        indexing.clear(index)


@pytest.fixture
def products() -> dict[str, Any]:
    acme = Brand.objects.create(name="Acme")
    return {
        "kettle": Product.objects.create(
            title="Copper kettle", description="Boils water fast", price=40, brand=acme
        ),
        "lamp": Product.objects.create(
            title="Copper lamp", description="Bright", price=25, available=False
        ),
        "book": Ebook.objects.create(
            title="Copper mining", description="A history", price=10, file_format="epub"
        ),
    }


def q(queryset: Any) -> Any:
    """A queryset with modelsearch's methods (added at runtime)."""
    return queryset


def made(model: Any) -> Any:
    found = indexes.index_for(model)
    assert found is not None
    return found


def titles(results: Any) -> list[str]:
    return sorted(str(item.title) for item in results)


def test_the_backend_is_modelsearchs():
    assert isinstance(get_search_backend(), SearchBackend)


def test_an_index_is_made_from_search_fields():
    index = made(Ebook)
    assert index is made(Product), "a model and its subclasses share an index"
    fields = index.get_fields()
    assert fields["title"].searchable and getattr(fields["title"], "autocomplete")
    assert fields["title"].boost == 2
    assert fields["file_format"].searchable, "the subclass's own field"
    assert fields["price"].type_name == "integer" and fields["price"].sortable
    assert fields["available"].type_name == "boolean"
    assert fields["brand_name"].searchable, "RelatedFields"
    assert "brand" not in index.public_fields(), "a relation: not offered in forms"
    assert "price" in index.public_fields()


def test_a_related_field_both_searched_and_filtered_gets_a_keyword_copy(products):
    index = made(Product)
    fields = index.get_fields()
    assert fields["brand_name"].searchable, "still searched"
    copy = fields["brand_name_filter"]
    assert copy.filterable and copy.facetable
    assert "brand_name_filter" in index.public_fields(), "a facet worth offering"
    indexing.rebuild(index)
    acme = index.search().filter(index.brand_name_filter == "Acme").execute()
    assert [hit.doc.title for hit in acme] == ["Copper kettle"]
    assert titles(q(Product.objects).search("acme")) == ["Copper kettle"]


def test_objects_are_found_with_their_types(products):
    assert titles(q(Product.objects).search("copper")) == [
        "Copper kettle",
        "Copper lamp",
        "Copper mining",
    ]
    assert titles(q(Ebook.objects).search("copper")) == ["Copper mining"]
    assert titles(q(Product.objects).search("epub")) == ["Copper mining"]
    assert titles(q(Product.objects).search("acme")) == ["Copper kettle"], "related"


def test_each_object_is_indexed_once_as_its_most_specific_type(products):
    documents = list(made(Product).get_documents())
    assert sorted((type(obj).__name__, obj.pk) for obj in documents) == sorted(
        (type(obj).__name__, obj.pk) for obj in products.values()
    )


def test_open_ended_exact_results_read_the_backends_candidates(products, settings):
    from modelsearch.backends import get_search_backend as fresh

    settings.MODELSEARCH_BACKENDS = {
        "default": {"BACKEND": "django_sift_modelsearch.backend", "CANDIDATES": 1}
    }
    backend = fresh()
    assert backend.candidates == 1
    results = backend.search("copper", Product.objects.all())
    assert len(list(results[1:])) == 1, "one candidate, from the second"


def test_candidates_stay_within_the_engines_largest_page(products, settings):
    from python_sift.backends.base.handler import backends

    # Typesense returns at most 250 hits a page, fewer than CANDIDATES.
    settings.SEARCH_BACKENDS = {
        "default": {
            "BACKEND": "python_sift.backends.memory.MemoryBackend",
            "OPTIONS": {
                "behave_like": "python_sift.backends.typesense.TypesenseBackend"
            },
        }
    }
    backends.close_all()
    try:
        indexing.rebuild(made(Product))
        everything = ["Copper kettle", "Copper lamp", "Copper mining"]
        assert titles(q(Product.objects).search("copper")) == everything
        by_title = q(Product.objects.order_by("title")).search("copper")
        assert titles(by_title) == everything, "the database orders the candidates"
    finally:
        backends.close_all()


def test_modelsearchs_query_objects(products):
    phrase = q(Product.objects).search(ms_query.Phrase("water fast"))
    assert titles(phrase) == ["Copper kettle"]
    both = ms_query.PlainText("copper") & ms_query.PlainText("bright")
    assert titles(q(Product.objects).search(both)) == ["Copper lamp"]
    every = q(Product.objects.filter(price__lt=30)).search(ms_query.MatchAll())
    assert titles(every) == ["Copper lamp", "Copper mining"]


def test_the_querysets_filters_run_on_the_engine(products):
    found = q(Product.objects.filter(available=True, price__gte=20)).search("copper")
    assert found.query_compiler.exact
    assert titles(found) == ["Copper kettle"]
    some = q(Product.objects.filter(pk__in=[products["lamp"].pk])).search("copper")
    assert some.query_compiler.exact and titles(some) == ["Copper lamp"]
    branded = q(Product.objects.filter(brand__isnull=False)).search("copper")
    assert titles(branded) == ["Copper kettle"]


def test_what_the_engine_cant_apply_the_database_does(products):
    found = q(Product.objects.filter(title__icontains="LAMP")).search("copper")
    assert not found.query_compiler.exact
    assert titles(found) == ["Copper lamp"]
    joined = q(Product.objects.filter(brand__name="Acme")).search("copper")
    assert not joined.query_compiler.exact and titles(joined) == ["Copper kettle"]


def test_results_page_count_facet_and_score(products):
    found = q(Product.objects).search("copper")
    assert found.count() == 3 and len(found[1:3]) == 2
    assert found.facet("available") == {True: 2, False: 1}
    scored = list(found.annotate_score("relevance"))
    assert all(getattr(item, "relevance") is not None for item in scored)


def test_autocomplete_and_fields(products):
    assert titles(q(Product.objects).autocomplete("cop")) == [
        "Copper kettle",
        "Copper lamp",
        "Copper mining",
    ]
    only = q(Product.objects).search("bright", fields=["description"])
    assert titles(only) == ["Copper lamp"]


def test_the_rebuild_command_rebuilds_through_sift(products):
    indexing.clear(made(Product))
    assert q(Product.objects).search("copper").count() == 0
    call_command("rebuild_modelsearch_index", stdout=StringIO())
    assert q(Product.objects).search("copper").count() == 3


def test_integrations_hide_their_bookkeeping_from_forms():
    index = made(Product)
    indexes.hide_from_forms("price")
    try:
        assert "price" not in index.public_fields()
        assert index.get_field("price").filterable, "searches still filter on it"
    finally:
        indexes._hidden.discard("price")


def test_hits_load_as_their_most_specific_objects_async_too(products):
    from asgiref.sync import async_to_sync

    results = made(Product).search("copper").execute()
    loaded = async_to_sync(results.aobjects)()
    assert loaded == results.objects()
    assert {type(obj) for obj in loaded} == {Product, Ebook}


def test_an_index_can_be_printed_as_code():
    out = StringIO()
    call_command("sift_modelsearch_export", "shop.Ebook", stdout=out)
    code = out.getvalue()
    assert "class ProductIndex(ModelSearchIndex):" in code
    assert "file_format = sift.TextField(null=True, searchable=True)" in code
    assert "price = sift.IntegerField(" in code
    compile(code, "exported", "exec")


def test_a_made_index_filters_by_any_queryset(products):
    import django_sift as sift

    ProductIndex = made(Product)
    acme = sift.in_queryset(Product.objects.filter(brand__name="Acme"))
    results = (
        ProductIndex.search("copper")
        .filter(acme)
        .facet(ProductIndex.available.terms())
        .execute()
    )
    assert [hit.doc.title for hit in results] == ["Copper kettle"], "a join"
    ebooks = sift.in_queryset(Ebook.objects.all())
    loaded = ProductIndex.search("copper").filter(ebooks).execute().objects()
    assert [type(obj) for obj in loaded] == [Ebook], "a subclass's own, as itself"
    everything = ProductIndex.search("mining").execute()
    assert [type(obj) for obj in everything.objects()] == [Ebook], "most specific"


def test_a_made_index_and_its_results_can_be_pickled_for_a_results_cache(products):
    index = made(Product)
    indexing.rebuild(index)
    restored = pickle.loads(pickle.dumps(index.search("copper").execute()))
    assert restored.index is index
    assert sorted(hit.doc.title for hit in restored) == [
        "Copper kettle",
        "Copper lamp",
        "Copper mining",
    ]


def test_a_related_sub_fields_boost_is_kept():
    fields = made(Product).get_fields()
    assert fields["brand_name"].boost == 3
    assert getattr(fields["brand_name"], "autocomplete"), "one field for both entries"


def test_nested_related_fields_are_read_through_both_relations(products):
    holland = Country.objects.create(name="Holland")
    products["kettle"].brand.country = holland
    products["kettle"].brand.save()
    index = made(Product)
    assert index.get_field("brand_country_name").searchable
    indexing.rebuild(index)
    assert titles(q(Product.objects).search("holland")) == ["Copper kettle"]


def query_of(results: Any) -> Any:
    return results.query_compiler.search.spec.query


def test_fields_keep_their_boosts(products):
    found = q(Product.objects).search("copper", fields=["title", "description"])
    assert query_of(found).fields == (
        FieldBoost("title", 2.0),
        FieldBoost("description", 1.0),
    )


def test_fields_keep_a_boost_changed_in_the_admin(products):
    index = made(Product)
    before = configuration.provider
    configuration.use(
        lambda found: (
            IndexSettings(fields={"description": FieldSettings(boost=4.0)})
            if found is index
            else None
        )
    )
    try:
        found = q(Product.objects).search("copper", fields=["description"])
        assert query_of(found).fields == (FieldBoost("description", 4.0),)
    finally:
        configuration.use(before)


def test_an_unknown_field_raises_modelsearchs_error(products):
    with pytest.raises(SearchFieldError) as raised:
        q(Product.objects).search("bright", fields=["price"])
    assert raised.value.field_name == "price"


@pytest.mark.parametrize(
    "query",
    [
        ms_query.Boost(ms_query.PlainText("copper"), 2.0),
        ms_query.PlainText("copper", boost=2.0),
        ms_query.Boost(ms_query.PlainText("copper"), 2.0)
        | ms_query.Boost(ms_query.PlainText("bright"), 2.0),
        ms_query.Boost(ms_query.PlainText("copper"), 3.0)
        & ~ms_query.PlainText("water"),
    ],
    ids=["top level", "plain text", "every branch alike", "beside a not"],
)
def test_a_boost_that_keeps_the_order_is_dropped(products, query):
    assert titles(q(Product.objects).search(query))


@pytest.mark.parametrize(
    "query",
    [
        ms_query.Boost(ms_query.PlainText("copper"), 2.0) | ms_query.PlainText("lamp"),
        ms_query.PlainText("copper", boost=2.0) | ms_query.PlainText("lamp"),
    ],
    ids=["boost", "plain text"],
)
def test_a_boost_weighing_one_branch_against_another_is_refused(products, query):
    with pytest.raises(UnsupportedFeature, match="one part of a query"):
        titles(q(Product.objects).search(query))


def test_a_fuzzy_query_keeps_its_operator(products):
    every = q(Product.objects).search(ms_query.Fuzzy("coper kettle", operator="and"))
    assert query_of(every) == And((Fuzzy("coper"), Fuzzy("kettle")))
    some = q(Product.objects).search(ms_query.Fuzzy("coper kettle"))
    assert query_of(some) == Fuzzy("coper kettle")


def test_ordering_by_sortable_fields_runs_on_the_engine(products):
    by_price = q(Product.objects.order_by("-price")).search(
        "copper", order_by_relevance=False
    )
    assert by_price.query_compiler.exact
    assert [item.title for item in by_price] == [
        "Copper kettle",
        "Copper lamp",
        "Copper mining",
    ]
    assert by_price.count() == 3


def test_ordering_by_a_field_the_index_cant_sort_runs_in_the_database(products):
    by_description = q(Product.objects.order_by("description")).search(
        "copper", order_by_relevance=False
    )
    assert not by_description.query_compiler.exact
    assert [item.title for item in by_description] == [
        "Copper mining",
        "Copper kettle",
        "Copper lamp",
    ]


def model_search_index(name: str, base: Any) -> Any:
    """An index the project registered for Product, as its sift.py would."""
    import django_sift as sift

    meta = type("Meta", (), {"model": Product, "name": name})
    return type(
        f"{name}_index",
        (base,),
        {"title": sift.TextField(searchable=True), "Meta": meta},
    )


@pytest.fixture
def registered():
    added: list[Any] = []

    def register(index: Any) -> Any:
        registry.register(index)
        added.append(index)
        return index

    yield register
    for index in added:
        registry.unregister(index)


def test_a_modelsearch_index_wins_over_a_plain_model_index_registered_first(
    registered,
):
    import django_sift as sift

    registered(model_search_index("plain_products", sift.ModelIndex))
    owned = registered(model_search_index("owned_products", indexes.ModelSearchIndex))
    assert indexes.index_for(Product) is owned
    assert indexes.index_for(Ebook) is owned
    assert checks.check_indexes() == []


def test_two_modelsearch_indexes_for_one_model_are_an_error(registered):
    registered(model_search_index("first_products", indexes.ModelSearchIndex))
    registered(model_search_index("second_products", indexes.ModelSearchIndex))
    assert [error.id for error in checks.check_indexes()] == ["sift_modelsearch.E001"]


def test_a_plain_model_index_serving_an_indexed_model_is_a_warning(registered):
    import django_sift as sift

    plain = registered(model_search_index("plain_products", sift.ModelIndex))
    assert indexes.index_for(Product) is plain
    assert [error.id for error in checks.check_indexes()] == ["sift_modelsearch.W001"]


def test_search_auto_update_off_while_sift_tracks_changes_is_a_warning(monkeypatch):
    monkeypatch.setattr(Product, "search_auto_update", False, raising=False)
    assert [warning.id for warning in checks.check_auto_update()] == [
        "sift_modelsearch.W002"
    ]
