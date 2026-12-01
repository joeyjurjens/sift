"""Safe highlight markup.

Backends mark matches with two private-use characters instead of HTML, and
``render`` HTML-escapes the whole fragment before turning the markers into
``<mark>`` tags. Highlights are therefore always safe to render as HTML, even
when indexed text contains markup, whatever the engine does with it.
"""

import html

START = ""
END = ""


def render(fragment: str) -> str:
    return html.escape(fragment).replace(START, "<mark>").replace(END, "</mark>")


def has_match(fragment: str | None) -> bool:
    return bool(fragment) and START in (fragment or "")
