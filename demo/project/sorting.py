from django.conf import settings

import django_sift as sift


def best_match(tie_break: sift.Sort) -> tuple[sift.Sort, ...]:
    """Relevance, with ties (and the page with nothing typed) in
    ``tie_break``'s order. Meilisearch sorts by relevance only after other
    fields, so there it's relevance alone."""
    if settings.DEMO_ENGINE == "meilisearch":
        return (sift.score.desc(),)
    return (sift.score.desc(), tie_break)
