import time

from django.db import transaction

import pytest

from django_sift.indexing import tracking
from django_sift.indexing.batching import Throttle
from python_sift.backends.memory import MemoryBackend
from tests.testapp.models import Article
from tests.testapp.sift import ArticleIndex


class Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, str]]] = []

    def __call__(self, name: str, changes: dict[str, str]) -> None:
        self.calls.append((name, dict(changes)))


@pytest.fixture
def clock():
    now = [100.0]
    return now


def make(clock, window=1.0):
    recorder = Recorder()
    return Throttle(window, recorder, clock=lambda: clock[0]), recorder


def test_isolated_changes_are_written_immediately(clock):
    throttle, recorder = make(clock)
    throttle.submit("idx", {"1": "1"})
    clock[0] += 5
    throttle.submit("idx", {"2": "2"})
    assert recorder.calls == [("idx", {"1": "1"}), ("idx", {"2": "2"})]


def test_a_burst_is_one_write_plus_one_batch(clock):
    throttle, recorder = make(clock)
    throttle.submit("idx", {"1": "1"})
    for pk in ["2", "3", "2", "4"]:
        clock[0] += 0.1
        throttle.submit("idx", {pk: pk})
    assert recorder.calls == [("idx", {"1": "1"})]
    throttle.drain()
    assert recorder.calls[1] == ("idx", {"2": "2", "3": "3", "4": "4"})


def test_windows_are_per_index(clock):
    throttle, recorder = make(clock)
    throttle.submit("a", {"1": "1"})
    throttle.submit("b", {"1": "1"})
    assert [name for name, _ in recorder.calls] == ["a", "b"]


def test_a_long_burst_keeps_batching(clock):
    throttle, recorder = make(clock)
    throttle.submit("idx", {"1": "1"})
    clock[0] += 0.5
    throttle.submit("idx", {"2": "2"})
    throttle.drain()  # the window's batch, which opens the next window
    clock[0] += 0.1
    throttle.submit("idx", {"3": "3"})
    assert len(recorder.calls) == 2
    throttle.drain()
    assert recorder.calls[-1] == ("idx", {"3": "3"})


@pytest.mark.django_db(transaction=True)
def test_saves_in_separate_transactions_are_coalesced(settings, monkeypatch):
    settings.SEARCH_INDEXING = {"mode": "on_commit", "batch_window": 0.3}
    writes = []
    original = MemoryBackend._upsert

    def counting(self, index, docs):
        writes.append(len(docs))
        return original(self, index, docs)

    monkeypatch.setattr(MemoryBackend, "_upsert", counting)
    for number in range(5):
        with transaction.atomic():
            Article.objects.create(title=f"Article {number}", category="dev")
    assert writes == [1]  # the first was written right away
    deadline = time.monotonic() + 3
    while sum(writes) < 5 and time.monotonic() < deadline:
        time.sleep(0.05)
    assert writes == [1, 4]  # the rest as one batch when the window ended
    assert ArticleIndex.search().execute().total == 5
    tracking.drain()
