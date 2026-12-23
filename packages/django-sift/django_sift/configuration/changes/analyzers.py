"""Changes to the analyzers of your own."""

from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction

from django_sift.configuration.changes.base import ChangeError
from django_sift.models import Analyzer, AnalyzerStep
from python_sift.exceptions import ConfigurationError
from python_sift.text.analysis import FILTERS, TOKENIZERS, Step
from python_sift.text.analysis import Analyzer as Spec


def analyzer_steps(steps: list[dict[str, Any]]) -> list[AnalyzerStep]:
    """Checked, unsaved steps from ``{"kind": ..., "language": ..., "min":
    ..., "max": ...}`` dicts, each with only the options its kind takes."""
    built = []
    for position, step in enumerate(steps, start=1):
        kind = step.get("kind", "")
        if kind not in FILTERS:
            raise ChangeError(
                f"Step {position}: kind must be one of {', '.join(FILTERS)}."
            )
        row = AnalyzerStep(
            position=position * 10,
            kind=kind,
            language=step.get("language") or "",
            minimum=step.get("min"),
            maximum=step.get("max"),
        )
        try:
            row.full_clean(exclude=["analyzer"])
        except ValidationError as exc:
            raise ChangeError(f"Step {position}: {'; '.join(exc.messages)}") from exc
        built.append(row)
    try:
        Spec("trial", filters=tuple(row.to_step() for row in built))
    except ConfigurationError as exc:
        raise ChangeError(str(exc)) from exc
    return built


def analyzer_spec(
    tokenizer: str, steps: list[dict[str, Any]], name: str = "trial"
) -> Spec:
    """An analyzer to try without saving it."""
    if tokenizer not in TOKENIZERS:
        raise ChangeError(f"Tokenizer must be one of {', '.join(TOKENIZERS)}.")
    return Spec(
        name,
        tokenizer=Step(tokenizer),
        filters=tuple(row.to_step() for row in analyzer_steps(steps)),
    )


@transaction.atomic
def save_analyzer(
    name: str,
    *,
    tokenizer: str = "standard",
    steps: list[dict[str, Any]],
    label: str = "",
    description: str = "",
) -> Analyzer:
    """Create or replace an analyzer of your own, steps and all."""
    if tokenizer not in TOKENIZERS:
        raise ChangeError(f"Tokenizer must be one of {', '.join(TOKENIZERS)}.")
    built = analyzer_steps(steps)
    analyzer = Analyzer.objects.filter(name=name).first() or Analyzer(name=name)
    analyzer.label = label
    analyzer.description = description
    analyzer.tokenizer = tokenizer
    try:
        analyzer.full_clean()
    except ValidationError as exc:
        raise ChangeError("; ".join(exc.messages)) from exc
    analyzer.save()
    analyzer.steps.all().delete()
    for step in built:
        step.analyzer = analyzer
        step.save()
    return analyzer


def delete_analyzer(analyzer: Analyzer) -> None:
    """Delete an analyzer of your own; fields that used it go back to their
    built-in analysis (and need a rebuild to store text that way)."""
    analyzer.delete()
