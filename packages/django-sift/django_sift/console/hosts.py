"""Where the console runs: the frame around its pages."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import django
from django.http import HttpRequest
from django.urls import reverse


@dataclass(frozen=True)
class Host:
    frame: str
    """The template console pages extend: the host's chrome around them."""
    wrap: Callable[[Callable[..., Any]], Callable[..., Any]]
    """Wraps each view: the host's login and access checks."""
    context: Callable[[HttpRequest], dict[str, Any]]
    """What the frame needs to render (the admin's sidebar, title…)."""
    url_name: Callable[[str], str]
    """The reversible URL name of a console page, e.g. ``"field"``."""

    def url(self, page: str, *args: Any) -> str:
        return reverse(self.url_name(page), args=args)


def admin_host(site: Any) -> Host:
    """Inside the Django admin: its frame, login and sidebar."""
    from django_sift.models import SearchIndex

    def context(request: HttpRequest) -> dict[str, Any]:
        return {
            **site.each_context(request),
            "opts": SearchIndex._meta,
            # Django 6's admin lists breadcrumbs; 5.2's runs them in a div.
            "crumbs_as_list": django.VERSION >= (6, 0),
            # The console brings its own navigation, and needs the width.
            "is_nav_sidebar_enabled": False,
        }

    return Host(
        frame="sift/console/frames/admin.html",
        wrap=site.admin_view,
        context=context,
        url_name=lambda page: f"{site.name}:django_sift_searchindex_{page}",
    )
