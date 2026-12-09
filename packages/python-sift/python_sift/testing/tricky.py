"""Adversarial values: quotes, escapes, engine syntax, odd ids and sizes."""

import pytest

from python_sift.backends.base.base import BaseBackend
from python_sift.backends.base.features import Feature, Support
from python_sift.exceptions import DocumentError, UnsupportedFeature
from python_sift.query.nodes import (
    Autocomplete,
    DocumentIds,
    Everything,
    Match,
    Operator,
    Pinned,
    UserQuery,
)
from python_sift.query.search import Search
from python_sift.testing.base import ConformanceBase, ids, requires
from python_sift.testing.documents import TRICKY, ConformanceTrickyIndex


class TrickyConformance(ConformanceBase):
    def test_tricky_values_are_stored_and_filtered_exactly(
        self, tricky: Search[ConformanceTrickyIndex]
    ) -> None:
        label = ConformanceTrickyIndex.label
        assert {hit.id: hit.doc.label for hit in tricky.execute()} == TRICKY
        for doc_id, value in TRICKY.items():
            assert ids(tricky.filter(label == value)) == [doc_id], value[:40]
            others = sorted(ids(tricky.exclude(label == value)))
            assert others == sorted(set(TRICKY) - {doc_id}), value[:40]
        pair = ["a) || (id:=x", "c++"]
        found = ids(tricky.filter(label.any_of(TRICKY[key] for key in pair)))
        assert sorted(found) == sorted(pair)
        everything = ids(tricky.filter(label.any_of(TRICKY.values())))
        assert sorted(everything) == sorted(TRICKY)

    def test_tricky_values_match_by_prefix(
        self, backend: BaseBackend, tricky: Search[ConformanceTrickyIndex]
    ) -> None:
        requires(backend, Feature.FILTER_STARTSWITH)
        label = ConformanceTrickyIndex.label
        for doc_id, value in TRICKY.items():
            prefix = value[:6]
            assert doc_id in ids(tricky.filter(label.startswith(prefix))), prefix

    def test_tricky_values_are_facet_values(
        self, backend: BaseBackend, tricky: Search[ConformanceTrickyIndex]
    ) -> None:
        requires(backend, Feature.FACET_TERMS, Feature.FACET_DISJUNCTIVE)
        label = ConformanceTrickyIndex.label
        facet = label.terms(size=len(TRICKY), multi=True)

        def shown(value: str) -> str:
            return value[:255]  # Typesense cuts facet values to 255 characters

        results = tricky.facet(facet).execute()
        counts = {shown(b.value): b.count for b in results.facets[label].buckets}
        assert counts == {shown(value): 1 for value in TRICKY.values()}
        for doc_id, value in TRICKY.items():
            chosen = tricky.facet(facet.select(value)).execute()
            assert [hit.id for hit in chosen] == [doc_id], value[:40]
            buckets = chosen.facets[label].buckets
            assert [shown(b.value) for b in buckets if b.selected] == [shown(value)]

    def test_tricky_text_is_searched_as_words(
        self, backend: BaseBackend, tricky: Search[ConformanceTrickyIndex]
    ) -> None:
        requires(backend, Feature.TEXT_MATCH)
        for doc_id, value in TRICKY.items():
            if any(char.isalnum() for char in value):
                assert doc_id in ids(tricky.query(value)), value[:40]
        # Syntax is read as words, never as syntax: nothing matches everything.
        for text in ["*:*", "*", "x AND y", "NOT x", 'x" OR "1"="1', "-x"]:
            for node in (Match(text), Autocomplete(text)):
                if any(not backend.features.has(f) for f in node.features()):
                    continue
                assert len(ids(tricky.query(node))) < len(TRICKY), (node, text)
        # Sift's own search syntax: words, phrases and -exclusions only.
        if backend.features.support(Feature.TEXT_USER_SYNTAX) is Support.NATIVE:
            assert ids(tricky.query(UserQuery('"x" AND y'))) == ["x AND y"]
            excluded = ids(tricky.query(UserQuery("x -AND")))
            assert "x AND y" not in excluded and "NOT x" in excluded
        every_word = Match("NOT x", operator=Operator.AND)
        assert "NOT x" in ids(tricky.query(every_word))
        assert ids(tricky.query(Match("salt NOT x", operator=Operator.AND))) == []

    @pytest.mark.usefixtures("changes_tricky")
    def test_tricky_ids_filter_pin_and_delete(
        self, backend: BaseBackend, tricky: Search[ConformanceTrickyIndex]
    ) -> None:
        chosen = ("a) || (id:=x", 'x" OR "1"="1', "{!terms f=id}1", "*:*")
        assert sorted(ids(tricky.filter(DocumentIds(chosen)))) == sorted(chosen)
        rest = sorted(ids(tricky.exclude(DocumentIds(chosen))))
        assert rest == sorted(set(TRICKY) - set(chosen))
        if backend.features.has(Feature.RANKING_PINNED):
            pinned = ids(tricky.query(Pinned(chosen[::-1], Everything())))
            assert pinned[:4] == list(chosen[::-1])
        backend.delete(ConformanceTrickyIndex, list(chosen)).wait()
        assert sorted(ids(tricky)) == sorted(set(TRICKY) - set(chosen))

    @pytest.mark.usefixtures("changes_tricky")
    def test_ids_an_engine_cant_filter_by_are_refused_and_still_deleted(
        self, backend: BaseBackend, tricky: Search[ConformanceTrickyIndex]
    ) -> None:
        """Typesense's id filter can't express some ids (``*``, backticks,
        spaces at either end): filtering by them is refused, deleting works."""
        index = ConformanceTrickyIndex
        odd = ["*", " padded ", "back`tick", "a,b", "slash\\"]
        documents = [
            index.prepare({"id": doc_id, "title": "odd", "label": "odd"})
            for doc_id in odd
        ]
        backend.upsert(index, documents).wait()
        for doc_id in odd:
            try:
                found = ids(tricky.filter(DocumentIds((doc_id,))))
            except UnsupportedFeature as refusal:
                assert "document id" in str(refusal)
            else:
                assert found == [doc_id], doc_id
        backend.delete(index, odd).wait()
        assert sorted(ids(tricky)) == sorted(TRICKY)

    @pytest.mark.usefixtures("changes_tricky")
    def test_empty_strings_are_values_or_refused(
        self, backend: BaseBackend, tricky: Search[ConformanceTrickyIndex]
    ) -> None:
        """Typesense matches string filters by their words; a blank value
        has none, so filtering by it is refused."""
        index = ConformanceTrickyIndex
        backend.upsert(
            index, [index.prepare({"id": "empty", "title": "", "label": ""})]
        ).wait()
        for condition, expected in (
            (index.label == "", ["empty"]),
            (index.label.any_of([""]), ["empty"]),
            (index.label.any_of(["", "c++"]), ["c++", "empty"]),
        ):
            try:
                found = ids(tricky.filter(condition))
            except UnsupportedFeature as refusal:
                assert "blank" in str(refusal)
            else:
                assert sorted(found) == expected, condition

    @pytest.mark.usefixtures("changes_tricky")
    def test_words_keep_their_combining_marks(
        self, backend: BaseBackend, tricky: Search[ConformanceTrickyIndex]
    ) -> None:
        """Hindi vowel signs and combining accents (i, then U+0308) are part
        of their words, as engines analyse them."""
        index = ConformanceTrickyIndex
        texts = {"hindi": "हिन्दी पाठ", "accent": "nai\u0308ve re\u0301sume\u0301"}
        backend.upsert(
            index,
            [
                index.prepare({"id": doc_id, "title": text, "label": text})
                for doc_id, text in texts.items()
            ],
        ).wait()
        for doc_id, text in texts.items():
            for word in text.split():
                assert ids(tricky.query(Match(f"{word} zzz"))) == [doc_id], word
                every = Match(word, operator=Operator.AND)
                assert ids(tricky.query(every)) == [doc_id], word
        if backend.features.has(Feature.FACET_SEARCH):
            # Meilisearch's facet search matches values by their start.
            for text in texts.values():
                first = text.split()[0]
                found = [b.value for b in tricky.facet_values(index.label, first)]
                assert found == [text], first

    @pytest.mark.usefixtures("changes_tricky")
    def test_long_queries_find_documents_with_every_word(
        self, backend: BaseBackend, tricky: Search[ConformanceTrickyIndex]
    ) -> None:
        """SQLite joins a lookup per word it must find; it allows 64 joins."""
        index = ConformanceTrickyIndex
        words = [f"word{n}" for n in range(80)]
        text = " ".join(words)
        backend.upsert(
            index, [index.prepare({"id": "wordy", "title": text, "label": "wordy"})]
        ).wait()
        assert ids(tricky.query(Match(text, operator=Operator.AND))) == ["wordy"]
        if backend.features.has(Feature.TEXT_AUTOCOMPLETE):
            assert ids(tricky.query(Autocomplete(text[:-1]))) == ["wordy"]

    @pytest.mark.usefixtures("changes_tricky")
    def test_ids_too_long_for_the_engine_are_refused_before_writing(
        self, backend: BaseBackend, tricky: Search[ConformanceTrickyIndex]
    ) -> None:
        """Elasticsearch and OpenSearch take ids of up to 512 bytes."""
        index = ConformanceTrickyIndex
        long_id = "é" * 400
        batch = [
            index.prepare({"id": doc_id, "title": "long", "label": "long"})
            for doc_id in ("short", long_id)
        ]
        try:
            backend.upsert(index, batch).wait()
        except DocumentError as refusal:
            assert "id" in str(refusal)
            assert "short" not in ids(tricky), "nothing of the batch is written"
        else:
            found = ids(tricky.filter(index.label == "long"))
            assert sorted(found) == sorted(["short", long_id])
        backend.delete(index, ["short", long_id]).wait()
        assert sorted(ids(tricky)) == sorted(TRICKY)

    @pytest.mark.usefixtures("changes_tricky")
    def test_nul_characters_round_trip_or_are_refused_before_writing(
        self, backend: BaseBackend, tricky: Search[ConformanceTrickyIndex]
    ) -> None:
        """PostgreSQL can't store the NUL character in text or JSON."""
        index = ConformanceTrickyIndex
        value = "nul\x00byte"
        batch = [
            index.prepare({"id": "fine", "title": "fine", "label": "fine"}),
            index.prepare({"id": "nul", "title": "nul", "label": value}),
        ]
        try:
            backend.upsert(index, batch).wait()
        except DocumentError as refusal:
            assert "NUL" in str(refusal) and "label" in str(refusal)
            assert "fine" not in ids(tricky), "nothing of the batch is written"
        else:
            found = {hit.id: hit.doc.label for hit in tricky.execute()}
            assert found["nul"] == value and found["fine"] == "fine"
            assert ids(tricky.filter(index.label == value)) == ["nul"]

    @pytest.mark.usefixtures("changes_tricky")
    def test_keyword_values_past_the_engines_term_limit_are_kept(
        self, backend: BaseBackend, tricky: Search[ConformanceTrickyIndex]
    ) -> None:
        """Lucene refuses terms over 32766 bytes; Elasticsearch and OpenSearch
        keep longer keyword values without indexing them (``ignore_above``)."""
        index = ConformanceTrickyIndex
        value = "東" * 12000  # 36000 bytes
        backend.upsert(
            index, [index.prepare({"id": "huge", "title": "huge", "label": value})]
        ).wait()
        assert {hit.id: hit.doc.label for hit in tricky.execute()}["huge"] == value
        assert ids(tricky.query(Match("huge"))) == ["huge"]
