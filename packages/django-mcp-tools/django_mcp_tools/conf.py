"""Settings, from ``MCP_TOOLS`` in Django's settings, with defaults."""

from typing import Any

from django.conf import settings as django_settings

DEFAULTS: dict[str, Any] = {
    # The server's name and version, shown by clients.
    "NAME": "django",
    "VERSION": "",
    # Told to assistants on connecting, before the apps' own instructions.
    "INSTRUCTIONS": "",
    # OAuth scopes a token needs to use the endpoint at all (all of them).
    "SCOPES": (),
    # Off, calls without a token run as an anonymous user, who only sees
    # tools that need no permissions. Only for trying things locally.
    "REQUIRE_AUTHENTICATION": True,
}


class Settings:
    def __getattr__(self, name: str) -> Any:
        if name not in DEFAULTS:
            raise AttributeError(name)
        return getattr(django_settings, "MCP_TOOLS", {}).get(name, DEFAULTS[name])


settings = Settings()
