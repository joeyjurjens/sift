"""Pinning by score, for engines without a pinning query of their own."""

PINNED_SCORE = 1e6
"""The score of the first pinned document; each next one gets one less, so
they lead in their order. Small enough that float32 scores (Lucene's) still
tell ``PINNED_SCORE - n`` apart, large enough that no relevance score beats it."""
