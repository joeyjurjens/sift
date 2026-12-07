from collections.abc import Mapping
from typing import Any


class SiftError(Exception):
    pass


class ConfigurationError(SiftError):
    """Something declared or configured can't work: an index, a field's
    options, search parameters, value groups, looks."""


class InvalidBackend(ConfigurationError):
    pass


class RegistryError(SiftError):
    pass


class FieldError(SiftError):
    """A query referenced a field that doesn't exist, or used one in a way it
    isn't declared for or doesn't support."""


class DocumentError(SiftError):
    """A document can't be built from its source object, e.g. a value is
    missing where the field doesn't allow ``None``."""


class InvalidCursor(SiftError, ValueError):
    """A cursor that can't continue this search: malformed, forged, from
    another sort, or past its snapshot's lifetime."""


class InvalidRule(SiftError, ValueError):
    """A synonym rule that can't be read; the message quotes it."""


class InvalidSearch(SiftError, ValueError):
    """A search combines things that can't run together; raised as it's built."""


class BackendError(SiftError):
    """The engine refused a request or failed to carry it out; the message
    says what the engine reported."""


class UnsupportedFeature(SiftError):
    """Raised before a query is sent, so unsupported features never degrade silently.

    ``like`` names the engine a stand-in backend imitates
    (``OPTIONS["behave_like"]``) when the refusal is that engine's, not
    the backend's own.
    """

    def __init__(
        self, feature: str, *, backend: str, hint: str = "", like: str = ""
    ) -> None:
        self.feature = feature
        self.backend = backend
        self.hint = hint
        self.like = like
        if like:
            message = (
                f"{feature!r} is not supported by {like}, which search backend "
                f"{backend!r} stands in for (OPTIONS['behave_like']): the "
                f"backend itself could, but refuses what {like} can't do."
            )
        else:
            message = f"{feature!r} is not supported by search backend {backend!r}."
        if hint:
            message = f"{message} {hint}"
        super().__init__(message)


class ParamError(SiftError):
    """Why one request parameter's value was rejected; ``str()`` is a
    user-facing message.

    ``message`` uses ``%(name)s`` placeholders filled from ``params``, so
    integrations can translate it (Django's ``ValidationError`` works alike).
    """

    def __init__(
        self, code: str, message: str, params: Mapping[str, Any] | None = None
    ) -> None:
        self.code = code
        self.message = message
        self.params = dict(params or {})
        super().__init__(str(self))

    def __str__(self) -> str:
        return self.message % self.params if self.params else self.message


class InvalidParams(SiftError):
    """Request parameters with errors, from ``SearchParams.parse(strict=True)``."""

    def __init__(self, errors: Mapping[str, list[ParamError]]) -> None:
        self.errors = dict(errors)
        super().__init__(
            "; ".join(f"{name}: {error}" for name, e in errors.items() for error in e)
        )


class RebuildRunning(SiftError):
    """Another rebuild of the index is running, or one was interrupted."""
