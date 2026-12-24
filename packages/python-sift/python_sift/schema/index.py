import asyncio
import copy
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, Self, cast

from python_sift import configuration
from python_sift.exceptions import ConfigurationError, FieldError
from python_sift.query import profiles
from python_sift.query.nodes import FieldBoost
from python_sift.query.profiles import Profile
from python_sift.query.typos import Typos
from python_sift.schema import dimensions, embedders, translations
from python_sift.schema.attributes import Attributes
from python_sift.schema.fields import (
    Field,
    Record,
    TextField,
    check_value,
)
from python_sift.schema.objects import Composite, NestedField, is_leaf
from python_sift.schema.partitions import Partitions
from python_sift.schema.variants import check_variants

if TYPE_CHECKING:
    from python_sift.query.nodes import Node
    from python_sift.query.search import Search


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


class _PartitionLookup:
    """An index's partitions as attributes, ``Index._partitioned.nl``: how
    pickle finds a partition's class again (its qualified name leads here),
    in another process too, so results and documents of a partition can be
    cached and sent."""

    def __get__(self, instance: object, owner: type["Index"]) -> "_Partitions":
        return _Partitions(owner)


class _Partitions:
    def __init__(self, base: type["Index"]) -> None:
        self.base = base

    def __getattr__(self, value: str) -> type["Index"]:
        try:
            return self.base.in_partition(value)
        except ConfigurationError as exc:
            raise AttributeError(value) from exc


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
        self._partitions: Partitions | None = getattr(meta, "partitions", None) or (
            inherited._partitions if inherited else None
        )
        self.translations: translations.Translations | None = (
            getattr(meta, "translations", None)
            if hasattr(meta, "translations")
            else (inherited.translations if inherited else translations.Translations())
        )
        """How languages are stored (``python_sift.schema.translations``); ``None``: not at all."""
        self.typos: Typos | None = getattr(meta, "typos", None) or (
            inherited.typos if inherited else None
        )
        """Which typos searches that forgive them let through (``python_sift.query.typos``)."""
        self.partitioned = True
        """Whether ``partitions`` applies: a partition's own index isn't partitioned."""
        if not self.abstract and not self.name:
            raise ConfigurationError(f"{index.__qualname__} needs Meta.name.")

    @property
    def partitions(self) -> Partitions | None:
        """Stored as an index per value (``python_sift.schema.partitions``): declared, or
        an index per language (``Meta.translations``)."""
        if not self.partitioned:
            return None
        if self._partitions is not None:
            return self._partitions
        if self.translations is not None and self.translations.strategy == "partitions":
            languages = self.translations.languages
            if languages is None:
                current = translations.source()
                languages = tuple(current.languages()) if current is not None else ()
            if not languages:
                raise ConfigurationError(
                    f"{self.name} stores an index per language, but has no "
                    "languages: register a translation source or give "
                    "Translations(languages=...)."
                )
            return Partitions(tuple(languages), language=True)
        return None


class _Expanded:
    """An index's stored or translated fields, worked out on first use."""

    def __init__(self, part: int) -> None:
        self.part = part

    def __get__(self, instance: object, owner: type) -> dict[str, Field[Any]]:
        return owner._expanded()[self.part]  # ty: ignore[missing-attribute]


class Index(Record):
    """Declares what gets indexed and how, independent of any backend.

    The class describes the schema; an instance is one document, with field
    values available as typed attributes. ``prepare_<field>(self, obj)``
    methods run on the document being built, so they can read fields that
    were prepared before them.
    """

    options_class: ClassVar[type[IndexOptions]] = IndexOptions
    _meta: ClassVar[IndexOptions]
    _declared_fields: ClassVar[dict[str, Field[Any]]]
    """The fields as the code declares them."""
    _objects: ClassVar[dict[str, Composite[Any]]]
    _attributes: ClassVar[dict[str, Attributes]]
    _profiles: ClassVar[dict[str, Profile]]
    _fields = _Expanded(0)
    """The fields stored: the declared ones, translated ones a field per
    language (``python_sift.schema.translations``), worked out when first used."""
    _translated = _Expanded(1)
    """Translated fields by their own name (``python_sift.schema.translations``)."""
    partition: ClassVar[str | None] = None
    """For one partition of a partitioned index (``python_sift.schema.partitions``): its value."""
    _partition_of: ClassVar["type[Index] | None"] = None
    _partitioned: ClassVar[_PartitionLookup] = _PartitionLookup()
    _partition_indexes: ClassVar[dict[str, "type[Index]"]]

    def __init_subclass__(cls, *, abstract: bool = False, **kwargs: Any) -> None:
        """``class Base(Index, abstract=True)`` declares a reusable, unregistrable base."""
        super().__init_subclass__(**kwargs)
        fields: dict[str, Field[Any]] = {}
        objects: dict[str, Composite[Any]] = {}
        attributes: dict[str, Attributes] = {}
        profiles: dict[str, Profile] = {}
        for klass in reversed(cls.__mro__):
            for attr, value in vars(klass).items():
                if isinstance(value, Profile):
                    if hasattr(Index, attr):
                        raise ConfigurationError(
                            f"{cls.__qualname__}.{attr}: a profile can't be named "
                            f"like Index's own {attr!r}; call it something else."
                        )
                    profiles[attr] = value
                elif isinstance(value, Attributes):
                    attributes[attr] = value
                elif isinstance(value, Field):
                    fields[attr] = value
                elif isinstance(value, Composite):
                    objects[attr] = value
                    if isinstance(value, NestedField):
                        fields[attr] = value.stored
                    for leaf in value.leaves.values():
                        fields[leaf.name] = leaf
                    if isinstance(value, NestedField):
                        fields.update(value.summaries)
        check_variants(cls.__qualname__, fields)
        for profile in profiles.values():
            # Profiles name translated fields by their own name.
            profile.check(cls.__qualname__, fields)
        cls._profiles = profiles
        cls._declared_fields = fields
        cls._objects = objects
        cls._attributes = attributes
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

    def __getattr__(self, name: str) -> Any:
        # Fields configuration adds have no class attribute; their values
        # are reached by name all the same: hit.doc.color.
        if not name.startswith("_") and name in type(self).get_fields():
            return self._data.get(name)
        raise AttributeError(f"{type(self).__name__} has no field {name!r}.")

    @classmethod
    def default_name(cls) -> str:
        return ""

    @classmethod
    def get_fields(cls) -> Mapping[str, Field[Any]]:
        """The effective fields: the code's, with configuration applied (flags,
        boosts, languages) and the fields configuration adds; see
        ``python_sift.configuration``."""
        return configuration.effective_fields(cls)

    @classmethod
    def get_field(cls, name: str) -> Field[Any]:
        """A field by name; a translated field's own name gives it as
        declared, which searches read in their language."""
        fields = cls.get_fields()
        try:
            return fields[name] if name in fields else cls._translated[name]
        except KeyError:
            raise FieldError(
                f"{cls._meta.name or cls.__qualname__} has no field {name!r}. "
                f"Fields: {', '.join(fields) or 'none'}."
            ) from None

    @classmethod
    def in_partition(cls, value: str) -> type[Self]:
        """The index of one partition (``python_sift.schema.partitions``): the same fields
        and documents, stored under ``<name>__<value>``."""
        base = cls._partition_of or cls
        partitions = base._meta.partitions
        if partitions is None:
            raise ConfigurationError(f"{base._meta.name} isn't partitioned.")
        values = partitions.all()
        if value not in values:
            raise ConfigurationError(
                f"{base._meta.name} has no partition {value!r}; "
                f"partitions: {', '.join(values)}."
            )
        return cast(type[Self], base._made_partition(value))

    @classmethod
    def _made_partition(cls, value: str) -> type[Self]:
        """The partition ``value``'s index, made once; ``value`` is known."""
        made = cls.__dict__.get("_partition_indexes")
        if made is None:
            made = {}
            cls._partition_indexes = made
        if value not in made:
            made[value] = _partition_index(cls, value)
        return cast(type[Self], made[value])

    @classmethod
    def partitions(cls) -> list[type[Self]]:
        """Where the index's documents are stored: an index per partition,
        or the index itself. A partition's is itself alone, so writing to
        ``Index.in_partition("nl")`` leaves the other partitions as they are."""
        if cls._partition_of is not None:
            return [cls]
        partitions = cls._meta.partitions
        if partitions is None:
            return [cls]
        # The values once: a function giving them would run per partition.
        return [cls._made_partition(value) for value in partitions.all()]

    @classmethod
    def translated_class(cls) -> type | None:
        """The class of the objects indexed, which the translation source
        is asked about (``python_sift.schema.translations``); ``ModelIndex``: the model."""
        return None

    @classmethod
    def _expanded(cls) -> tuple[dict[str, Field[Any]], dict[str, Field[Any]]]:
        version = (translations.version(), dimensions.version())
        cached = cls.__dict__.get("_expanded_cache")
        if cached is not None and cached[0] == version:
            return cached[1], cached[2]
        stored, translated = translations.expand(cls, cls._declared_fields)
        cls._expanded_cache = (version, stored, translated)
        return stored, translated

    @classmethod
    def public_fields(cls) -> dict[str, Field[Any]]:
        """The fields as code names them: each stored field, except that a
        translated field is listed once, under its own name, in place of
        its languages. What generated forms and parameters offer."""
        found: dict[str, Field[Any]] = {}
        for name, declared in cls.get_fields().items():
            if declared.translated_from is not None:
                own = declared.translated_from[0]
                found.setdefault(own, cls._translated[own])
            else:
                found[name] = declared
        return found

    @classmethod
    def nested_fields(cls) -> dict[str, NestedField[Any]]:
        """The nested fields, by name: lists of elements that ``match()``
        filters one at a time, which engines index apart."""
        return {
            name: composite
            for name, composite in cls._objects.items()
            if isinstance(composite, NestedField)
        }

    @classmethod
    def field(cls, name: str) -> Any:
        """A field by name, for fields configuration adds (``ProductIndex.field(
        "color").terms()``). Their types come from configuration, not code,
        so the result is ``Any``; code fields are better used as attributes."""
        return cls.get_field(name)

    @classmethod
    def searchable_fields(cls) -> tuple[FieldBoost, ...]:
        return tuple(
            FieldBoost(name, getattr(field, "boost", 1.0))
            for name, field in cls.get_fields().items()
            if field.searchable
        )

    @classmethod
    def get_profiles(cls) -> Mapping[str, Profile]:
        """The index's search profiles (``python_sift.query.profiles.for_index``)."""
        return profiles.for_index(cls)

    @classmethod
    def get_profile(cls, name: str) -> Profile:
        found = cls.get_profiles()
        try:
            return found[name]
        except KeyError:
            raise FieldError(
                f"{cls._meta.name or cls.__qualname__} has no search profile "
                f"{name!r}. Profiles: {', '.join(found) or 'none'}."
            ) from None

    @classmethod
    def autocomplete_fields(cls) -> tuple[FieldBoost, ...]:
        """Fields ``Autocomplete`` uses by default: the ``autocomplete``
        profile's, else those declared ``autocomplete=True``."""
        return profiles.autocomplete_fields(cls)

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
        from python_sift.query.search import Search

        return Search(cls).query(query, fields=fields)

    @classmethod
    def get_documents(cls) -> Iterable[Any]:
        """Source objects to index on a full rebuild, read through
        ``iterate_objects()``."""
        raise NotImplementedError(f"{cls.__qualname__} must implement get_documents().")

    @classmethod
    def iterate_objects(cls, objs: Iterable[Any], *, batch_size: int) -> Iterator[Any]:
        """How ``indexing.update()`` and ``rebuild()`` read ``objs``, which
        they prepare ``batch_size`` at a time. Override it for a source that
        would otherwise load everything at once, such as a lazy query that
        caches its rows; ``ModelIndex`` streams a QuerySet in chunks."""
        return iter(objs)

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
    def prepare_many(cls, objs: Iterable[Any], *, embed: bool = True) -> list[Document]:
        """Build documents for several objects.

        Vector fields that embed text get their vectors from Python
        embedders, one batch per field. ``embed=False`` leaves the text, for
        backends to embed when writing (their engine, or the embedder):
        ``python_sift.indexing`` does that, so engines that embed get text.
        """
        base = cls._partition_of
        if base is not None and base._meta.partitions is not None:
            assert cls.partition is not None
            with base._meta.partitions.preparing(cls.partition):
                docs = cls._prepare_batch(objs)
        else:
            docs = cls._prepare_batch(objs)
        return embedders.embed_documents(cls, docs) if embed else docs

    @classmethod
    def _prepare_batch(cls, objs: Iterable[Any]) -> list[Document]:
        fields = cls.get_fields()
        batched = [
            field
            for name, field in fields.items()
            if field.batched and not hasattr(cls, f"prepare_{name}")
        ]
        read: dict[str, Mapping[str, Any]] = {}
        if batched:
            objs = list(objs)
            ids = [cls.get_document_id(obj) for obj in objs]
            index = cls._partition_of or cls
            read = {field.name: field.read_many(index, ids) for field in batched}
        return [cls._prepare_one(obj, fields, read) for obj in objs]

    @classmethod
    def _prepare_one(
        cls,
        obj: Any,
        fields: Mapping[str, Field[Any]],
        read: Mapping[str, Mapping[str, Any]],
    ) -> Document:
        doc = cls(id=cls.get_document_id(obj))
        label = f"{cls._meta.name} document {doc._id!r}"
        attribute_values: dict[str, Mapping[str, Any]] = {}
        for name, composite in cls._objects.items():
            hook = getattr(doc, f"prepare_{name}", None)
            composite.fill(
                doc._data, hook(obj) if hook else composite.extract(obj), label
            )
        for name, field in fields.items():
            if (
                is_leaf(field)
                or name in cls._objects
                or field.variant_of
                or field.summary_of is not None
            ):
                continue
            if field.attribute is not None:
                source, key = field.attribute
                if source not in attribute_values:
                    attribute_values[source] = cls._attributes[source].values(obj)
                raw = attribute_values[source].get(key)
                doc._data[name] = field.normalize(configuration.coerce(field, raw))
                continue
            hook = getattr(doc, f"prepare_{name}", None)
            embed_from = getattr(field, "embed_from", ())
            if hook is None and embed_from:
                continue  # needs the other fields; filled in below
            if name in read:
                raw = read[name].get(doc._id)
            else:
                raw = hook(obj) if hook else field.extract(obj)
            value = field.normalize(raw)
            check_value(value, null=field.null, field=name, document=label)
            doc._data[name] = value
        for name, field in fields.items():
            if field.variant_of:
                doc._data[name] = _variant_value(field, doc._data)
                continue
            embed_from = getattr(field, "embed_from", ())
            if embed_from and name not in doc._data:
                text = "\n".join(
                    _as_text(doc._data.get(source)) for source in embed_from
                ).strip()
                doc._data[name] = text or None
        return Document(doc._id, doc._data)

    @classmethod
    def variant_value(cls, name: str, data: Mapping[str, Any]) -> Any:
        """What the variant ``name`` holds, from its field's value in
        ``data``: as indexing fills it, and as a backend whose engine fills
        variants itself (``Feature.INDEXING_NATIVE_VARIANTS``) gives it back."""
        return _variant_value(cls.get_fields()[name], data)

    @classmethod
    def to_json(cls, data: Mapping[str, Any]) -> dict[str, Any]:
        """Document data in JSON-compatible form, for JSON-storing backends."""
        return {
            name: field.to_json(data.get(name))
            for name, field in cls.get_fields().items()
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> dict[str, Any]:
        decoded = {
            name: field.from_json(data.get(name))
            for name, field in cls.get_fields().items()
        }
        for composite in cls._objects.values():
            if isinstance(composite, NestedField):
                # Some engines keep only the elements (Elasticsearch: nested).
                composite.derive(decoded)
        return decoded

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


def _variant_value(field: Field[Any], data: Mapping[str, Any]) -> Any:
    value = data.get(field.variant_of) if field.variant_of else None
    if field.grouping is not None:
        return field.grouping.apply(value)
    return field.normalize(configuration.coerce(field, value))


def _partition_index[I: Index](base: type[I], value: str) -> type[I]:
    """``base``'s index for the partition ``value``: its own name, and its
    own copies of the fields, in the partition's language for language
    partitions, reading ``{partition}`` sources for this one."""
    partitions = base._meta.partitions
    assert partitions is not None
    meta = type(
        "Meta",
        (),
        {"name": f"{base._meta.name}__{value}", "backends": base._meta.backends},
    )
    made = type(
        f"{base.__name__}_{value}",
        (base,),
        {
            "Meta": meta,
            "__module__": base.__module__,
            "__qualname__": f"{base.__qualname__}._partitioned.{value}",
        },
    )
    made = cast(type[I], made)
    made.partition = value
    made._partition_of = base
    made._meta.partitioned = False
    fields = {}
    for name, declared in made._declared_fields.items():
        own = copy.deepcopy(declared)
        inner = own.element
        if partitions.language and isinstance(inner, TextField) and not inner.language:
            inner.language = value
        if own.source and "{partition}" in own.source:
            own.source = own.source.format(partition=value)
        translation = (
            translations.translation_for(base, name, declared)
            if partitions.language
            else None
        )
        if translation is not None:
            # An index per language: each reads its language's value.
            own.translate = False
            if isinstance(translation.source, str):
                own.source = translation.source.format(name=name, language=value)
            else:
                own.source = None
                own.reader = translations.reader(
                    translation.source, declared.source or name, value
                )
        fields[name] = own
    made._declared_fields = fields
    return made
