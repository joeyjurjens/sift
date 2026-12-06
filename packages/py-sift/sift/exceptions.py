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


class BackendError(SiftError):
    """The engine refused a request or failed to carry it out; the message
    says what the engine reported."""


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
