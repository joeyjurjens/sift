"""``manage.py mcp_stdio --user alice``: the same tools over stdio, for an
assistant on this machine (Claude Code, an editor), as a given user."""

from argparse import ArgumentParser
from typing import Any

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.management.base import BaseCommand, CommandError

from django_mcp_tools.context import Caller, calling_as
from django_mcp_tools.registry import registry


class Command(BaseCommand):
    help = (
        "Serve the MCP tools over stdio, as the given user: the tools their "
        "permissions allow. Without --user, only tools that need no permissions."
    )

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--user", help="Username to run the tools as.")

    def handle(self, *args: Any, user: str | None, **options: Any) -> None:
        if user is None:
            who: Any = AnonymousUser()
        else:
            model = get_user_model()
            try:
                # As Django's login does, so custom user models work.
                manager: Any = model._default_manager
                who = manager.get_by_natural_key(user)
            except model.DoesNotExist:
                raise CommandError(f"No user {user!r}.") from None
            if not who.is_active:
                raise CommandError(f"User {user!r} is inactive.")
        server = registry.server(who)
        # stdout carries the protocol: nothing else may be printed to it.
        with calling_as(Caller(who)):
            server.run("stdio")
