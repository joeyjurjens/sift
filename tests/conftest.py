import pytest

from django_sift.core.backends.handler import backends


@pytest.fixture(autouse=True)
def fresh_backends():
    """Memory backends keep state on the cached instance; drop it per test."""
    backends.close_all()
    yield
    backends.close_all()
