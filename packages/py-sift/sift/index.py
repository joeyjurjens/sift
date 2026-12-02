import asyncio
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, Self

from sift.exceptions import ConfigurationError, FieldError
from sift.fields import Field, TextField
from sift.query.nodes import FieldBoost

if TYPE_CHECKING:
    from sift.query.nodes import Node
    from sift.query.search import Search


@dataclass(frozen=True)
class Document:
    """A prepared document as backends see it: an id and plain field values."""

    id: str
    data: Mapping[str, Any]


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, list | tuple):
        return " ".join(str(item) for item in value if item is not None)
    return str(value)


class IndexOptions:
    """Index-level settings from the inner ``Meta`` class.

    Kept off the class namespace so field names like ``name`` stay free.
    """

    def __init__(
        self,
        index: type["Index"],
        meta: type | None,
        parent: "IndexOptions | None",
        *,
        abstract: bool = False,
    ) -> None:
        """
        Concrete parents pass their settings down, so subclassing a
        third-party index and registering it with ``registry.replace()``
        keeps the same name. ``abstract`` is never inherited.
        """
        inherited = parent if parent is not None and not parent.abstract else None
        self.abstract = abstract
        self.name: str = (
            getattr(meta, "name", "")
            or index.default_name()
            or (inherited.name if inherited else "")
        )
        self.description: str = getattr(meta, "description", "") or (
            inherited.description if inherited else ""
        )
        self.backends: tuple[str, ...] = tuple(
            getattr(meta, "backends", None)
            or (inherited.backends if inherited else ("default",))
        )
        if not self.abstract and not self.name:
            raise ConfigurationError(f"{index.__qualname__} needs Meta.name.")


class Index:
    """Declares what gets indexed and how, independent of any backend.

    The class describes the schema; an instance is one document, with field
    values available as typed attributes. ``prepare_<field>(self, obj)``
    methods run on the document being built, so they can read fields that
    were prepared before them.
    """

    options_class: ClassVar[type[IndexOptions]] = IndexOptions
    _meta: ClassVar[IndexOptions]
    _fields: ClassVar[dict[str, Field[Any]]]

    def __init_subclass__(cls, *, abstract: bool = False, **kwargs: Any) -> None:
        """``class Base(Index, abstract=True)`` declares a reusable, unregistrable base."""
        super().__init_subclass__(**kwargs)
        fields: dict[str, Field[Any]] = {}
        for klass in reversed(cls.__mro__):
            for attr, value in vars(klass).items():
                if isinstance(value, Field):
                    fields[attr] = value
        cls._fields = fields
        parent = next(
            (
                base.__dict__["_meta"]
                for base in cls.__mro__[1:]
                if "_meta" in base.__dict__
            ),
            None,
        )
        cls._meta = cls.options_class(
            cls, cls.__dict__.get("Meta"), parent, abstract=abstract
        )

    def __init__(self, data: Mapping[str, Any] | None = None, *, id: str = "") -> None:
        self._data: dict[str, Any] = dict(data or {})
        self._id = id

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self._id!r}>"

    @classmethod
    def default_name(cls) -> str:
        return ""

    @classmethod
    def get_fields(cls) -> Mapping[str, Field[Any]]:
        return cls._fields

    @classmethod
    def get_field(cls, name: str) -> Field[Any]:
        try:
            return cls._fields[name]
        except KeyError:
            raise FieldError(
                f"{cls._meta.name or cls.__qualname__} has no field {name!r}. "
                f"Fields: {', '.join(cls._fields) or 'none'}."
            ) from None

    @classmethod
    def searchable_fields(cls) -> tuple[FieldBoost, ...]:
        return tuple(
            FieldBoost(name, field.boost if isinstance(field, TextField) else 1.0)
            for name, field in cls._fields.items()
            if field.searchable
        )

    @classmethod
    def autocomplete_fields(cls) -> tuple[FieldBoost, ...]:
        """Fields ``Autocomplete`` uses by default: those declared ``autocomplete=True``."""
        marked = tuple(
            FieldBoost(name, field.boost)
            for name, field in cls._fields.items()
            if isinstance(field, TextField) and field.autocomplete
        )
        return marked or cls.searchable_fields()

    @classmethod
    def search(
        cls,
        query: "str | Node | None" = None,
        *,
        fields: Sequence[Field[Any] | FieldBoost] | None = None,
    ) -> "Search[Self]":
        """Start a search, optionally with text.

        ``fields`` limits and weights which fields text is matched against,
        e.g. ``[ArticleIndex.title.boosted(3), ArticleIndex.body]``; by
        default all searchable fields with their declared boosts are used.
        """
        from sift.query.search import Search

        return Search(cls).query(query, fields=fields)

    @classmethod
    def restrict(cls, search: "Search[Self]", request: Any) -> "Search[Self]":
        """Limit what one request may find; every request-driven search goes through it.

        Override to keep documents from users who mustn't see them, e.g.
        ``return search.filter(ArticleIndex.published == True)`` unless
        ``request.user.is_staff``. ``request`` is whatever the integration
        has: Django's ``HttpRequest``, Starlette's ``Request``, or ``None``.
        django-sift's views, autocomplete, DRF view and filters, and
        ``SearchParams``, all apply it, so one override covers every entry
        point. The admin sandbox doesn't.
        """
        return search

    @classmethod
    def search_for(cls, request: Any) -> "Search[Self]":
        """``search()``, limited to what ``request`` may find (see ``restrict``)."""
        return cls.restrict(cls.search(), request)

    @classmethod
    def get_documents(cls) -> Iterable[Any]:
        """Source objects to index on a full rebuild."""
        raise NotImplementedError(f"{cls.__qualname__} must implement get_documents().")

    @classmethod
    def get_document_id(cls, obj: Any) -> str:
        value = obj.get("id") if isinstance(obj, Mapping) else getattr(obj, "id", None)
        if value is None:
            raise NotImplementedError(
                f"{cls.__qualname__} can't find an id on {obj!r}; override get_document_id()."
            )
        return str(value)

    @classmethod
    def prepare(cls, obj: Any) -> Document:
        """Build the document to index for a source object."""
        return cls.prepare_many([obj])[0]

    @classmethod
    def prepare_many(cls, objs: Iterable[Any]) -> list[Document]:
        """Build documents for several objects; embedders run once per batch."""
        docs = [cls._prepare_one(obj) for obj in objs]
        for name, field in cls._fields.items():
            embedder = getattr(field, "embedder", None)
            if embedder is None:
                continue
            pending = [doc for doc in docs if isinstance(doc.data.get(name), str)]
            if not pending:
                continue
            vectors = embedder.embed([doc.data[name] for doc in pending])
            for doc, vector in zip(pending, vectors, strict=True):
                doc.data[name] = field.normalize(vector)  # ty: ignore[invalid-assignment]
        return docs

    @classmethod
    def _prepare_one(cls, obj: Any) -> Document:
        doc = cls(id=cls.get_document_id(obj))
        for name, field in cls._fields.items():
            hook = getattr(doc, f"prepare_{name}", None)
            embed_from = getattr(field, "embed_from", ())
            if hook is None and embed_from:
                continue  # needs the other fields; filled in below
            value = field.normalize(hook(obj) if hook else field.extract(obj))
            if value is None and not field.null:
                raise ValueError(
                    f"{cls._meta.name}.{name} is None for document {doc._id!r}; "
                    "declare the field with null=True or provide a value."
                )
            doc._data[name] = value
        for name, field in cls._fields.items():
            embed_from = getattr(field, "embed_from", ())
            if embed_from and name not in doc._data:
                text = "\n".join(
                    _as_text(doc._data.get(source)) for source in embed_from
                ).strip()
                doc._data[name] = text or None
        return Document(doc._id, doc._data)

    @classmethod
    def to_json(cls, data: Mapping[str, Any]) -> dict[str, Any]:
        """Document data in JSON-compatible form, for JSON-storing backends."""
        return {
            name: field.to_json(data.get(name)) for name, field in cls._fields.items()
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> dict[str, Any]:
        return {
            name: field.from_json(data.get(name)) for name, field in cls._fields.items()
        }

    @classmethod
    def from_document(cls, document: Document) -> Self:
        """The typed document for search hits; used by backends."""
        return cls(document.data, id=document.id)

    @classmethod
    async def aload_objects(cls, ids: Sequence[str]) -> list[Any]:
        """Async ``load_objects``; runs it in a thread unless overridden."""
        return await asyncio.to_thread(cls.load_objects, ids)

    @classmethod
    def load_objects(cls, ids: Sequence[str]) -> list[Any]:
        """Source objects for ``ids``, in that order, skipping missing ones."""
        raise NotImplementedError(
            f"{cls.__qualname__} has no source objects to load; use hit.doc instead."
        )
