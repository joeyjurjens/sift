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
    solr: str | None
    """The ``text_<code>`` field type of Solr's ``_default`` configset."""


LANGUAGES: dict[str, Language] = {
    language.code: language
    for language in [
        Language("ar", "Arabic", "arabic", "arabic", "ara", "text_ar"),
        Language("da", "Danish", "danish", "danish", "dan", "text_da"),
        Language("de", "German", "german", "german", "deu", "text_de"),
        Language("en", "English", "english", "english", "eng", "text_en"),
        Language("es", "Spanish", "spanish", "spanish", "spa", "text_es"),
        Language("fi", "Finnish", "finnish", "finnish", "fin", "text_fi"),
        Language("fr", "French", "french", "french", "fra", "text_fr"),
        Language("hu", "Hungarian", "hungarian", "hungarian", "hun", "text_hu"),
        Language("it", "Italian", "italian", "italian", "ita", "text_it"),
        Language("nl", "Dutch", "dutch", "dutch", "nld", "text_nl"),
        Language("no", "Norwegian", "norwegian", "norwegian", "nor", "text_no"),
        Language("pt", "Portuguese", "portuguese", "portuguese", "por", "text_pt"),
        Language("ro", "Romanian", "romanian", "romanian", "ron", "text_ro"),
        Language("ru", "Russian", "russian", "russian", "rus", "text_ru"),
        Language("sv", "Swedish", "swedish", "swedish", "swe", "text_sv"),
        Language("tr", "Turkish", "turkish", "turkish", "tur", "text_tr"),
    ]
}


def get(code: str | None) -> Language | None:
    """The language for ``code``; ``None`` for no language or an unknown one."""
    return LANGUAGES.get(code) if code else None
