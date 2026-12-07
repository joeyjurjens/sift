"""sift indexes for the journal's models without ``search_fields``: Wagtail's
admin listings of authors and categories search them (``wagtail_hooks.py``).
Articles need none here: their index is made from ``ArticlePage.search_fields``."""

import django_sift as sift

from .models import Author, Category


@sift.register
class AuthorIndex(sift.ModelIndex):
    name = sift.TextField(boost=3, autocomplete=True)
    role = sift.TextField()
    bio = sift.TextField()

    class Meta:
        model = Author
        description = "The journal's authors, for Wagtail's snippet listing"


@sift.register
class CategoryIndex(sift.ModelIndex):
    name = sift.TextField(boost=3, autocomplete=True)
    description = sift.TextField()

    class Meta:
        model = Category
        description = "The journal's sections, for Wagtail's category listing"
