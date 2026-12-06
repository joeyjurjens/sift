"""Object and nested fields: structured values inside a document.

    class Author(sift.Object):
        name = sift.KeywordField(filterable=True, facetable=True)
        bio = sift.TextField()

    class Variant(sift.Object):
        color = sift.KeywordField(filterable=True, facetable=True)
        size = sift.KeywordField(filterable=True)

    class ProductIndex(sift.Index):
        author = sift.ObjectField(Author)
        variants = sift.NestedField(Variant)

Each sub-field becomes a field of the index named by its path
(``author.name``, ``variants.color``), so filters, facets, sorting and text
search treat it like any other field, on every backend. A nested field's
sub-fields hold every element's values, like a ``ListField``: ``variants.color
== "red"`` finds documents with any red variant. To require several
conditions of the *same* element, use ``ProductIndex.variants.match(...)``.

On a document, ``doc.author`` is an ``Author`` and ``doc.variants`` a list of
``Variant``, with typed attributes.
"""

import copy
from collections.abc import Mapping, MutableMapping
from typing import Any, ClassVar, Literal, cast, overload

from sift.exceptions import ConfigurationError, FieldError
from sift.query.nodes import And, FieldNode, Node, Not, Or, Within
from sift.schema.fields import (
    Field,
    KeywordField,
    ListField,
    Numeric,
    Ordered,
    Record,
    Temporal,
)


class Object(Record):
    """The fields of a structured value; subclass it to declare them.

    On an index, ``ProductIndex.author`` is a copy of the class whose fields
    are the index's sub-fields (``ProductIndex.author.name``); on a document,
    an instance with the values.
    """

    _fields: ClassVar[dict[str, Field[Any]]] = {}
    _path: ClassVar[str] = ""
    _nested: ClassVar[bool] = False

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        fields: dict[str, Field[Any]] = {}
        for klass in reversed(cls.__mro__):
            for attr, value in vars(klass).items():
                if isinstance(value, Composite):
                    raise ConfigurationError(
                        f"{cls.__qualname__}.{attr}: objects can't contain "
                        "object or nested fields."
                    )
                if isinstance(value, Field):
                    fields[attr] = value
        cls._fields = fields

    def __init__(self, data: Mapping[str, Any]) -> None:
        self._data = dict(data)

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self._data!r}>"

    def __eq__(self, other: object) -> bool:
        return type(other) is type(self) and other._data == self._data

    def __hash__(self) -> int:
        return hash(tuple(sorted(map(repr, self._data.items()))))

    @classmethod
    def match(cls, condition: Node) -> Within:
        """Documents with one element matching all of ``condition``.

        ``ProductIndex.variants.match((ProductIndex.variants.color == "red")
        & (ProductIndex.variants.size == "M"))`` needs a variant that is both
        red and medium; the same conditions as two filters would also match
        a red small variant next to a blue medium one.
        """
        if not cls._nested:
            raise FieldError(
                f"match() needs a nested field; {cls._path or cls.__qualname__} isn't one."
            )
        prefix = f"{cls._path}."
        for node in condition.walk():
            if not isinstance(node, FieldNode | And | Or | Not):
                raise FieldError(
                    f"match() takes filters on {cls._path}'s fields, not {type(node).__qualname__}."
                )
            if isinstance(node, FieldNode) and not node.field.startswith(prefix):
                raise FieldError(
                    f"match() on {cls._path} can't filter {node.field!r}; "
                    f"use {cls._path}'s own fields."
                )
        return Within(cls._path, condition)


class Composite[O: Object]:
    """What object and nested fields share: a schema bound to one index.

    ``source`` is the attribute path of the value on the source object (the
    field name by default); each sub-field's own ``source`` is relative to
    it.
    """

    nested: ClassVar[bool] = False

    def __init__(
        self, schema: type[O], *, null: bool = False, source: str | None = None
    ) -> None:
        if not (isinstance(schema, type) and issubclass(schema, Object)):
            raise ConfigurationError(f"{schema!r} isn't a sift.Object subclass.")
        self.schema = schema
        self.null = null
        self.source = source
        self.bound: type[O] = schema
        self.leaves: dict[str, Field[Any]] = {}
        """The index's sub-fields (``author.name``), by attribute."""

    @property
    def fields(self) -> Mapping[str, Field[Any]]:
        """The object's own fields, by attribute: what each element holds,
        as declared on the ``Object``."""
        return self.schema._fields

    def __set_name__(self, owner: type, name: str) -> None:
        from sift.schema.index import Index

        if not issubclass(owner, Index) or hasattr(self, "name"):
            return
        if "." in name:
            raise ConfigurationError(f"Field names can't contain dots: {name!r}.")
        self.name = name
        attrs: dict[str, Any] = {"_path": name, "_nested": self.nested}
        for attr, field in self.schema._fields.items():
            leaf = self.leaf(field)
            leaf.name = f"{name}.{attr}"
            leaf.parent = self
            self.leaves[attr] = leaf
            attrs[attr] = leaf
        self.bound = cast(type[O], type(self.schema.__name__, (self.schema,), attrs))
        self.bound.__qualname__ = f"{owner.__qualname__}.{name}"

    def leaf(self, field: Field[Any]) -> Field[Any]:
        leaf = copy.copy(field)
        leaf.null = field.null or self.null
        return leaf

    def extract(self, obj: Any) -> Any:
        return _extract_path(self.source or self.name, obj)

    def fill(self, data: MutableMapping[str, Any], value: Any, label: str) -> None:
        """Set the sub-fields of a document being prepared from ``value``."""
        raise NotImplementedError

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {getattr(self, 'name', '?')}>"


class ObjectField[O: Object, V](Composite[O]):
    """One structured value; its sub-fields are indexed as ``<name>.<field>``.

    ``null=True`` allows a missing value, which leaves every sub-field empty.
    ``V`` is what documents hold: the object, or the object or ``None``.
    """

    @overload
    def __init__[T: Object](
        self: "ObjectField[T, T]",
        schema: type[T],
        *,
        null: Literal[False] = False,
        source: str | None = None,
    ) -> None: ...
    @overload
    def __init__[T: Object](
        self: "ObjectField[T, T | None]",
        schema: type[T],
        *,
        null: Literal[True],
        source: str | None = None,
    ) -> None: ...
    def __init__(
        self, schema: type[O], *, null: bool = False, source: str | None = None
    ) -> None:
        super().__init__(schema, null=null, source=source)

    @overload
    def __get__(self, instance: None, owner: type) -> type[O]: ...
    @overload
    def __get__(self, instance: object, owner: type) -> V: ...
    def __get__(self, instance: object, owner: type) -> type[O] | V | None:
        from sift.schema.index import Index

        if not isinstance(instance, Index):
            return self.bound
        data = instance._data
        if all(data.get(leaf.name) is None for leaf in self.leaves.values()):
            return None
        return cast(
            V,
            self.bound(
                {leaf.name: data.get(leaf.name) for leaf in self.leaves.values()}
            ),
        )

    def fill(self, data: MutableMapping[str, Any], value: Any, label: str) -> None:
        if value is None and not self.null:
            raise ValueError(
                f"{label}.{self.name} is None; declare the field with null=True "
                "or provide a value."
            )
        for attr, leaf in self.leaves.items():
            item = self.schema._fields[attr]
            raw = None if value is None else _extract(item, attr, value)
            normalized = item.normalize(raw)
            if normalized is None and not leaf.null:
                raise ValueError(
                    f"{label}.{leaf.name} is None; declare the field with null=True "
                    "or provide a value."
                )
            data[leaf.name] = normalized


SUMMARISED = frozenset({"integer", "float", "decimal", "date", "datetime"})
"""Sub-field types a nested field keeps the smallest and largest of."""


class NestedField[O: Object](Composite[O]):
    """A list of structured values, each kept whole for ``match()``.

    Sub-fields hold all elements' values (``variants.color`` is every
    variant's color), and the elements themselves are stored too, as
    ``<name>``: Elasticsearch and OpenSearch map them as ``nested``.
    """

    nested: ClassVar[bool] = True

    def __init__(self, schema: type[O], *, source: str | None = None) -> None:
        super().__init__(schema, null=False, source=source)
        self.stored = ElementsField(self)
        self.summaries: dict[str, Field[Any]] = {}
        """Per sortable number or date sub-field, its smallest and largest
        value per document: plain fields, ``<name>_<field>_min`` and
        ``_max``, so every engine sorts and filters by them."""

    def __set_name__(self, owner: type, name: str) -> None:
        from sift.schema.index import Index

        named = hasattr(self, "name")
        super().__set_name__(owner, name)
        self.stored.name = name
        if named or not issubclass(owner, Index):
            return
        for attr, field in self.schema._fields.items():
            if not field.sortable or field.type_name not in SUMMARISED:
                continue
            leaf = self.leaves[attr]
            found = {}
            for kind in ("min", "max"):
                summary = copy.copy(field)
                summary.null = True
                summary.filterable = True
                summary.sortable = True
                summary.facetable = False
                summary.searchable = False
                summary.name = f"{name}_{attr}_{kind}"
                # Filled from the elements, not read from the object.
                summary.summary_of = leaf
                found[kind] = summary
                self.summaries[summary.name] = summary
            cast(Any, leaf).summaries = found

    def leaf(self, field: Field[Any]) -> Field[Any]:
        inner = copy.copy(field)
        inner.null = True
        leaf = list_of(inner)(
            inner,
            searchable=field.searchable,
            filterable=field.filterable,
            facetable=field.facetable,
            description=field.description,
            options=field.options,
        )
        return leaf

    @overload
    def __get__(self, instance: None, owner: type) -> type[O]: ...
    @overload
    def __get__(self, instance: object, owner: type) -> list[O]: ...
    def __get__(self, instance: object, owner: type) -> type[O] | list[O]:
        from sift.schema.index import Index

        if not isinstance(instance, Index):
            return self.bound
        elements = instance._data.get(self.name) or []
        return [self.bound(self.element_data(element)) for element in elements]

    def element_data(self, element: Mapping[str, Any]) -> dict[str, Any]:
        return {leaf.name: element.get(attr) for attr, leaf in self.leaves.items()}

    def fill(self, data: MutableMapping[str, Any], value: Any, label: str) -> None:
        elements = []
        for item in value or ():
            element = {}
            for attr, field in self.schema._fields.items():
                element[attr] = field.normalize(_extract(field, attr, item))
                if element[attr] is None and not field.null:
                    raise ValueError(
                        f"{label}.{self.name}.{attr} is None in an element; declare "
                        "it with null=True or provide a value."
                    )
            elements.append(element)
        data[self.name] = elements
        self.derive(data)

    def derive(self, data: MutableMapping[str, Any]) -> None:
        """Fill the sub-fields from the stored elements."""
        elements = data.get(self.name) or []
        for attr, leaf in self.leaves.items():
            values: list[Any] = []
            for element in elements:
                value = element.get(attr)
                if isinstance(value, list):
                    values.extend(value)
                elif value is not None:
                    values.append(value)
            data[leaf.name] = values
            found = getattr(leaf, "summaries", None)
            if found:
                data[found["min"].name] = min(values) if values else None
                data[found["max"].name] = max(values) if values else None


class ElementsField(Field[list[dict[str, Any]]]):
    """A nested field's elements, as stored: not searched or filtered itself."""

    type_name = "nested"

    def __init__(self, parent: NestedField[Any]) -> None:
        super().__init__()
        self.parent = parent

    def normalize(self, value: Any) -> Any:
        return [] if value is None else list(value)

    def encode(self, value: Any) -> Any:
        fields = self.parent.schema._fields
        return [
            {attr: fields[attr].to_json(item.get(attr)) for attr in fields}
            for item in value
        ]

    def decode(self, value: Any) -> Any:
        fields = self.parent.schema._fields
        return [
            {attr: fields[attr].from_json(item.get(attr)) for attr in fields}
            for item in value
        ]

    def properties(self) -> dict[str, Field[Any]]:
        """Each sub-field of an element, by attribute: for nested mappings."""
        return dict(self.parent.schema._fields)


_LIST_CLASSES: dict[type[Field[Any]], type[ListField[Any]]] = {}


def list_of(inner: Field[Any]) -> type[ListField[Any]]:
    """A ``ListField`` class with the operators of ``inner``'s type, so
    ``variants.stock > 0`` and ``variants.sku.startswith(...)`` work."""
    kind = type(inner)
    if kind not in _LIST_CLASSES:
        extras: list[type] = [
            mixin for mixin in (Ordered, Numeric, Temporal) if issubclass(kind, mixin)
        ]
        namespace: dict[str, Any] = {}
        if issubclass(kind, KeywordField):
            namespace["startswith"] = KeywordField.startswith
        _LIST_CLASSES[kind] = type(
            f"ListOf{kind.__name__}", (ListField, *extras), namespace
        )
    return _LIST_CLASSES[kind]


def _extract(field: Field[Any], attr: str, obj: Any) -> Any:
    return _extract_path(field.source or attr, obj)


def _extract_path(path: str, obj: Any) -> Any:
    value = obj
    for part in path.split("."):
        value = (
            value.get(part)
            if isinstance(value, Mapping)
            else getattr(value, part, None)
        )
        if value is None:
            return None
    return value() if callable(value) else value


def is_leaf(field: Field[Any]) -> bool:
    return field.parent is not None and not isinstance(field, ElementsField)


def nested_parent(field: Field[Any]) -> "NestedField[Any] | None":
    """The nested field a sub-field belongs to, if any."""
    if isinstance(field, ElementsField) or not isinstance(field.parent, NestedField):
        return None
    return field.parent
