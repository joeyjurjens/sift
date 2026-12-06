"""sift's console inside Wagtail's admin, under "Search" in its menu: the
same pages as in Django's admin (indexes, fields, search pages, relevance,
merchandising, insights, analyzers), in Wagtail's frame and theme, behind
Wagtail's login. Access within it follows the same permissions as in
Django's admin (``django_sift.view_indexjob`` to look, and so on)."""

from typing import Any

from django.http import HttpRequest
from django.urls import include, path

from django_sift.console.hosts import Host
from django_sift.console.urls import console_urls

PREFIX = "sift_console_"


def url_name(page: str) -> str:
    return f"{PREFIX}{page}"


def context(request: HttpRequest) -> dict[str, Any]:
    return {}


def wagtail_host() -> Host:
    # Wagtail wraps the URLs it's given (register_admin_urls) in its own
    # login and admin-access checks.
    return Host(
        frame="django_sift_wagtail/console_frame.html",
        wrap=lambda view: view,
        context=context,
        url_name=url_name,
    )


def urls() -> list[Any]:
    """The console under Wagtail's admin, at ``/admin/sift/``."""
    return [path("sift/", include(console_urls(wagtail_host(), url_name)))]
