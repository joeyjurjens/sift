"""The words of each index on PostgreSQL, for finding the ones a typed word
may be a typo of.

``tsvector`` holds stems, which can't be compared with a word as typed, so a
table beside the documents lists every index's words as written. Typos are
counted by sift (``python_sift.query.spelling``), which needs no extension:
``fuzzystrmatch`` counts swapped letters as two typos instead of one.
"""

from collections.abc import Callable, Iterable, Mapping
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from python_sift.query import spelling

LONGEST = 255
"""Letters of the longest word kept. Longer ones are rarely words, and a
B-tree index refuses entries over a third of a page."""


class IndexedWords:
    """The words of every index, in one table.

    Words stay when the documents that had them go, until the index is
    rebuilt or cleared: a leftover word finds no documents, and dropping it
    would take a look at every other document.
    """

    def __init__(
        self,
        metadata: sa.MetaData,
        name: str,
        run: Callable[[sa.Executable], list[tuple[Any, ...]]],
    ) -> None:
        self.run = run
        self.table = sa.Table(
            name,
            metadata,
            sa.Column("index_name", sa.Text(), nullable=False),
            sa.Column("word", sa.Text(), nullable=False),
        )
        # Not unique: writers adding the same word would wait for each
        # other's transaction, or deadlock. A word listed twice is harmless.
        self.lookup = sa.Index(
            f"{name}_lookup", self.table.c.index_name, self.table.c.word
        )

    def setup(self) -> None:
        self.run(sa.schema.CreateTable(self.table, if_not_exists=True))
        self.run(sa.schema.CreateIndex(self.lookup, if_not_exists=True))

    def add(self, index_name: str, words: Iterable[str]) -> None:
        """List the ``words`` that ``index_name`` doesn't have yet."""
        written = sorted({word for word in words if len(word) <= LONGEST})
        if not written:
            return
        table = self.table
        fresh = (
            sa.func.unnest(sa.literal(written, pg.ARRAY(sa.Text())))
            .table_valued(sa.column("word", sa.Text()))
            .render_derived()
        )
        listed = sa.exists().where(
            table.c.index_name == index_name, table.c.word == fresh.c.word
        )
        self.run(
            sa.insert(table).from_select(
                ["index_name", "word"],
                sa.select(sa.literal(index_name, sa.Text()), fresh.c.word).where(
                    ~listed
                ),
            )
        )

    def clear(self, index_name: str) -> None:
        self.run(sa.delete(self.table).where(self.table.c.index_name == index_name))

    def replace(self, index_name: str, staging: str) -> None:
        """Make ``staging``'s words those of ``index_name``."""
        self.clear(index_name)
        self.run(
            sa.update(self.table)
            .where(self.table.c.index_name == staging)
            .values(index_name=index_name)
        )

    def near(self, index_name: str, typed: Mapping[str, int]) -> dict[str, set[str]]:
        """Per word of ``typed``, the listed words within the typos it may
        have, itself included if it's listed.

        Reads all of the index's words once. PostgreSQL drops most of them: a
        typo changes the length by at most one, and adds or takes away at
        most one letter. The typos of the rest are counted here.
        """
        found: dict[str, set[str]] = {word: set() for word in typed}
        if not typed:
            return found
        listed = self.table.c.word
        wanted = (
            sa.func.unnest(
                sa.literal(list(typed), pg.ARRAY(sa.Text())),
                sa.literal(list(typed.values()), pg.ARRAY(sa.Integer())),
            )
            .table_valued(
                sa.column("word", sa.Text()), sa.column("edits", sa.Integer())
            )
            .render_derived()
        )
        word, edits = wanted.c.word, wanted.c.edits
        length = sa.func.length
        rows = self.run(
            sa.select(word, listed)
            .select_from(wanted)
            .join(
                self.table,
                sa.and_(
                    length(listed).between(length(word) - edits, length(word) + edits),
                    length(sa.func.translate(listed, word, "")) <= edits,
                    length(sa.func.translate(word, listed, "")) <= edits,
                ),
            )
            .where(self.table.c.index_name == index_name)
        )
        for asked, candidate in rows:
            limit = typed[asked]
            if spelling.distance(asked, candidate, limit) <= limit:
                found[asked].add(candidate)
        return found
