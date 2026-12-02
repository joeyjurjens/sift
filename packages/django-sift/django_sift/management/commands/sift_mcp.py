"""``manage.py sift_mcp``: the MCP server, over stdio, for an assistant to
help set up search. See ``django_sift.mcp_server``."""

from argparse import ArgumentParser
from typing import Any

from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = (
        "Run an MCP server (stdio) that lets an assistant look at the search "
        "indexes, try analyzers and searches, and, with --write, change their "
        "configuration as the admin does."
    )

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "--write",
            action="store_true",
            help="Allow changing fields, added fields and analyzers.",
        )
        parser.add_argument(
            "--allow-rebuild",
            action="store_true",
            help="Allow setting up, updating and rebuilding indexes on the engines.",
        )

    def handle(
        self, *args: Any, write: bool, allow_rebuild: bool, **options: Any
    ) -> None:
        try:
            from django_sift.mcp_server import build_server
        except ImportError as exc:
            raise CommandError(
                f"The MCP server needs the mcp package: pip install 'django-sift[mcp]' ({exc})."
            ) from exc
        # stdout carries the protocol: nothing else may be printed to it.
        build_server(write=write, rebuild=allow_rebuild).run("stdio")
