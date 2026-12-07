from typing import Any

import pytest


@pytest.fixture(autouse=True)
def search_backends(search_backends: dict[str, Any]) -> dict[str, Any]:
    """The plugin's memory backends for every test, plus a second alias."""
    search_backends["secondary"] = {
        "BACKEND": "python_sift.backends.memory.MemoryBackend"
    }
    return search_backends
