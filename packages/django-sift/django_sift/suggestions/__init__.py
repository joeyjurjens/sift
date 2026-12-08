"""The dropdown under a search box: what it suggests as visitors type.

``definition`` says what it shows (``Suggestions``, ``Line``, ``Show``),
``searches`` finds the searches it suggests, and ``dropdown`` puts
together what a visitor gets for what they typed.
"""

from django_sift.suggestions.definition import Line, Show, Suggestions

__all__ = ["Line", "Show", "Suggestions"]
