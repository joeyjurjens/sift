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
    elasticsearch: str
    """The built-in language analyzer of Elasticsearch and OpenSearch."""
    postgres: str | None
    """PostgreSQL's text search configuration, where it ships one."""
    iso3: str
    """ISO 639-3, as Meilisearch's localized attributes take it."""


LANGUAGES: dict[str, Language] = {
    language.code: language
    for language in [
        Language("ar", "Arabic", "arabic", "arabic", "ara"),
        Language("da", "Danish", "danish", "danish", "dan"),
        Language("de", "German", "german", "german", "deu"),
        Language("en", "English", "english", "english", "eng"),
        Language("es", "Spanish", "spanish", "spanish", "spa"),
        Language("fi", "Finnish", "finnish", "finnish", "fin"),
        Language("fr", "French", "french", "french", "fra"),
        Language("hu", "Hungarian", "hungarian", "hungarian", "hun"),
        Language("it", "Italian", "italian", "italian", "ita"),
        Language("nl", "Dutch", "dutch", "dutch", "nld"),
        Language("no", "Norwegian", "norwegian", "norwegian", "nor"),
        Language("pt", "Portuguese", "portuguese", "portuguese", "por"),
        Language("ro", "Romanian", "romanian", "romanian", "ron"),
        Language("ru", "Russian", "russian", "russian", "rus"),
        Language("sv", "Swedish", "swedish", "swedish", "swe"),
        Language("tr", "Turkish", "turkish", "turkish", "tur"),
    ]
}


def get(code: str | None) -> Language | None:
    """The language for ``code``; ``None`` for no language or an unknown one."""
    return LANGUAGES.get(code) if code else None
