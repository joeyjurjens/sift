from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, cast

from sift.exceptions import ConfigurationError
from sift.index import Index, IndexOptions

if TYPE_CHECKING:
    from typing import Self

    from django.db.models import Field, Model, QuerySet

    from sift.query.search import Search


class ModelIndexOptions(IndexOptions):
    def __init__(
        self,
        index: type[Index],
        meta: type | None,
        parent: IndexOptions | None,
        *,
        abstract: bool = False,
    ) -> None:
        inherited = parent if isinstance(parent, ModelIndexOptions) else None
        self.model: type[Model] | None = getattr(meta, "model", None) or (
            inherited.model if inherited else None
        )
        self.related: Mapping[type[Model], str] = dict(
            getattr(meta, "related", None) or (inherited.related if inherited else {})
        )
        super().__init__(index, meta, parent, abstract=abstract)
        if not self.abstract and self.model is None:
            raise ConfigurationError(f"{index.__qualname__} needs Meta.model.")


class ModelIndex(Index, abstract=True):
    """An index fed by a Django model.

    The default name is the model's label (``"blog.article"``) and fields
    read same-named model attributes unless they set ``source``.

    ``Meta.related`` maps other models whose data the documents include to
    the lookup path from the indexed model, so changing them re-indexes the
    affected documents::

        class Meta:
            model = Article
            related = {Author: "author", Topic: "topics"}
    """

    options_class = ModelIndexOptions

    @classmethod
    def default_name(cls) -> str:
        meta = cls.__dict__.get("Meta")
        model = getattr(meta, "model", None)
        return model._meta.label_lower if model is not None else ""

    @classmethod
    def options(cls) -> ModelIndexOptions:
        return cast(ModelIndexOptions, cls._meta)

    @classmethod
    def translated_class(cls) -> type | None:
        """The model: the translation source says which of its fields are
        translated (``sift.translations``)."""
        return cls.get_model()

    @classmethod
    def get_model(cls) -> "type[Model]":
        model = cls.options().model
        if model is None:
            raise ConfigurationError(
                f"{cls.__qualname__} is abstract and has no model."
            )
        return model

    @classmethod
    def get_queryset(cls) -> "QuerySet[Any]":
        return cls.get_model()._default_manager.all()

    @classmethod
    def get_documents(cls) -> Iterable[Any]:
        return cls.get_queryset().iterator(chunk_size=500)

    @classmethod
    def get_document_id(cls, obj: Any) -> str:
        return str(obj.pk)

    @classmethod
    def get_related_objects(cls, instance: "Model") -> Iterable[Any]:
        """Indexed objects whose documents include data from ``instance``.

        Uses ``Meta.related``; override for relations a lookup can't express.
        Reads through the base manager so objects outside ``get_queryset()``
        are found too, and then removed from the index if they no longer
        belong in it.
        """
        manager = cls.get_model()._base_manager
        for model, path in cls.options().related.items():
            if isinstance(instance, model):
                yield from manager.filter(**{path: instance})

    @classmethod
    def search_in(cls, queryset: "QuerySet[Any]") -> "Search[Self]":
        """A search of what ``queryset`` holds: its filters and ordering
        applied by the engine, for sift's API from there. A filter sift
        can't apply exactly raises ``querysets.Untranslatable``; see
        ``django_sift.querysets``."""
        from django_sift import querysets

        return querysets.scoped(cls, queryset)

    @classmethod
    def queryset_field(cls, target: "Field[Any, Any]") -> str:
        """The index field a queryset's filter on the model field ``target``
        becomes: a filterable field reading it (same name, or its
        ``source``); the primary key filters by document id. Raises
        ``querysets.Untranslatable`` when there's none."""
        from django_sift import querysets

        names = {target.name, target.attname}
        for name, declared in cls.get_fields().items():
            if (declared.source or name) in names and declared.filterable:
                return name
        if target.primary_key:
            return querysets.PK
        raise querysets.Untranslatable(
            f"{target.name} isn't filterable in {cls._meta.name}"
        )

    @classmethod
    def queryset_types(cls, model: "type[Model]") -> tuple[Any, ...]:
        """Filters keeping ``model``'s own documents, for a queryset of a
        model inheriting from the index's; an index that can't tell types
        apart raises ``querysets.Untranslatable``."""
        from django_sift import querysets

        if model is cls.get_model():
            return ()
        raise querysets.Untranslatable(
            f"{cls._meta.name} can't tell {model._meta.label} from other types"
        )

    @classmethod
    def load_objects(cls, ids: Sequence[str]) -> list[Any]:
        by_pk = {
            str(pk): obj for pk, obj in cls.get_queryset().in_bulk(list(ids)).items()
        }
        return [by_pk[doc_id] for doc_id in ids if doc_id in by_pk]

    @classmethod
    async def aload_objects(cls, ids: Sequence[str]) -> list[Any]:
        by_pk = {
            str(obj.pk): obj
            async for obj in cls.get_queryset().filter(pk__in=list(ids))
        }
        return [by_pk[doc_id] for doc_id in ids if doc_id in by_pk]
