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


class InvalidSearch(SiftError):
    """A search combines options that can't go together; the message says
    what to change."""


class RebuildRunning(SiftError):
    """Another rebuild of the index is running, or one was interrupted."""
