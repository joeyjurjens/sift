from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING, Any, cast

from .core.exceptions import ConfigurationError
from .core.index import Index, IndexOptions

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
        super().__init__(index, meta, parent, abstract=abstract)
        if not self.abstract and self.model is None:
            raise ConfigurationError(f"{index.__qualname__} needs Meta.model.")


class ModelIndex(Index, abstract=True):
    """An index fed by a Django model.

    The default name is the model's label (``"blog.article"``) and fields
    read same-named model attributes unless they set ``source``.
    """

    options_class = ModelIndexOptions

    @classmethod
    def default_name(cls) -> str:
        meta = cls.__dict__.get("Meta")
        model = getattr(meta, "model", None)
        return model._meta.label_lower if model is not None else ""

    @classmethod
    def get_model(cls) -> "type[Model]":
        model = cast(ModelIndexOptions, cls._meta).model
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
    def load_objects(cls, ids: Sequence[str]) -> list[Any]:
        by_pk = {
            str(pk): obj for pk, obj in cls.get_queryset().in_bulk(list(ids)).items()
        }
        return [by_pk[doc_id] for doc_id in ids if doc_id in by_pk]
