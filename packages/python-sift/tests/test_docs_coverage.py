"""Every public name of python-sift is mentioned somewhere in the docs."""

import re
from pathlib import Path

import pytest

import python_sift
from python_sift import indexing, params

DOCS = Path(__file__).resolve().parents[3] / "docs" / "src" / "content" / "docs"

# Public names the docs leave out on purpose, each with the reason.
UNDOCUMENTED: dict[str, str] = {}


def docs_text() -> str:
    return "\n".join(page.read_text() for page in sorted(DOCS.rglob("*.md*")))


def mentioned(name: str, text: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text) is not None


@pytest.mark.skipif(not DOCS.is_dir(), reason="the docs aren't in this checkout")
@pytest.mark.parametrize(
    ("module", "names"),
    [
        ("python_sift", python_sift.__all__),
        ("python_sift.params", params.__all__),
        ("python_sift.indexing", indexing.__all__),
    ],
)
def test_every_public_name_appears_in_the_docs(module, names):
    text = docs_text()
    missing = [n for n in names if n not in UNDOCUMENTED and not mentioned(n, text)]

    assert not missing, (
        f"{module} exports names the docs don't mention: {', '.join(missing)}. "
        "Document them, or list them in UNDOCUMENTED with a reason."
    )
