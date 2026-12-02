"""Who a request is from, by its OAuth token, checked by django-oauth-toolkit.

Nothing here implements OAuth: the toolkit validates the token (expiry,
scopes, the RFC 8707 audience, a usable application) and builds the RFC
9728 challenge that tells a client where to find the protected-resource
metadata, from which it discovers the authorization server, registers
(dynamic registration or a client ID metadata document) and logs in.
"""

from typing import Any

from django.contrib.auth.models import AnonymousUser
from django.http import HttpRequest, HttpResponse

from oauth2_provider.oauth2_backends import get_oauthlib_core
from oauth2_provider.www_authenticate import build_bearer_challenge, challenge_status

from django_mcp_tools.conf import settings
from django_mcp_tools.context import Caller

METADATA_PATH = "/.well-known/oauth-protected-resource"


def resource_metadata_url(request: HttpRequest) -> str:
    """The RFC 9728 path-component form: the endpoint's own metadata
    document, so its ``resource`` is the endpoint's URL."""
    return request.build_absolute_uri(METADATA_PATH + request.path)


def authenticate(request: HttpRequest) -> Caller | HttpResponse:
    """The caller, or the response refusing them."""
    has_token = "authorization" in request.headers
    if not has_token and not settings.REQUIRE_AUTHENTICATION:
        return Caller(AnonymousUser(), request)
    valid, oauthlib_request = get_oauthlib_core().verify_request(
        request, scopes=list(settings.SCOPES)
    )
    user: Any = getattr(oauthlib_request, "user", None)
    if valid and user is not None and user.is_active:
        return Caller(user, request, tuple(oauthlib_request.scopes or ()))
    oauth2_error = getattr(oauthlib_request, "oauth2_error", None)
    if valid:  # a token for a removed or deactivated user
        oauth2_error = {"error": "invalid_token", "error_description": "Inactive user."}
    response = HttpResponse(status=challenge_status(oauth2_error))
    response["WWW-Authenticate"] = build_bearer_challenge(
        request,
        oauth2_error=oauth2_error,
        resource_metadata_url=resource_metadata_url(request),
    )
    return response
