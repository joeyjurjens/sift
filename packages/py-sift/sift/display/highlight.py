"""Safe highlight markup.

Backends mark matches with two private-use characters instead of HTML, and
``render`` HTML-escapes the whole fragment before turning the markers into
``<mark>`` tags. Highlights are therefore always safe to render as HTML, even
when indexed text contains markup, whatever the engine does with it.
"""

import html
from dataclasses import dataclass

START = ""
END = ""


def render(fragment: str) -> str:
    return html.escape(fragment).replace(START, "<mark>").replace(END, "</mark>")


def has_match(fragment: str | None) -> bool:
    return bool(fragment) and START in (fragment or "")


@dataclass(frozen=True)
class Snippets:
    """Cut highlights to fragments around the matches.

    About ``size`` characters each, at most ``count`` per field, cut at word
    boundaries and marked with ``…`` where text was left out.
    """

    size: int = 150
    count: int = 3


ELLIPSIS = "…"


def _balanced(fragment: str) -> str:
    """Close markers that a cut left open (a phrase match can span words)."""
    first_end, first_start = fragment.find(END), fragment.find(START)
    if first_end != -1 and (first_start == -1 or first_end < first_start):
        fragment = START + fragment
    if fragment.rfind(START) > fragment.rfind(END):
        fragment += END
    return fragment


def _cut_left(text: str, position: int) -> int:
    """Move a cut to the next word boundary, so words stay whole."""
    if position <= 0:
        return 0
    space = text.find(" ", position)
    return position if space == -1 else space + 1


def _cut_right(text: str, position: int) -> int:
    if position >= len(text):
        return len(text)
    space = text.rfind(" ", 0, position)
    return position if space == -1 else space


def snippet(marked: str, options: Snippets) -> list[str]:
    """Raw marked fragments of ``marked`` around its matches."""
    spans = []
    position = 0
    while (start := marked.find(START, position)) != -1:
        end = marked.find(END, start)
        if end == -1:
            break
        spans.append((start, end + 1))
        position = end + 1
    if not spans or len(marked) <= options.size:
        return [marked]
    windows: list[list[int]] = []
    for start, end in spans:
        padding = max(0, (options.size - (end - start)) // 2)
        window = [max(0, start - padding), min(len(marked), end + padding)]
        if windows and window[0] <= windows[-1][1]:
            windows[-1][1] = max(windows[-1][1], window[1])
        else:
            windows.append(window)
    fragments = []
    for left, right in windows[: options.count]:
        cut_left, cut_right = _cut_left(marked, left), _cut_right(marked, right)
        if cut_right <= cut_left:
            cut_left, cut_right = left, right
        fragment = _balanced(marked[cut_left:cut_right].strip())
        prefix = ELLIPSIS if cut_left > 0 else ""
        suffix = ELLIPSIS if cut_right < len(marked) else ""
        fragments.append(f"{prefix}{fragment}{suffix}")
    return fragments


def fragments(marked: str, options: Snippets | None) -> tuple[str, ...]:
    """A field's marked text as safe HTML: whole, or as snippets."""
    parts = [marked] if options is None else snippet(marked, options)
    return tuple(render(part) for part in parts)
