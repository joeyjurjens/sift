"""System checks for the indexes modelsearch's searches use, and for
modelsearch settings sift's change tracking doesn't follow."""

from typing import Any

from django.apps import apps
from django.core.checks import CheckMessage, Error, Warning

from django_sift.indexing.settings import IndexingMode, indexing_mode
from django_sift_modelsearch import indexes
from django_sift_modelsearch.apps import BACKEND, uses_sift


def _indexed_models() -> list[Any]:
    return [
        model
        for model in apps.get_models()
        if indexes.is_indexed(model) and not model._meta.abstract
    ]


def check_indexes(**kwargs: Any) -> list[CheckMessage]:
    """Each model modelsearch searches has one clear sift index."""
    if not uses_sift():
        return []
    found: list[CheckMessage] = []
    for model in _indexed_models():
        registered = indexes.registered_indexes(model)
        if not registered:
            continue
        label = model._meta.label
        names = ", ".join(index.__qualname__ for index in registered)
        preferred = [
            index for index in registered if issubclass(index, indexes.ModelSearchIndex)
        ]
        if len(preferred) > 1 or (not preferred and len(registered) > 1):
            found.append(
                Error(
                    f"{label} has several sift indexes ({names}), so it isn't "
                    "clear which one modelsearch's searches should use.",
                    hint=(
                        "Register one index built on "
                        "django_sift_modelsearch.indexes.ModelSearchIndex for it."
                    ),
                    obj=model,
                    id="sift_modelsearch.E001",
                )
            )
        elif not preferred and indexes.root_of(model) is model:
            found.append(
                Warning(
                    f"modelsearch's searches of {label} use {names}, a plain "
                    "ModelIndex. It indexes and loads each object as the model "
                    "it was saved through rather than its most specific type, "
                    "and can't tell subclasses apart, so the database narrows "
                    "their searches.",
                    hint=(
                        "Build it on django_sift_modelsearch.indexes."
                        "ModelSearchIndex instead of ModelIndex."
                    ),
                    obj=model,
                    id="sift_modelsearch.W001",
                )
            )
    return found


def check_auto_update(**kwargs: Any) -> list[CheckMessage]:
    """modelsearch's ways of turning automatic indexing off, which sift's
    change tracking doesn't follow."""
    if not uses_sift() or indexing_mode() is IndexingMode.OFF:
        return []
    from modelsearch.conf import get_app_config

    found: list[CheckMessage] = []
    hint = (
        "sift's change tracking follows SEARCH_INDEXING for every model. Set "
        'SEARCH_INDEXING = {"mode": "off"} to index on modelsearch\'s signals '
        "instead, which honour this setting."
    )
    for model in _indexed_models():
        if model.__dict__.get("search_auto_update", True) is False:
            found.append(
                Warning(
                    f"{model._meta.label} sets search_auto_update = False, but "
                    "sift's change tracking still indexes its changes.",
                    hint=hint,
                    obj=model,
                    id="sift_modelsearch.W002",
                )
            )
    for alias, params in get_app_config().get_search_backend_config().items():
        if (
            str(params.get("BACKEND", "")).startswith(BACKEND)
            and params.get("AUTO_UPDATE", True) is False
        ):
            found.append(
                Warning(
                    f"The search backend {alias!r} sets AUTO_UPDATE: False, but "
                    "sift's change tracking still indexes changes.",
                    hint=hint,
                    id="sift_modelsearch.W003",
                )
            )
    return found
