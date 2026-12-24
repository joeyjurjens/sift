"""Recording what visitors search for, for the search console's Insights.

Install it by adding it to ``INSTALLED_APPS``, after ``django_sift``, and
run ``migrate``::

    INSTALLED_APPS = [
        ...,
        "django_sift",
        "django_sift.contrib.analytics",
    ]

It receives django-sift's signals (``django_sift.signals``) and counts per
day: searches, the visitors who made them, those that found nothing,
clicks on results, what visitors searched next, and what searches led to
(``conversions``). An index with a ``sift.PopularityField()`` ranks what
visitors click and buy higher (``popularity``). Nothing that identifies a visitor is stored. The
console's Insights read these counts, and the autocomplete suggests the
searches enough visitors made (``suggest_min_visitors``).

Settings, all optional::

    SEARCH_ANALYTICS = {
        "retention_days": 90,  # days of counts kept by prune_search_analytics
        "suggest_min_visitors": 10,  # visitors before a search is suggested
        "attribution_hours": 24,  # how long a click can lead to a conversion
        "remember_clicks": True,  # keep clicks in the session, for conversions
        "popularity_half_life": 30,  # days until a click counts for half
        "popularity_weights": {"purchase": 10},  # clicks a conversion is worth
    }
"""
