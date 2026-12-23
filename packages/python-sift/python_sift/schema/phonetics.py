"""Matching by sound: a variant holding how another field's words sound.

    class PersonIndex(sift.Index):
        name = sift.TextField()
        name_sounds = sift.PhoneticField(variant_of="name")

    PersonIndex.search().filter(PersonIndex.name_sounds.sounds_like("Jon Smyth"))

The field stores the phonetic keys of the words
(``python_sift.text.phonetics``) as a list of keywords, which every engine
can filter on.
"""

import copy
from collections.abc import Mapping
from typing import Any

from python_sift.query.nodes import And, AnyOf, DocumentIds, Node, Operator
from python_sift.schema.dimensions import keyed_name, per_key_fields
from python_sift.schema.fields import Field, KeywordField, ListField
from python_sift.text.phonetics import phonetic_keys


class PhoneticField(ListField[str]):
    """How the words of the field ``variant_of`` sound, for ``sounds_like()``.

    Always filterable, and nothing else: its values are keys such as
    ``SM0``, which mean nothing to people and don't match typed text.
    """

    def __init__(
        self,
        *,
        variant_of: str,
        label: str = "",
        description: str = "",
        options: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> None:
        super().__init__(
            KeywordField(),
            variant_of=variant_of,
            filterable=True,
            label=label,
            description=description,
            options=options or {},
        )

    def normalize(self, value: Any) -> list[str]:
        keys = (key for text in value or () for key in phonetic_keys(text, parts=True))
        return list(dict.fromkeys(keys))

    def sounds_like(self, text: str, *, operator: Operator = Operator.AND) -> Node:
        """Documents with words that sound like those of ``text``: all of
        them, in any order, or with ``Operator.OR`` at least one. Text
        without words matches nothing.

        A filter, for ``filter()`` and ``exclude()``: it doesn't rank.
        """
        keys = phonetic_keys(text)
        if not keys:
            return DocumentIds(())
        if operator is Operator.OR:
            return AnyOf(self.name, keys)
        nodes = tuple(self == key for key in keys)
        return nodes[0] if len(nodes) == 1 else And(nodes)


def expand(stored: dict[str, Field[Any]], translated: dict[str, Field[Any]]) -> None:
    """Give each phonetic field of a translated or varying field that
    field's languages or keys, so a search compares the sounds of the
    language it reads."""
    for name, field in list(stored.items()):
        source = translated.get(field.variant_of or "")
        if source is None or not isinstance(field, PhoneticField):
            continue
        logical = copy.copy(field)
        logical.translation = source.translation
        logical.varying = source.varying
        if source.translation is not None:
            keys = source.translation.languages
        else:
            assert source.varying is not None  # expanded, as it isn't translated
            keys = source.varying.keys

        def adjust(made: Field[Any], key: str, logical: Field[Any] = logical) -> None:
            made.variant_of = keyed_name(str(logical.variant_of), key)
            if logical.varying is not None:
                made.varies_from = (logical.name, logical.varying.dimension, key)
            else:
                made.translated_from = (logical.name, key)

        translated[name] = logical
        del stored[name]
        stored.update(per_key_fields(name, logical, keys, adjust))
