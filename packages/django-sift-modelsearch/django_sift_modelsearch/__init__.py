"""sift for django-modelsearch: a backend that runs modelsearch's (and
Wagtail's) searches on sift. In your own code, search the index itself
(``indexes.index_of(Page).search(...)``), scoped by any queryset with
``sift.in_queryset()``."""
