"""The shop's language, picked with ``?language=nl`` and kept in a cookie.
The admin stays in English, whatever the browser asks for; searches follow
the active language (an index per language, ``shop/sift.py``)."""

from collections.abc import Callable

from django.conf import settings
from django.http import HttpRequest, HttpResponse
from django.utils import translation

COOKIE = "shop_language"


class ShopLanguageMiddleware:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        known = {code for code, _name in settings.LANGUAGES}
        picked = request.GET.get("language", "")
        language = picked if picked in known else request.COOKIES.get(COOKIE, "")
        if request.path.startswith(("/admin/", "/cms/")) or language not in known:
            language = settings.LANGUAGE_CODE
        with translation.override(language):
            response = self.get_response(request)
        if picked in known:
            response.set_cookie(COOKIE, picked, samesite="Lax")
        return response
