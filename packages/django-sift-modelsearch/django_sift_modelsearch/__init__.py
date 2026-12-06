"""sift for django-modelsearch: a backend that runs modelsearch's (and
Wagtail's) searches on sift. From a queryset, go on with sift itself:
``index_for(Page).search_in(Page.objects.live())``, or an owned index's
``PageIndex.search_in(...)``, typed."""
