from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import TYPE_CHECKING, Any, cast

from python_sift.exceptions import ConfigurationError
from python_sift.schema.index import Index, IndexOptions

if TYPE_CHECKING:
    from django.db.models import Model, QuerySet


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
        translated (``python_sift.schema.translations``)."""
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
        return cls.get_queryset()

    @classmethod
    def iterate_objects(cls, objs: Iterable[Any], *, batch_size: int) -> Iterator[Any]:
        """A QuerySet not yet evaluated is read in chunks of ``batch_size``
        (``QuerySet.iterator()``, which keeps its ``prefetch_related()`` per
        chunk), so indexing a large table never holds all of its rows."""
        from django.db.models import QuerySet

        if isinstance(objs, QuerySet) and objs._result_cache is None:
            return objs.iterator(chunk_size=batch_size)
        return super().iterate_objects(objs, batch_size=batch_size)

    @classmethod
    def get_document_id(cls, obj: Any) -> str:
        return str(obj.pk)

    @classmethod
    def get_related_objects(cls, instance: "Model") -> Iterable[Any]:
        """Indexed objects whose documents include data from ``instance``.

        Uses ``Meta.related``; override for relations a lookup can't express.
        Reads through the base manager so objects outside ``get_queryset()``
        are found too, and then removed from the index if they no longer
        belong in it; and from ``instance``'s database, which a replica the
        router reads from may not have caught up with.
        """
        manager = cls.get_model()._base_manager.db_manager(instance._state.db)
        for model, path in cls.options().related.items():
            if isinstance(instance, model):
                yield from manager.filter(**{path: instance})

    @classmethod
    def load_objects(cls, ids: Sequence[str]) -> list[Any]:
        return _in_order(cls.get_queryset().in_bulk(list(ids)), ids)

    @classmethod
    async def aload_objects(cls, ids: Sequence[str]) -> list[Any]:
        return _in_order(await cls.get_queryset().ain_bulk(list(ids)), ids)


def _in_order(found: Mapping[Any, Any], ids: Sequence[str]) -> list[Any]:
    """The objects ``in_bulk`` found, in the order of the hits' ids; those
    gone from the queryset since they were indexed are left out."""
    by_pk = {str(pk): obj for pk, obj in found.items()}
    return [by_pk[doc_id] for doc_id in ids if doc_id in by_pk]
