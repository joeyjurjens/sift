from collections.abc import Iterator
from typing import Any

import pytest

from python_sift.backends.base.handler import backends
from python_sift.query import rewrite

pytest_plugins = ["python_sift.testing.fixtures"]


@pytest.fixture(autouse=True)
def search_backends() -> Iterator[dict[str, Any]]:
    """Backend settings for one test; tests add aliases to the dict."""
    config: dict[str, Any] = {
        "default": {"BACKEND": "python_sift.backends.memory.MemoryBackend"},
        "secondary": {"BACKEND": "python_sift.backends.memory.MemoryBackend"},
    }
    backends.configure(lambda: config)
    backends.close_all()
    registered = list(rewrite.rewriters)
    yield config
    backends.close_all()
    rewrite.rewriters[:] = registered
