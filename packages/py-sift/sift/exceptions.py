class SiftError(Exception):
    pass


class ConfigurationError(SiftError):
    pass


class InvalidBackend(ConfigurationError):
    pass


class RegistryError(SiftError):
    pass


class FieldError(SiftError):
    """A query referenced a field that doesn't exist or isn't declared for that use."""


class InvalidCursor(SiftError, ValueError):
    """A cursor that can't continue this search: malformed, forged, from
    another sort, or past its snapshot's lifetime."""


class InvalidRule(SiftError, ValueError):
    """A synonym rule that can't be read; the message quotes it."""


class InvalidSearch(SiftError, ValueError):
    """A search combines things that can't run together; raised as it's built."""


class UnsupportedFeature(SiftError):
    """Raised before a query is sent, so unsupported features never degrade silently."""

    def __init__(self, feature: str, *, backend: str, hint: str = "") -> None:
        self.feature = feature
        self.backend = backend
        self.hint = hint
        message = f"{feature!r} is not supported by search backend {backend!r}."
        if hint:
            message = f"{message} {hint}"
        super().__init__(message)
