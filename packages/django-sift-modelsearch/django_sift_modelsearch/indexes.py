"""The sift index that serves a model's modelsearch searches.

A sift index registered for the model wins: the project's own definition,
with whatever sift offers (one built on ``ModelSearchIndex`` over a plain
``ModelIndex``; the system checks report a tie). Otherwise one is made
from what the model already tells modelsearch, its ``search_fields``, so
a project switching to sift rewrites nothing:

- ``SearchField(name, boost=)`` becomes searchable text with that boost,
  ``AutocompleteField(name)`` text found as you type (the same field when
  both name it, with the highest boost);
- ``FilterField(name)`` a field filtered and sorted on, typed after the
  model field (numbers, dates, yes/no, else keywords); one also searched
  as text gets a keyword variant, ``<name>_filter``;
- ``RelatedFields(name, [...])`` its sub-fields over the related objects,
  ``<name>_<sub>`` with their boosts (and ``<name>_<sub>_filter`` for one
  both searched and filtered, as tags often are); a ``RelatedFields``
  inside it gives ``<name>_<inner>_<sub>``.

Like modelsearch, a model and every indexed model inheriting from it share
one index (a Wagtail site's pages are one index), each document holding
its own type's fields and the types it is (``sift_types``), so a search of
a subclass finds only its own. Values are read the way modelsearch reads
them (``get_value()``: ``get_searchable_content()``, tags), from the
object's most specific instance (``get_indexed_instance()``).

Integrations add what's theirs: ``hide_from_forms()`` keeps their
bookkeeping fields (Wagtail's page tree) out of generated search pages.

``manage.py sift_modelsearch_export`` prints the made index as code, for a
project that wants to own it.
"""

import functools
from collections.abc import Callable, Iterable, Sequence
from typing import Any, cast

from django.apps import apps
from django.core.exceptions import FieldDoesNotExist
from django.db import models

from asgiref.sync import sync_to_async
from modelsearch import index as ms

from django_sift.indexes import ModelIndex
from django_sift_modelsearch import filters
from python_sift.query.nodes import AnyOf
from python_sift.registry import registry
from python_sift.schema import fields as sift_fields

TYPES = "sift_types"
"""The field holding the model types a document is, as ``app_label.model``."""

NUMBERS = {
    "AutoField",
    "BigAutoField",
    "SmallAutoField",
    "IntegerField",
    "BigIntegerField",
    "SmallIntegerField",
    "PositiveIntegerField",
    "PositiveBigIntegerField",
    "PositiveSmallIntegerField",
}
ORDERED = {"null": True, "filterable": True, "sortable": True}
TYPED: dict[str, tuple[str, dict[str, Any]]] = {
    **dict.fromkeys(NUMBERS, ("IntegerField", ORDERED)),
    "FloatField": ("FloatField", ORDERED),
    "DecimalField": ("DecimalField", ORDERED),
    "BooleanField": (
        "BooleanField",
        {"null": True, "filterable": True, "facetable": True},
    ),
    "DateField": ("DateField", ORDERED),
    "DateTimeField": ("DateTimeField", ORDERED),
}
"""Filter fields by the model field's type: sift's field and its options;
the rest are keywords."""
KEYWORD = ("KeywordField", {**ORDERED, "facetable": True})
_hidden: set[str] = set()


def hide_from_forms(*names: str) -> None:
    """Keep fields of these names out of the search pages made for these
    indexes (searches still filter on them): an integration's bookkeeping,
    such as Wagtail's page tree and translation keys."""
    _hidden.update(names)


def root_of(model: type[models.Model]) -> type[models.Model]:
    """The topmost indexed concrete model ``model`` inherits from: the one
    whose index holds them all (Wagtail's ``Page`` for every page type)."""
    found = model._meta.concrete_model or model
    while True:
        indexed: Any = found
        parent = indexed.indexed_get_parent() if issubclass(found, ms.Indexed) else None
        if parent is None or parent._meta.abstract:
            return found
        found = parent


def is_indexed(model: type[models.Model]) -> bool:
    return bool(ms.class_is_indexed(model))


def family(root: type[models.Model]) -> list[type[models.Model]]:
    """``root`` and the concrete indexed models inheriting from it."""
    return [
        model
        for model in apps.get_models()
        if issubclass(model, root) and not model._meta.abstract and is_indexed(model)
    ]


def registered_indexes(model: type[models.Model]) -> list[type[ModelIndex]]:
    """The sift indexes the project registered for ``model`` itself, best
    first: for a model modelsearch indexes, those built on
    ``ModelSearchIndex``, which index and load its subclasses as
    modelsearch does. The system checks report a tie."""
    found = [
        index
        for index in registry
        if isinstance(index, type)
        and issubclass(index, ModelIndex)
        and not getattr(index, "generated_from_search_fields", False)
        and index.options().model is model
    ]
    if is_indexed(model):
        found.sort(key=lambda index: not issubclass(index, ModelSearchIndex))
    return found


def registered_for(model: type[models.Model]) -> type[ModelIndex] | None:
    """The sift index the project registered for ``model`` itself, if any."""
    found = registered_indexes(model)
    return found[0] if found else None


_made: dict[type[models.Model], "type[MadeIndex]"] = {}


def index_for(model: type[models.Model]) -> type[ModelIndex] | None:
    """The sift index serving searches of ``model``: the project's for the
    model, else the project's for its root, else one made from the
    ``search_fields`` of the root and its family (registered, so sift's
    console and commands see it). None when the model isn't indexed at all."""
    own = registered_for(model)
    if own is not None:
        return own
    if not is_indexed(model):
        return None
    root = root_of(model)
    own = registered_for(root)
    if own is not None:
        return own
    if root not in _made:
        made = generate(root)
        registry.register(made)
        _made[root] = made
    return _made[root]


def queryset_field(index: type[ModelIndex], target: Any) -> str:
    """The index field the backend filters a queryset's condition on the
    model field ``target`` with: a filterable field reading it (same name,
    its ``source``, or a searched field's keyword copy ``<name>_filter``,
    as made indexes name it); the primary key by document id.
    ``Untranslatable`` otherwise. Any model index, made or a project's."""
    spec = getattr(index, "spec", None)
    if spec is not None:
        for name in (target.name, target.attname):
            if name in spec.filters:
                return spec.filters[name]
    declared = index.get_fields()
    copy = f"{target.name}_filter"
    if copy in declared and declared[copy].filterable:
        return copy
    names = {target.name, target.attname}
    for name, field in declared.items():
        if (field.source or name) in names and field.filterable:
            return name
    if target.primary_key:
        return filters.PK
    raise filters.Untranslatable(
        f"{target.name} isn't filterable in {index._meta.name}"
    )


def queryset_types(
    index: type[ModelIndex], model: type[models.Model]
) -> tuple[Any, ...]:
    """A subclass's own documents, by the types each holds (``sift_types``);
    ``Untranslatable`` when the index can't tell them apart."""
    if model is index.get_model():
        return ()
    if TYPES not in index.get_fields():
        raise filters.Untranslatable(
            f"{index._meta.name} can't tell {model._meta.label} from other types"
        )
    return (AnyOf(TYPES, (model._meta.label_lower,)),)


def index_of(model: type[models.Model]) -> Any:
    """``index_for(model)``, for code that uses the index: raises
    ``LookupError`` for a model with neither a sift index nor
    ``search_fields``. Typed ``Any``: its fields are made at runtime from
    ``search_fields`` (``PageIndex.featured``), so type checkers can't know
    them; for typed ones, own the index (``sift_modelsearch_export``)."""
    found = index_for(model)
    if found is None:
        raise LookupError(
            f"{model._meta.label} has no sift index: register one, or give it "
            "search_fields"
        )
    return found


def _join(value: Any) -> Any:
    """Text as modelsearch gives it (StreamField: a list of strings) as one text."""
    if isinstance(value, list | tuple):
        return " ".join(str(item) for item in value if item not in (None, ""))
    return value


class Searched:
    """The ``SearchField`` and ``AutocompleteField`` entries of one name: one
    sift text field for them all, with the highest boost among them."""

    def __init__(self, entry: ms.SearchField | ms.AutocompleteField) -> None:
        self.entry = entry
        """The entry that reads the value, a ``SearchField`` when there is one."""
        self.boost: float | None = None
        self.autocomplete = False

    def add(self, entry: ms.SearchField | ms.AutocompleteField) -> None:
        if isinstance(entry, ms.SearchField):
            self.entry = entry
            if entry.boost:
                self.boost = max(self.boost or 0, entry.boost)
        else:
            self.autocomplete = True

    def options(self) -> dict[str, Any]:
        options: dict[str, Any] = {"null": True, "searchable": True}
        if self.boost:
            options["boost"] = self.boost
        if self.autocomplete:
            options["autocomplete"] = True
        return options


class Spec:
    """What the index is made of, worked out from ``search_fields``: the
    fields to declare, how each reads its value, and how modelsearch's
    names (``fields=`` and queryset filters) map to them."""

    def __init__(self, root: type[models.Model]) -> None:
        self.root = root
        self.fields: dict[str, sift_fields.Field[Any]] = {}
        self.declared: dict[str, str] = {}
        """Each field as code, for ``sift_modelsearch_export``."""
        self.readers: dict[str, Callable[[Any], Any]] = {}
        self.text: dict[str, str] = {}
        """``SearchField``/``AutocompleteField`` name → sift text field."""
        self.filters: dict[str, str] = {}
        """``FilterField`` name and attname → sift field."""
        self.internal: set[str] = {TYPES}
        """Fields kept out of generated forms: ids, relations, bookkeeping."""
        searched: dict[str, Searched] = {}
        filtered: dict[str, tuple[type[models.Model], ms.FilterField]] = {}
        related: dict[str, ms.RelatedFields] = {}
        for model in family(root):
            for entry in cast(Any, model).get_search_fields():
                name = entry.field_name
                if isinstance(entry, ms.RelatedFields):
                    related.setdefault(name, entry)
                elif isinstance(entry, ms.FilterField):
                    filtered.setdefault(name, (model, entry))
                elif isinstance(entry, ms.SearchField | ms.AutocompleteField):
                    searched.setdefault(name, Searched(entry)).add(entry)
        for name, found in searched.items():
            self._declare(name, "TextField", found.options())
            self.readers[name] = lambda obj, entry=found.entry: _join(
                entry.get_value(obj)
            )
            self.text[name] = name
        for name, (model, entry) in filtered.items():
            internal = entry.get_type(model)
            target = f"{name}_filter" if name in searched else name
            self._declare(target, *TYPED.get(internal, KEYWORD))
            if target != name or _is_reference(model, name):
                self.internal.add(target)
            self.readers[target] = lambda obj, entry=entry: filters.plain_value(
                entry.get_value(obj), strict=False
            )
            self.filters[name] = target
            self.filters[entry.get_attname(model)] = target
        for entry in related.values():
            self._related((entry,))
        self._declare(TYPES, "ListField", {"filterable": True})
        self.readers[TYPES] = lambda obj: types_of(obj, root)

    def _related(self, path: tuple[ms.RelatedFields, ...]) -> None:
        """The sub-fields of the last ``RelatedFields`` in ``path``, read over
        the objects ``path`` leads to: ``<name>_<sub>``, and deeper for one
        inside it (``<name>_<inner>_<sub>``)."""
        names = [entry.field_name for entry in path]
        searched: dict[str, Searched] = {}
        for sub in path[-1].fields:
            if isinstance(sub, ms.SearchField | ms.AutocompleteField):
                searched.setdefault(sub.field_name, Searched(sub)).add(sub)
        for name, found in searched.items():
            target = "_".join((*names, name))
            self._declare(target, "TextField", found.options())
            self.text["__".join((*names, name))] = target
            self.readers[target] = lambda obj, sub=found.entry: (
                _join([_join(value) for value in _related_values(path, sub, obj)])
                or None
            )
        for sub in path[-1].fields:
            if isinstance(sub, ms.RelatedFields):
                self._related((*path, sub))
            elif isinstance(sub, ms.FilterField):
                target = "_".join((*names, sub.field_name))
                # Also searched (tags, an author's name): a keyword copy, as
                # for the model's own fields.
                if sub.field_name in searched:
                    target = f"{target}_filter"
                self._declare(
                    target, "ListField", {"filterable": True, "facetable": True}
                )
                self.readers[target] = lambda obj, sub=sub: [
                    str(filters.plain_value(value, strict=False))
                    for value in _related_values(path, sub, obj)
                    if value not in (None, "")
                ]

    def _declare(self, name: str, kind: str, options: dict[str, Any]) -> None:
        """Declare a field, keeping it as code too."""
        cls = getattr(sift_fields, kind)
        if kind == "ListField":
            self.fields[name] = cls(sift_fields.KeywordField(), **options)
            inner = "sift.KeywordField(), "
        else:
            self.fields[name] = cls(**options)
            inner = ""
        args = ", ".join(f"{key}={value!r}" for key, value in options.items())
        self.declared[name] = f"sift.{kind}({inner}{args})"


def _is_reference(model: type[models.Model], name: str) -> bool:
    """A primary key or a relation: an id, not a value to filter by in a form."""
    try:
        field = model._meta.get_field(name)
    except Exception:  # noqa: BLE001 - a method or property: a value
        return False
    return bool(field.is_relation or getattr(field, "primary_key", False))


def _related_values(
    path: tuple[ms.RelatedFields, ...], sub: Any, obj: Any
) -> list[Any]:
    """``sub``'s values on the objects ``path`` leads to from ``obj``."""
    items: list[Any] = [obj]
    for entry in path:
        found: list[Any] = []
        for item in items:
            try:
                value = entry.get_value(item)
            except FieldDoesNotExist:
                # Another type sharing the index (a Wagtail page type without
                # this relation): nothing to read, as for its other fields.
                continue
            if value is not None:
                found.extend(value.all() if hasattr(value, "all") else [value])
        items = found
    return [sub.get_value(item) for item in items]


def types_of(obj: Any, root: type[models.Model]) -> list[str]:
    """The model types ``obj`` is, from its own up to ``root``."""
    return [
        cls._meta.label_lower
        for cls in type(obj).__mro__
        if isinstance(cls, type)
        and issubclass(cls, root)
        and issubclass(cls, models.Model)
        and not cls._meta.abstract
    ]


class ModelSearchIndex(ModelIndex, abstract=True):
    """A sift index fed by a modelsearch model and the models inheriting
    from it, as modelsearch indexes them: each object as its most specific
    type (a ``BlogPage``, not its ``Page``), both when indexing and when
    loading hits, and no language filter of sift's (modelsearch's callers
    filter by language through the queryset; Wagtail's admin searches every
    locale). Base for the indexes made from ``search_fields``, and for the
    ones a project owns (``sift_modelsearch_export`` prints them on it)::

        @sift.register
        class PageIndex(ModelSearchIndex):
            title = sift.TextField(searchable=True, autocomplete=True)
            ...

            class Meta:
                model = Page
    """

    @classmethod
    def root(cls) -> type[models.Model]:
        return cls.get_model()

    @classmethod
    def get_documents(cls) -> Iterable[Any]:
        # Each model's own objects: get_indexed_objects() may be only the
        # rows of exactly that type (Wagtail's pages), so each lists its own.
        # Under plain multi-table inheritance a parent's rows include its
        # children's: deepest models go first, and rows they gave are skipped
        # later, so each document comes once, as its most specific type.
        models_first = sorted(
            family(cls.root()) or [cls.root()],
            key=lambda model: len(model.__mro__),
            reverse=True,
        )
        given: set[Any] = set()
        for model in models_first:
            source = cast(Any, model)
            objects = (
                source.get_indexed_objects()
                if hasattr(source, "get_indexed_objects")
                else source._default_manager.all()
            )
            # Only rows a parent will list again need remembering.
            listed_again = any(
                other is not model and issubclass(model, other)
                for other in models_first
            )
            for obj in objects.iterator(chunk_size=500):
                if obj.pk in given:
                    continue
                specific = specific_of(obj)
                if specific is None:
                    continue
                if listed_again:
                    given.add(obj.pk)
                yield specific

    @classmethod
    def prepare_many(cls, objs: Iterable[Any], *, embed: bool = True) -> Any:
        found = [specific for obj in objs if (specific := specific_of(obj)) is not None]
        return super().prepare_many(most_specific(found, cls.root()), embed=embed)

    @classmethod
    def load_objects(cls, ids: Sequence[str]) -> list[Any]:
        """Hits as their most specific instances, in the hits' order: with
        the queryset's ``specific()`` where it has one (Wagtail's pages),
        else a query per subclass."""
        queryset: Any = cls.get_queryset()
        if callable(getattr(queryset, "specific", None)):
            queryset = queryset.specific()
        by_pk = {str(pk): obj for pk, obj in queryset.in_bulk(list(ids)).items()}
        found = [by_pk[doc_id] for doc_id in ids if doc_id in by_pk]
        return most_specific(found, cls.root())

    @classmethod
    async def aload_objects(cls, ids: Sequence[str]) -> list[Any]:
        return await sync_to_async(cls.load_objects)(ids)

    @classmethod
    def public_fields(cls) -> dict[str, Any]:
        """What generated search pages offer: not the types field, nor an
        integration's bookkeeping (``hide_from_forms``), which searches
        still filter on."""
        return {
            name: declared
            for name, declared in super().public_fields().items()
            # Read now, so an integration may hide names after start-up.
            if name != TYPES and name not in _hidden
        }

    @classmethod
    def translated_class(cls) -> type | None:
        return None


class MadeIndex(ModelSearchIndex, abstract=True):
    """An index made from ``search_fields``; ``generate()`` makes one per
    root model."""

    generated_from_search_fields = True
    spec: Spec

    @classmethod
    def public_fields(cls) -> dict[str, Any]:
        """Also not ids or relations: made fields the project didn't choose."""
        return {
            name: declared
            for name, declared in super().public_fields().items()
            if name not in cls.spec.internal
        }


def generate(root: type[models.Model]) -> type[MadeIndex]:
    """A sift index for ``root`` and its family, from their ``search_fields``."""
    spec = spec_for(root)
    attrs: dict[str, Any] = {
        "__module__": __name__,
        "__doc__": f"Made from {root._meta.label}'s search_fields (django_sift_modelsearch).",
        "Meta": type("Meta", (), {"model": root}),
        "spec": spec,
        **spec.fields,
    }
    for name, reader in spec.readers.items():
        attrs[f"prepare_{name}"] = lambda self, obj, reader=reader: reader(obj)
    made = type(f"{root.__name__}SearchIndex", (MadeIndex,), attrs)
    # Findable by name in this module, so results holding it (and its
    # documents) can be pickled into a results cache; per app, since two
    # apps' models may share a name.
    made.__qualname__ = f"{root._meta.app_label}_{made.__name__}"
    globals()[made.__qualname__] = made
    return made


def most_specific(objs: list[Any], root: type[models.Model]) -> list[Any]:
    """``objs`` as their most specific types: an object loaded as ``root``
    (sift's change tracking reloads through the root's queryset) whose row
    is a subclass's becomes that subclass's instance, as indexing it should.
    One query per subclass for the whole batch."""
    deeper = sorted(
        (model for model in family(root) if model is not root),
        key=lambda model: len(model.__mro__),
        reverse=True,
    )
    pending = {
        obj.pk: position
        for position, obj in enumerate(objs)
        if any(
            issubclass(model, type(obj)) and model is not type(obj) for model in deeper
        )
    }
    result = list(objs)
    for model in deeper:
        if not pending:
            break
        wanted = [
            pk
            for pk, position in pending.items()
            if issubclass(model, type(objs[position]))
        ]
        for pk, specific in model._base_manager.in_bulk(wanted).items():
            result[pending.pop(pk)] = specific
    return result


def specific_of(obj: Any) -> Any:
    """The instance to index: modelsearch's most specific one (a Wagtail
    page as its page type), or None when it shouldn't be (anymore)."""
    if isinstance(obj, ms.Indexed):
        return ms.get_indexed_instance(obj, check_exists=False)
    return obj


def read_search_field(root: type[models.Model], name: str, obj: Any) -> Any:
    """The value a made index stores in ``name`` for ``obj``, as modelsearch
    reads it: for exported indexes (``sift_modelsearch_export``)."""
    return spec_for(root).readers[name](obj)


@functools.cache
def spec_for(root: type[models.Model]) -> Spec:
    """``root``'s spec, worked out once: models don't change while running."""
    return Spec(root)
