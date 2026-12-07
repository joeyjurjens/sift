"""Keeping indexes in step with the database: tracking model changes,
the outbox, batching bursts of writes, tasks and recorded index jobs.

Everything ``python_sift.indexing`` offers is here too (``update``,
``rebuild``, ``delete``, ``clear``, ``setup`` and their async twins), so
``sift.indexing.update()`` is the same call with ``import python_sift as
sift`` and ``import django_sift as sift``.
"""

from python_sift.indexing import *  # noqa: F403
from python_sift.indexing import __all__ as __all__
