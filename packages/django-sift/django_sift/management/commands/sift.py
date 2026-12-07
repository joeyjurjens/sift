from argparse import ArgumentParser
from collections.abc import Callable
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from django_sift.configuration import drift
from python_sift import indexing
from python_sift.backends.base.features import Feature
from python_sift.backends.base.handler import backends
from python_sift.exceptions import RebuildRunning, RegistryError
from python_sift.registry import registry
from python_sift.schema.index import Index

ACTIONS = {
    "status": "Show each index, its backends and document counts.",
    "setup": "Create the storage each index needs (tables, mappings). Idempotent.",
    "update": "Apply the index's settings and index all documents, overwriting existing ones.",
    "clear": "Remove all documents from the indexes.",
    "rebuild": (
        "Replace all documents. Backends with atomic rebuilds keep serving the "
        "old ones until the new set is complete."
    ),
    "flush": "Sync task mode's pending changes (the outbox) now, e.g. from cron.",
    "prune": "Remove recorded search queries older than SEARCH_ANALYTICS' retention.",
    "check": (
        "Check that each backend would take the searches the project runs "
        "(profiles, autocomplete, every search form), without sending any. Exits "
        "non-zero on errors: run it in CI with production's settings, or with "
        "--like."
    ),
}


class Command(BaseCommand):
    help = "Manage search indexes: set up storage, (re)index documents, inspect state."

    def add_arguments(self, parser: ArgumentParser) -> None:
        actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
        for name, description in ACTIONS.items():
            action = actions.add_parser(name, help=description, description=description)
            action.add_argument(
                "--index",
                action="append",
                dest="indexes",
                metavar="NAME",
                help="Only this index (repeatable). Default: all registered indexes.",
            )
            action.add_argument(
                "--backend",
                action="append",
                dest="aliases",
                metavar="ALIAS",
                help="Only this backend alias (repeatable). Default: each index's backends.",
            )
            if name in ("update", "rebuild"):
                action.add_argument("--batch-size", type=int, default=500)
            if name == "rebuild":
                action.add_argument(
                    "--force",
                    action="store_true",
                    help=(
                        "Discard a rebuild that is still marked as running (one "
                        "that was interrupted) instead of refusing to start."
                    ),
                )
            if name == "check":
                action.add_argument(
                    "--like",
                    metavar="BACKEND",
                    help=(
                        "Check every backend as if it behaved like this engine "
                        "(a backend's dotted path), e.g. "
                        "python_sift.backends.elasticsearch.ElasticsearchBackend."
                    ),
                )
                action.add_argument(
                    "--strict",
                    action="store_true",
                    help="Fail on warnings too.",
                )
            if name == "flush":
                action.add_argument(
                    "--include-waiting",
                    action="store_true",
                    help="Also retry changes still backing off after a failure.",
                )

    def handle(self, *args: Any, action: str, **options: Any) -> None:
        if action == "flush":
            self.flush(options)
            return
        if action == "check":
            self.check_searches(options)
            return
        if action == "prune":
            from django_sift.analytics import prune

            self.stdout.write(f"Removed {prune()} old search queries.")
            return
        handlers: dict[
            str, Callable[[type[Index], tuple[str, ...], dict[str, Any]], None]
        ] = {
            "status": self.status,
            "setup": self.setup,
            "update": self.update,
            "clear": self.clear,
            "rebuild": self.rebuild,
        }
        for index in self.selected_indexes(options["indexes"]):
            aliases = tuple(options["aliases"] or index._meta.backends)
            handlers[action](index, aliases, options)

    def check_searches(self, options: dict[str, Any]) -> None:
        from django_sift.checks import find_issues
        from python_sift.backends.base.handler import BackendHandler
        from python_sift.backends.base.health import Level

        settings = dict(backends.settings)
        if options["aliases"]:
            settings = {alias: settings[alias] for alias in options["aliases"]}
        if options["like"]:
            settings = {
                alias: {
                    **params,
                    "OPTIONS": {
                        **params.get("OPTIONS", {}),
                        "behave_like": options["like"],
                    },
                }
                for alias, params in settings.items()
            }
        handler = BackendHandler(settings)
        handler.cache_factory = backends.cache_factory
        indexes = self.selected_indexes(options["indexes"])
        if options["aliases"]:
            indexes = [
                i for i in indexes if set(i._meta.backends) & set(options["aliases"])
            ]
        issues = find_issues(indexes, using=handler)
        handler.close_all()
        for issue in issues:
            style = (
                self.style.ERROR if issue.level is Level.ERROR else self.style.WARNING
            )
            self.stdout.write(style(f"{issue.id}: {issue.message}"))
            if issue.hint:
                self.stdout.write(f"    {issue.hint}")
        errors = sum(1 for issue in issues if issue.level is Level.ERROR)
        warnings = len(issues) - errors
        self.stdout.write(
            f"{len(indexes)} indexes checked: {errors} errors, {warnings} warnings."
        )
        if errors or (options["strict"] and warnings):
            raise CommandError("Some searches would fail on their backends.")

    def selected_indexes(self, names: list[str] | None) -> list[type[Index]]:
        if not names:
            return sorted(registry, key=lambda index: index._meta.name)
        try:
            return [registry.get(name) for name in names]
        except RegistryError as exc:
            known = ", ".join(sorted(index._meta.name for index in registry)) or "none"
            raise CommandError(f"{exc} Registered: {known}.") from exc

    def flush(self, options: dict[str, Any]) -> None:
        from django_sift.indexing import flush_outbox

        report = flush_outbox(include_waiting=options["include_waiting"])
        self.stdout.write(
            f"Synced {report.synced} pending changes, {report.failed} failed."
        )
        for name, error in report.errors.items():
            self.stdout.write(self.style.ERROR(f"  {name}: {error}"))

    def status(
        self, index: type[Index], aliases: tuple[str, ...], options: dict[str, Any]
    ) -> None:
        description = f" - {index._meta.description}" if index._meta.description else ""
        self.stdout.write(
            self.style.MIGRATE_HEADING(f"{index._meta.name}{description}")
        )
        for alias in aliases:
            try:
                total = sum(
                    stored.search().using(alias).page(1, size=1).execute().total
                    for stored in index.partitions()
                )
            except Exception as exc:  # noqa: BLE001 - status reports any backend failure
                self.stdout.write(
                    f"  {alias}: {self.style.ERROR(f'{type(exc).__name__}: {exc}')}"
                )
            else:
                self.stdout.write(f"  {alias}: {total} documents")

    def setup(
        self, index: type[Index], aliases: tuple[str, ...], options: dict[str, Any]
    ) -> None:
        for alias in aliases:
            indexing.setup(index, using=[alias])
            drift.record_applied(index, alias, first_only=True)
            self.stdout.write(f"Set up {index._meta.name} on {alias}.")

    def update(
        self, index: type[Index], aliases: tuple[str, ...], options: dict[str, Any]
    ) -> None:
        # Writes alone don't apply changed settings; an update run by hand
        # should, as the drift record below says it did.
        indexing.setup(index, using=aliases)
        results = indexing.update(
            index, using=aliases, batch_size=options["batch_size"]
        )
        for alias in aliases:
            drift.record_applied(index, alias)
            count = sum(result.count for result in results if result.backend == alias)
            self.stdout.write(
                f"Indexed {count} {index._meta.name} documents on {alias}."
            )

    def clear(
        self, index: type[Index], aliases: tuple[str, ...], options: dict[str, Any]
    ) -> None:
        for alias in aliases:
            removed = sum(
                result.wait().count or 0
                for result in indexing.clear(index, using=[alias])
            )
            self.stdout.write(
                f"Removed {removed} {index._meta.name} documents from {alias}."
            )

    def rebuild(
        self, index: type[Index], aliases: tuple[str, ...], options: dict[str, Any]
    ) -> None:
        try:
            results = indexing.rebuild(
                index,
                using=aliases,
                batch_size=options["batch_size"],
                force=options["force"],
            )
        except RebuildRunning as exc:
            raise CommandError(str(exc)) from exc
        for alias in aliases:
            drift.record_applied(index, alias)
            count = sum(result.count for result in results if result.backend == alias)
            atomic = backends[alias].features.has(Feature.INDEXING_ATOMIC_REBUILD)
            how = (
                "swapped in at once"
                if atomic
                else "not atomic: search was partial meanwhile"
            )
            self.stdout.write(
                f"Rebuilt {index._meta.name} on {alias} with {count} documents ({how})."
            )
