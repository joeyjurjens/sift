"""sift as a django-modelsearch backend.

    MODELSEARCH_BACKENDS = {
        "default": {"BACKEND": "django_sift_modelsearch.backend"},
    }

(``WAGTAILSEARCH_BACKENDS`` in Wagtail, whose search is modelsearch.)
Everything that searches through modelsearch goes through a backend:
``Model.objects.search(q)`` and ``autocomplete(q)`` in a project's views,
and in Wagtail the admin's page search and listings, choosers, snippets
and the API. With this one, they search sift's index for the model
(``indexes.index_for``: the project's, or one made from ``search_fields``)
on sift's engines, with what sift's console sets up: synonyms, curations,
stopwords, analytics.

How a search runs:

- The query (text, or modelsearch's ``PlainText``, ``Phrase``, ``Fuzzy``,
  ``And``/``Or``/``Not``, ``MatchAll``) becomes sift's; ``fields=`` names
  the searched fields as ``search_fields`` does; ``autocomplete()``
  matches the last word as a prefix.
- The queryset's filters become sift filters where they mean the same
  (``filters``), and the engine pages the results: counts and pages are
  exact.
- Otherwise (a filter sift can't express, or ordering by the queryset's
  own fields) the engine finds the candidates, up to ``CANDIDATES`` (1000)
  in relevance order, and the database applies the queryset to them:
  every filter honoured, the queryset's ordering kept; only matches past
  the candidates are left out.

Options: ``CANDIDATES``, and ``USING`` (a sift backend alias; default:
each index's first).
"""

from collections import OrderedDict
from typing import Any

from django.db import models
from django.db.models import Case, IntegerField, Value, When

from modelsearch import query as ms_query
from modelsearch.backends.base import (
    BaseIndex,
    BaseSearchBackend,
    BaseSearchResults,
    EmptySearchResults,
)

from django_sift import tracking
from django_sift.indexes import ModelIndex
from django_sift_modelsearch import filters, indexes
from sift import indexing
from sift.query.facets import TermsFacet
from sift.query.nodes import (
    And,
    AnyOf,
    Autocomplete,
    FieldBoost,
    Fuzzy,
    Match,
    Node,
    Not,
    Operator,
    Or,
    Phrase,
)
from sift.query.search import Search

CANDIDATES = 1000


class Plan:
    """One search: the sift search, and how its results meet the queryset."""

    def __init__(
        self,
        backend: "SiftSearchBackend",
        index: type[ModelIndex],
        queryset: models.QuerySet[Any],
        query: Any,
        *,
        fields: list[str] | None,
        operator: str | None,
        order_by_relevance: bool,
        autocomplete: bool,
    ) -> None:
        self.backend = backend
        self.index = index
        self.queryset = queryset
        self._candidates: models.QuerySet[Any] | None = None
        self._scores: dict[str, float | None] = {}
        self.order_by_relevance = order_by_relevance
        search = index.search()
        if backend.alias:
            search = search.using(backend.alias)
        text = _query_node(index, query, fields, operator, autocomplete)
        if text is not None:
            search = search.query(text)
        self.exact = order_by_relevance or queryset.query.order_by == ()
        try:
            found = filters.translate(queryset, self._field_name)
        except filters.Untranslatable:
            found = ()
            self.exact = False
        types = self._types()
        if types is None:
            self.exact = False
        else:
            found = (*found, *types)
        self.search: Search[Any] = search.filter(*found) if found else search
        self.queryset_ordered = not order_by_relevance and bool(queryset.query.order_by)
        if self.queryset_ordered:
            self.exact = False

    def _field_name(self, target: models.Field[Any, Any]) -> str:
        """The index field filtering on ``target``, or ``Untranslatable``."""
        spec = getattr(self.index, "spec", None)
        if spec is not None:
            for name in (target.name, target.attname):
                if name in spec.filters:
                    return spec.filters[name]
            if target.primary_key:
                return filters.PK
            raise filters.Untranslatable(f"{target.name} isn't a FilterField")
        declared = self.index.get_fields()
        for name in (target.name, target.attname):
            if name in declared and declared[name].filterable:
                return name
        if target.primary_key:
            return filters.PK
        raise filters.Untranslatable(f"{target.name} isn't filterable in the index")

    def _types(self) -> tuple[Node, ...] | None:
        """For a model sharing its root's index: only documents of its type.
        None when the index can't tell types apart."""
        model = self.queryset.model
        if model is self.index.options().model:
            return ()
        if indexes.TYPES not in self.index.get_fields():
            return None
        return (AnyOf(indexes.TYPES, (model._meta.label_lower,)),)

    def objects(self, start: int, stop: int | None, score: str | None) -> list[Any]:
        if self.exact:
            size = (stop - start) if stop is not None else CANDIDATES
            if size <= 0:
                return []
            hits = _window(self.search, start, size)
            ids = [hit.id for hit in hits]
            scores = {hit.id: hit.score for hit in hits}
            found = self.queryset.filter(pk__in=ids).in_bulk()
            objects = [
                found[key] for key in map(_pk(self.queryset), ids) if key in found
            ]
        else:
            ordered = self._candidates_queryset()
            objects = list(ordered[start:stop])
            scores = self._scores
        if score is not None:
            for obj in objects:
                setattr(obj, score, scores.get(str(obj.pk)))
        return objects

    def count(self) -> int:
        if self.exact:
            return self.search.page(1, size=1).execute().total
        return self._candidates_queryset().count()

    def _candidates_queryset(self) -> models.QuerySet[Any]:
        """The queryset narrowed to the engine's candidates, in relevance
        order unless it has its own; the engine is asked once per plan."""
        if self._candidates is not None:
            return self._candidates
        results = self.search.page(1, size=self.backend.candidates).execute()
        ids = [hit.id for hit in results.hits]
        self._scores = {hit.id: hit.score for hit in results.hits}
        convert = _pk(self.queryset)
        keys = [convert(i) for i in ids]
        narrowed = self.queryset.filter(pk__in=keys)
        if not self.queryset_ordered and keys:
            rank = Case(
                *(
                    When(pk=key, then=Value(position))
                    for position, key in enumerate(keys)
                ),
                output_field=IntegerField(),
            )
            narrowed = narrowed.order_by(rank)
        self._candidates = narrowed
        return narrowed

    def facet(self, field_name: str) -> "OrderedDict[Any, int]":
        name = self._field_name(self.queryset.model._meta.get_field(field_name))
        if self.exact and self.index.get_field(name).facetable:
            results = (
                self.search.facet(TermsFacet(name, size=100)).page(1, size=1).execute()
            )
            return OrderedDict(
                (bucket.value, bucket.count) for bucket in results.facets[name].buckets
            )
        rows = (
            self._candidates_queryset()
            .order_by()
            .values(field_name)
            .annotate(count=models.Count("pk"))
            .order_by("-count")
        )
        return OrderedDict((row[field_name], row["count"]) for row in rows)


def _window(search: Search[Any], start: int, size: int) -> list[Any]:
    """Hits ``start`` to ``start + size``: a page when the window is one,
    else from the first page up (pagination asks for pages)."""
    if start % size == 0:
        return list(search.page(start // size + 1, size=size).execute().hits)
    return list(search.page(1, size=start + size).execute().hits)[start:]


def _pk(queryset: models.QuerySet[Any]) -> Any:
    """Turns a document id back into the model's primary key."""
    return queryset.model._meta.pk.to_python


def _query_node(
    index: type[ModelIndex],
    query: Any,
    fields: list[str] | None,
    operator: str | None,
    autocomplete: bool,
) -> Node | None:
    """modelsearch's query (text or query objects) as a sift text query."""
    boosts = _fields(index, fields)
    op = Operator.AND if (operator or "").lower() == "and" else Operator.OR

    def convert(item: Any) -> Node | None:
        if isinstance(item, str):
            if autocomplete:
                return Autocomplete(item, fields=boosts)
            return Match(item, fields=boosts, operator=op)
        if isinstance(item, ms_query.MatchAll):
            return None
        if isinstance(item, ms_query.PlainText):
            item_op = Operator.AND if item.operator == "and" else Operator.OR
            if autocomplete:
                return Autocomplete(item.query_string, fields=boosts)
            return Match(item.query_string, fields=boosts, operator=item_op)
        if isinstance(item, ms_query.Phrase):
            return Phrase(item.query_string, fields=boosts)
        if isinstance(item, ms_query.Fuzzy):
            return Fuzzy(item.query_string, fields=boosts)
        if isinstance(item, ms_query.Boost):
            return convert(item.subquery)
        if isinstance(item, ms_query.And | ms_query.Or):
            parts = [part for sub in item.subqueries if (part := convert(sub))]
            joined = And if isinstance(item, ms_query.And) else Or
            return (
                joined(tuple(parts))
                if len(parts) > 1
                else (parts[0] if parts else None)
            )
        if isinstance(item, ms_query.Not):
            inner = convert(item.subquery)
            return Not(inner) if inner is not None else None
        raise TypeError(f"Can't search with {item!r}.")

    return convert(query)


def _fields(index: type[ModelIndex], names: list[str] | None) -> tuple[FieldBoost, ...]:
    """``fields=`` as ``search_fields`` names them, as the index's fields."""
    if not names:
        return ()
    spec = getattr(index, "spec", None)
    mapping = spec.text if spec is not None else {}
    found = []
    for name in names:
        target = mapping.get(name, name)
        declared = index.get_fields().get(target)
        if declared is None or not declared.searchable:
            raise ValueError(
                f"Can't search {name}: {index._meta.name} doesn't search it."
            )
        found.append(FieldBoost(target, 1.0))
    return tuple(found)


class SiftSearchResults(BaseSearchResults):
    supports_facet = True

    def _do_search(self) -> list[Any]:
        return self.query_compiler.objects(self.start, self.stop, self._score_field)

    def _do_count(self) -> int:
        total = self.query_compiler.count()
        total = max(total - self.start, 0)
        if self.stop is not None:
            total = min(total, self.stop - self.start)
        return total

    def facet(self, field_name: str) -> "OrderedDict[Any, int]":
        return self.query_compiler.facet(field_name)


class SiftIndex(BaseIndex):
    """modelsearch's handle on one sift index, for ``update_index`` and the
    save/delete signals."""

    def __init__(self, backend: "SiftSearchBackend", index: type[ModelIndex]) -> None:
        super().__init__(backend)
        self.index = index

    def get_key(self) -> str:
        return self.index._meta.name

    def add_model(self, model: type[models.Model]) -> None:
        indexing.setup(self.index, using=self.backend.using)

    def refresh(self) -> None:
        pass

    def reset(self) -> None:
        indexing.clear(self.index, using=self.backend.using)

    def add_item(self, obj: Any) -> None:
        self.add_items(type(obj), [obj])

    def add_items(self, model: type[models.Model], items: Any) -> None:
        indexing.update(self.index, list(items), using=self.backend.using)

    def delete_item(self, item: Any) -> None:
        indexing.delete(self.index, [str(item.pk)], using=self.backend.using)


class Rebuilt(SiftIndex):
    """After sift's own rebuild, the chunks ``update_index`` sends are
    already in."""

    def add_items(self, model: type[models.Model], items: Any) -> None:
        pass


class SiftRebuilder:
    """``update_index``: sift rebuilds the index itself, swapping the new
    documents in at once where the engine can."""

    def __init__(self, index: SiftIndex) -> None:
        self.index = index

    def start(self) -> SiftIndex:
        indexing.rebuild(self.index.index, using=self.index.backend.using)
        return Rebuilt(self.index.backend, self.index.index)

    def finish(self) -> None:
        pass


class SiftSearchBackend(BaseSearchBackend):
    results_class = SiftSearchResults
    rebuilder_class = SiftRebuilder
    catch_indexing_errors = True

    def __init__(self, params: dict[str, Any]) -> None:
        super().__init__(params)
        self.candidates = int(params.get("CANDIDATES", CANDIDATES))
        self.alias: str | None = params.get("USING") or None

    @property
    def using(self) -> list[str] | None:
        """For sift's indexing: the chosen backend, or the index's own."""
        return [self.alias] if self.alias else None

    def get_index_for_model(self, model: type[models.Model]) -> SiftIndex:
        index = indexes.index_for(model)
        if index is None:
            raise ValueError(f"{model._meta.label} isn't indexed.")
        return SiftIndex(self, index)

    def add(self, obj: Any) -> None:
        # With sift's change tracking on, sift already indexes the save.
        if tracking.indexing_mode() is tracking.IndexingMode.OFF:
            super().add(obj)

    def add_bulk(self, model: type[models.Model], obj_list: Any) -> None:
        if tracking.indexing_mode() is tracking.IndexingMode.OFF:
            super().add_bulk(model, obj_list)

    def delete(self, obj: Any) -> None:
        if tracking.indexing_mode() is tracking.IndexingMode.OFF:
            super().delete(obj)

    def _search(
        self,
        query_compiler_class: Any,
        query: Any,
        model_or_queryset: Any,
        **kwargs: Any,
    ) -> Any:
        queryset = (
            model_or_queryset
            if isinstance(model_or_queryset, models.QuerySet)
            else model_or_queryset._default_manager.all()
        )
        index = indexes.index_for(queryset.model)
        if index is None or query == "" or kwargs.get("fields") == []:
            return EmptySearchResults()
        plan = Plan(
            self,
            index,
            queryset,
            query,
            fields=kwargs.get("fields"),
            operator=kwargs.get("operator"),
            order_by_relevance=kwargs.get("order_by_relevance", True),
            autocomplete=query_compiler_class == "autocomplete",
        )
        results = self.results_class(self, None)
        results.query_compiler = plan
        results.model = queryset.model
        return results

    def search(
        self,
        query: Any,
        model_or_queryset: Any,
        fields: Any = None,
        operator: Any = None,
        order_by_relevance: bool = True,
    ) -> Any:
        return self._search(
            "search",
            query,
            model_or_queryset,
            fields=fields,
            operator=operator,
            order_by_relevance=order_by_relevance,
        )

    def autocomplete(
        self,
        query: Any,
        model_or_queryset: Any,
        fields: Any = None,
        operator: Any = None,
        order_by_relevance: bool = True,
    ) -> Any:
        return self._search(
            "autocomplete",
            query,
            model_or_queryset,
            fields=fields,
            operator=operator,
            order_by_relevance=order_by_relevance,
        )


SearchBackend = SiftSearchBackend
