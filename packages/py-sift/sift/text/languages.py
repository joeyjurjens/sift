"""Text languages, and what each engine calls them.

A text field's ``language`` (an ISO 639-1 code such as ``"nl"``) chooses
its stemming and stopwords on engines that analyse text per language.
Engines without per-field languages use their backend-wide setting.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Language:
    code: str
    """ISO 639-1, as configuration stores it."""
    name: str
    postgres: str | None
    """PostgreSQL's text search configuration, where it ships one."""
    iso3: str
    """ISO 639-3, as Meilisearch's localized attributes take it."""


LANGUAGES: dict[str, Language] = {
    language.code: language
    for language in [
        Language("ar", "Arabic", "arabic", "ara"),
        Language("da", "Danish", "danish", "dan"),
        Language("de", "German", "german", "deu"),
        Language("en", "English", "english", "eng"),
        Language("es", "Spanish", "spanish", "spa"),
        Language("fi", "Finnish", "finnish", "fin"),
        Language("fr", "French", "french", "fra"),
        Language("hu", "Hungarian", "hungarian", "hun"),
        Language("it", "Italian", "italian", "ita"),
        Language("nl", "Dutch", "dutch", "nld"),
        Language("no", "Norwegian", "norwegian", "nor"),
        Language("pt", "Portuguese", "portuguese", "por"),
        Language("ro", "Romanian", "romanian", "ron"),
        Language("ru", "Russian", "russian", "rus"),
        Language("sv", "Swedish", "swedish", "swe"),
        Language("tr", "Turkish", "turkish", "tur"),
    ]
}


def get(code: str | None) -> Language | None:
    """The language for ``code``; ``None`` for no language or an unknown one."""
    return LANGUAGES.get(code) if code else None
