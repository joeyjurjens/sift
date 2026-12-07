"""The ``reset_search`` pytest fixture; django-sift registers this module
with pytest (the ``pytest11`` entry point). See ``django_sift.testing``."""

from collections.abc import Iterator

import pytest


@pytest.fixture(name="reset_search")
def reset_search_fixture() -> Iterator[None]:
    from django_sift.testing import reset_search

    reset_search()
    yield
    reset_search()
