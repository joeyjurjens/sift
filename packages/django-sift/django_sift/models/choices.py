"""Choices computed when Django asks for them, so new languages, tokenizers
and presets show without a migration."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    pass


def _language_choices() -> list[tuple[str, str]]:
    from python_sift.text.languages import LANGUAGES

    return [(code, language.name) for code, language in LANGUAGES.items()]


def _tokenizer_choices() -> list[tuple[str, str]]:
    from python_sift.text.analysis import TOKENIZERS

    return [(name, kind.label) for name, kind in TOKENIZERS.items()]


def _step_choices() -> list[tuple[str, str]]:
    from python_sift.text.analysis import FILTERS

    return [(name, kind.label) for name, kind in FILTERS.items()]


def _preset_choices() -> list[tuple[str, str]]:
    from python_sift.text.analysis import PRESETS

    return [(name, preset.label) for name, preset in PRESETS.items()]
