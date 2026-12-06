import asyncio
import copy
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, Self, cast

from sift import configuration
from sift.exceptions import ConfigurationError, FieldError
from sift.query import profiles
from sift.query.nodes import FieldBoost
from sift.query.profiles import Profile
from sift.schema import dimensions, translations
from sift.schema.attributes import Attributes
from sift.schema.fields import Field, ListField, Record, TextField, VectorField
from sift.schema.objects import Composite, NestedField, ObjectField, is_leaf
from sift.schema.partitions import Partitions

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
        self._partitions: Partitions | None = getattr(meta, "partitions", None) or (
            inherited._partitions if inherited else None
        )
        self.translations: translations.Translations | None = (
            getattr(meta, "translations", None)
            if hasattr(meta, "translations")
            else (inherited.translations if inherited else translations.Translations())
        )
        """How languages are stored (``sift.schema.translations``); ``None``: not at all."""
        self.partitioned = True
        """Whether ``partitions`` applies: a partition's own index isn't partitioned."""
        if not self.abstract and not self.name:
            raise ConfigurationError(f"{index.__qualname__} needs Meta.name.")

    @property
    def partitions(self) -> Partitions | None:
        """Stored as an index per value (``sift.schema.partitions``): declared, or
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
    language (``sift.schema.translations``), worked out when first used."""
    _translated = _Expanded(1)
    """Translated fields by their own name (``sift.schema.translations``)."""
    partition: ClassVar[str | None] = None
    """For one partition of a partitioned index (``sift.schema.partitions``): its value."""
    _partition_of: ClassVar["type[Index] | None"] = None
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
        ``sift.configuration``."""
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
        """The index of one partition (``sift.schema.partitions``): the same fields
        and documents, stored under ``<name>__<value>``."""
        base = cls._partition_of or cls
        partitions = base._meta.partitions
        if partitions is None:
            raise ConfigurationError(f"{base._meta.name} isn't partitioned.")
        if value not in partitions.all():
            raise ConfigurationError(
                f"{base._meta.name} has no partition {value!r}; "
                f"partitions: {', '.join(partitions.all())}."
            )
        made = base.__dict__.get("_partition_indexes")
        if made is None:
            made = {}
            base._partition_indexes = made
        if value not in made:
            made[value] = _partition_index(base, value)
        return made[value]

    @classmethod
    def partitions(cls) -> list[type[Self]]:
        """Where the index's documents are stored: an index per partition,
        or the index itself."""
        base = cls._partition_of or cls
        if base._meta.partitions is None:
            return [cls]
        return [
            cast(type[Self], base.in_partition(value))
            for value in base._meta.partitions.all()
        ]

    @classmethod
    def translated_class(cls) -> type | None:
        """The class of the objects indexed, which the translation source
        is asked about (``sift.schema.translations``); ``ModelIndex``: the model."""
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
        """The index's search profiles: its own, and ``main`` and
        ``autocomplete`` made from its fields where it declares none, then
        those configured outside the code (``configuration.ProfileSettings``),
        which replace the code's of the same name."""
        return {
            **profiles.defaults(cls.searchable_fields(), cls._marked_autocomplete()),
            **cls._profiles,
            **cls._configured_profiles(),
        }

    @classmethod
    def _configured_profiles(cls) -> dict[str, Profile]:
        settings = configuration.settings_for(cls)
        if settings is None or not settings.profiles:
            return {}
        # Profiles may name a translated field by its own name.
        fields = {**cls.get_fields(), **cls._translated}
        found = {}
        for name, configured in settings.profiles.items():
            # Entries that no longer fit (a field removed, or no longer
            # searched) are left out rather than breaking every search.
            entries = tuple(
                entry
                for entry in configured.entries
                if (declared := fields.get(entry.name)) is not None
                and declared.searchable
                and entry.boost > 0
            )
            if entries:
                found[name] = Profile.of(
                    name,
                    entries,
                    label=configured.label,
                    description=configured.description,
                )
        return found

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
    def _declared_profile(cls, name: str) -> Profile | None:
        """The profile ``name`` as configured, else as the code declares it;
        ``None`` where only the default made from the fields would be."""
        return cls._configured_profiles().get(name) or cls._profiles.get(name)

    @classmethod
    def _marked_autocomplete(cls) -> tuple[FieldBoost, ...]:
        return tuple(
            FieldBoost(name, field.boost)
            for name, field in cls.get_fields().items()
            if isinstance(field, TextField) and field.autocomplete
        )

    @classmethod
    def autocomplete_fields(cls) -> tuple[FieldBoost, ...]:
        """Fields ``Autocomplete`` uses by default: the ``autocomplete``
        profile's, else those declared ``autocomplete=True``."""
        declared = cls._declared_profile(profiles.AUTOCOMPLETE)
        if declared is not None:
            return tuple(FieldBoost(e.name, e.boost) for e in declared.entries)
        return cls._marked_autocomplete() or cls.searchable_fields()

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
    def prepare_many(cls, objs: Iterable[Any], *, embed: bool = True) -> list[Document]:
        """Build documents for several objects.

        Vector fields that embed text get their vectors from Python
        embedders, one batch per field. ``embed=False`` leaves the text, for
        backends to embed when writing (their engine, or the embedder):
        ``sift.indexing`` does that, so engines that embed get text.
        """
        base = cls._partition_of
        if base is not None and base._meta.partitions is not None:
            assert cls.partition is not None
            with base._meta.partitions.preparing(cls.partition):
                fields = cls.get_fields()
                docs = [cls._prepare_one(obj, fields) for obj in objs]
        else:
            fields = cls.get_fields()
            docs = [cls._prepare_one(obj, fields) for obj in objs]
        return cls.embed_documents(docs) if embed else docs

    @classmethod
    def embed_documents(
        cls, docs: Sequence[Document], *, skip: Collection[str] = ()
    ) -> list[Document]:
        """``docs`` with the text of vector fields embedded by their Python
        embedders, except fields in ``skip`` (those the engine embeds).

        Returns new documents; ``docs`` keep their text, so one prepared
        batch can go to backends that embed differently.
        """
        pending_fields = {
            name: field
            for name, field in cls.get_fields().items()
            if isinstance(field, VectorField) and name not in skip
        }
        if not pending_fields:
            return list(docs)
        embedded = [Document(doc.id, dict(doc.data)) for doc in docs]
        for name, field in pending_fields.items():
            pending = [doc for doc in embedded if isinstance(doc.data.get(name), str)]
            if not pending:
                continue
            if field.embedder is None:
                raise ConfigurationError(
                    f"{cls._meta.name}.{name} has text to embed but no Python "
                    "embedder, and this backend's engine doesn't embed it."
                )
            vectors = field.embedder.embed([doc.data[name] for doc in pending])
            for doc, vector in zip(pending, vectors, strict=True):
                doc.data[name] = field.normalize(vector)  # ty: ignore[invalid-assignment]
        return embedded

    @classmethod
    def _prepare_one(cls, obj: Any, fields: Mapping[str, Field[Any]]) -> Document:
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
            value = field.normalize(hook(obj) if hook else field.extract(obj))
            if value is None and not field.null:
                raise ValueError(
                    f"{cls._meta.name}.{name} is None for document {doc._id!r}; "
                    "declare the field with null=True or provide a value."
                )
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
        variants itself (``Feature.NATIVE_VARIANTS``) gives it back."""
        return _variant_value(cls.get_fields()[name], data)

    @classmethod
    def to_json(cls, data: Mapping[str, Any]) -> dict[str, Any]:
        """Document data in JSON-compatible form, for JSON-storing backends."""
        return {
            name: field.to_json(data.get(name))
            for name, field in cls.get_fields().items()
        }

    @classmethod
    def document_json(
        cls, data: Mapping[str, Any], fields: Collection[str] | None = None
    ) -> dict[str, Any]:
        """A document as published JSON, e.g. in API responses.

        Unlike ``to_json`` (the storage form), objects are nested
        (``{"author": {"name": ...}}``) and nested fields appear only as
        their elements. ``fields`` picks top-level names (``"author"``) or
        single sub-fields (``"author.name"``).
        """
        encoded = cls.to_json(data)
        published: dict[str, Any] = {}
        for name, field in cls.get_fields().items():
            parent = field.parent if is_leaf(field) else None
            if parent is None:
                if fields is None or name in fields:
                    published[name] = encoded[name]
            elif isinstance(parent, ObjectField) and (
                fields is None or name in fields or parent.name in fields
            ):
                values = published.setdefault(parent.name, {})
                values[name.removeprefix(f"{parent.name}.")] = encoded[name]
        for name, composite in cls._objects.items():
            values = published.get(name)
            if isinstance(composite, ObjectField) and isinstance(values, dict):
                if all(value is None for value in values.values()):
                    published[name] = None
        return published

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


def check_variants(owner: str, fields: Mapping[str, Field[Any]]) -> None:
    """Each variant names a field holding a value of its own, of a shape
    the variant can store: one value can't fill a list's many, and a list
    can't be squeezed into one value."""
    for name, field in fields.items():
        target = field.variant_of
        if target is None:
            continue
        source = fields.get(target)
        if source is None:
            raise ConfigurationError(
                f"{owner}.{name} is a variant of {target!r}, which isn't a field."
            )
        if source.variant_of is not None:
            raise ConfigurationError(
                f"{owner}.{name} is a variant of {target}, itself a variant of "
                f"{source.variant_of}; make it a variant of {source.variant_of}."
            )
        if source.parent is not None:
            raise ConfigurationError(
                f"{owner}.{name}: variants of an object's fields aren't supported; "
                f"{target} is part of one."
            )
        if isinstance(source, ListField) and not isinstance(field, ListField):
            raise ConfigurationError(
                f"{owner}.{name} holds one value but {target} holds several: "
                f"declare it as a ListField."
            )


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
            "__qualname__": f"{base.__qualname__}[{value}]",
        },
    )
    made = cast(type[I], made)
    made.partition = value
    made._partition_of = base
    made._meta.partitioned = False
    fields = {}
    for name, declared in made._declared_fields.items():
        own = copy.deepcopy(declared)
        inner = own.inner if isinstance(own, ListField) else own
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
                own.extract = translations.reader(  # ty: ignore[invalid-assignment]
                    translation.source, declared.source or name, value
                )
        fields[name] = own
    made._declared_fields = fields
    return made
