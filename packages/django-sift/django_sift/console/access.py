"""Who may do what in the console: Django permissions, as in the admin.

Viewing needs ``django_sift.view_indexjob``; running jobs needs
``django_sift.add_indexjob``; the search sandbox, which shows every
stored field, needs ``django_sift.use_sandbox``; changing fields needs
the field-setting and added-field permissions.
"""

from django.contrib.auth.models import AnonymousUser, PermissionsMixin
from django.http import HttpRequest

VIEW = "django_sift.view_indexjob"
RUN = "django_sift.add_indexjob"
SANDBOX = "django_sift.use_sandbox"
EDIT_FIELDS = (
    "django_sift.change_fieldsetting",
    "django_sift.add_addedfield",
    "django_sift.change_addedfield",
    "django_sift.delete_addedfield",
)


def has_perm(request: HttpRequest, *permissions: str) -> bool:
    user = request.user
    return isinstance(user, PermissionsMixin | AnonymousUser) and all(
        user.has_perm(permission) for permission in permissions
    )


CURATE = (
    "django_sift.add_curation",
    "django_sift.change_curation",
    "django_sift.delete_curation",
)
