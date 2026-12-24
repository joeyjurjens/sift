"""Who may do what in the console: Django permissions, as in the admin.

Every permission a console page checks is named here, so what a role needs
is read in one place. Viewing the console needs ``django_sift.view_indexjob``;
running jobs needs ``django_sift.add_indexjob``; the search preview, which
shows every stored field, needs ``django_sift.use_search_preview``; each kind of
change needs the add, change and delete permissions of what it saves.
"""

from django.contrib.auth.models import AnonymousUser, PermissionsMixin
from django.http import HttpRequest


def _manage(*models: str) -> tuple[str, ...]:
    return tuple(
        f"django_sift.{action}_{model}"
        for model in models
        for action in ("add", "change", "delete")
    )


VIEW = "django_sift.view_indexjob"
RUN = "django_sift.add_indexjob"
PREVIEW = "django_sift.use_search_preview"
"""Separate from viewing: the preview shows every stored field of every
document. The codename is older than the preview's name."""
EDIT_FIELDS = _manage("fieldconfig")
EDIT_FORMS = _manage("formsetting", "formrule", "formpicking")
VIEW_ANALYZERS = (VIEW, "django_sift.view_analyzer")
EDIT_ANALYZERS = _manage("analyzer")
EDIT_SYNONYMS = _manage("synonymrule")
ADD_SYNONYM = "django_sift.add_synonymrule"
EDIT_STOPWORDS = _manage("stopwordlist")
EDIT_PROFILES = _manage("searchprofile")
EDIT_TYPOS = _manage("typorules")
VIEW_CURATIONS = (VIEW, "django_sift.view_curation")
CURATE = _manage("curation")
VIEW_RANKING_RULES = (VIEW, "django_sift.view_rankingrule")
EDIT_RANKING_RULES = _manage("rankingrule")
VIEW_QUERIES = "django_sift_analytics.view_searchqueryday"
"""Insights, with analytics installed. What people type can be personal:
a permission of its own."""
SUGGEST = _manage("suggestedsearch")
EDIT_SUGGESTIONS = _manage("searchsuggestions", "suggestionline")


def has_perm(request: HttpRequest, *permissions: str) -> bool:
    user = request.user
    return isinstance(user, PermissionsMixin | AnonymousUser) and all(
        user.has_perm(permission) for permission in permissions
    )
