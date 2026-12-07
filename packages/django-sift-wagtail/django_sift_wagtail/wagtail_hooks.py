from typing import Any

from django.http import HttpRequest
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from wagtail import hooks
from wagtail.admin.menu import MenuItem

from django_sift.console import access
from django_sift_wagtail import console


@hooks.register("register_admin_urls")
def register_console_urls() -> Any:
    return console.urls()


class ConsoleMenuItem(MenuItem):
    """Shown to those who may look at the console."""

    def is_shown(self, request: HttpRequest) -> bool:
        return access.has_perm(request, access.VIEW)


@hooks.register("register_admin_menu_item")
def register_console_menu_item() -> MenuItem:
    return ConsoleMenuItem(
        _("Search console"),
        reverse(console.url_name("changelist")),
        icon_name="search",
        # Right after Wagtail's content (pages 100 … snippets 500), above
        # reports (9000) and settings (10000): editors use it day to day.
        order=600,
    )
