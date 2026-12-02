"""The endpoint end to end: OAuth as an MCP client does it, then tools,
through the SDK's own client, under ASGI and WSGI, in both protocol eras."""

import asyncio
import base64
import datetime as dt
import hashlib
import json
import secrets
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

from django.contrib.auth.models import AnonymousUser, Permission, User
from django.core.asgi import get_asgi_application
from django.test import Client as DjangoClient
from django.utils import timezone

import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from oauth2_provider.models import AccessToken, Application

from django_mcp_tools import registry
from django_mcp_tools.context import Caller, calling_as

pytestmark = pytest.mark.django_db(transaction=True)

ENDPOINT = "http://testserver/mcp"
REDIRECT = "https://claude.ai/api/mcp/auth_callback"
LEGACY, MODERN = "legacy", "2026-07-28"


def user(name: str, *permissions: str) -> User:
    person = User.objects.create_user(name, password="secret")
    for codename in permissions:
        person.user_permissions.add(Permission.objects.get(codename=codename))
    return person


def token_for(person: User) -> str:
    application = Application.objects.create(
        name="test",
        client_type=Application.CLIENT_PUBLIC,
        authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
        redirect_uris=REDIRECT,
    )
    value = secrets.token_urlsafe(30)
    AccessToken.objects.create(
        user=person,
        application=application,
        token=value,
        expires=timezone.now() + dt.timedelta(hours=1),
        scope="read write",
    )
    return value


def connect(token: str | None, *, mode: str = LEGACY) -> Client:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    http = httpx2.AsyncClient(
        # Django's ASGI handler is an ASGI app; its stubs don't say so.
        transport=httpx2.ASGITransport(app=get_asgi_application()),  # ty: ignore[invalid-argument-type]
        base_url="http://testserver",
        headers=headers,
    )
    return Client(streamable_http_client(ENDPOINT, http_client=http), mode=mode)


def talk(client: Client, tool: str | None = None, **arguments: Any) -> Any:
    async def run() -> Any:
        async with client:
            if tool is None:
                listed = await client.list_tools()
                return {item.name for item in listed.tools}
            return await client.call_tool(tool, arguments)

    return asyncio.run(run())


def test_without_a_token_clients_are_told_where_to_log_in():
    response = DjangoClient().post(ENDPOINT, "{}", content_type="application/json")
    assert response.status_code == 401
    challenge = response["WWW-Authenticate"]
    metadata_url = "http://testserver/.well-known/oauth-protected-resource/mcp"
    assert (
        challenge.startswith("Bearer")
        and f'resource_metadata="{metadata_url}"' in challenge
    )
    metadata = DjangoClient().get(metadata_url).json()
    assert metadata["resource"] == ENDPOINT
    assert metadata["authorization_servers"] == ["http://testserver"]


def test_bad_tokens_and_inactive_users_are_refused():
    response = DjangoClient().post(
        ENDPOINT,
        "{}",
        content_type="application/json",
        HTTP_AUTHORIZATION="Bearer nope",
    )
    assert response.status_code == 401
    assert 'error="invalid_token"' in response["WWW-Authenticate"]
    person = user("gone")
    token = token_for(person)
    person.is_active = False
    person.save()
    response = DjangoClient().post(
        ENDPOINT,
        "{}",
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {token}",
    )
    assert response.status_code == 401


def test_the_oauth_flow_an_mcp_client_runs():
    """Discovery, dynamic registration, authorization code with PKCE and the
    resource indicator, then tools: what Claude's connectors do."""
    browser = DjangoClient()
    challenge = browser.post(ENDPOINT, "{}", content_type="application/json")
    metadata_url = (
        challenge["WWW-Authenticate"].split('resource_metadata="')[1].rstrip('"')
    )
    resource = browser.get(metadata_url).json()
    issuer = resource["authorization_servers"][0]
    server = browser.get(f"{issuer}/.well-known/oauth-authorization-server").json()
    assert "S256" in server["code_challenge_methods_supported"]

    registered = browser.post(
        server["registration_endpoint"],
        json.dumps(
            {
                "client_name": "Claude",
                "redirect_uris": [REDIRECT],
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "token_endpoint_auth_method": "none",
            }
        ),
        content_type="application/json",
    )
    assert registered.status_code == 201, registered.content
    client_id = registered.json()["client_id"]

    verifier = secrets.token_urlsafe(48)
    code_challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .rstrip(b"=")
        .decode()
    )
    query = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": REDIRECT,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "state": "xyz",
        "resource": resource["resource"],
    }
    authorize = server["authorization_endpoint"]
    assert browser.get(f"{authorize}?{urlencode(query)}").status_code == 302, (
        "logging in comes first"
    )
    browser.force_login(user("alice", "view_user"))
    form = browser.get(f"{authorize}?{urlencode(query)}")
    assert form.status_code == 200, "the user is asked to allow access"
    fields = {
        name: value
        for name, value in form.context["form"].initial.items()
        if value is not None
    }
    approved = browser.post(authorize, {**fields, "allow": "Authorize"})
    assert approved.status_code == 302, approved.content
    redirected = urlparse(approved["Location"])
    code = parse_qs(redirected.query)["code"][0]

    tokens = DjangoClient().post(
        server["token_endpoint"],
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT,
            "client_id": client_id,
            "code_verifier": verifier,
            "resource": resource["resource"],
        },
    )
    assert tokens.status_code == 200, tokens.content
    access = tokens.json()["access_token"]
    result = talk(connect(access), "whoami")
    assert result.structured_content == {"user": "alice", "host": "testserver"}


@pytest.mark.parametrize("mode", [LEGACY, MODERN])
def test_callers_see_only_the_tools_they_may_use(mode):
    viewer = token_for(user("viewer", "view_user"))
    nobody = token_for(user("nobody"))
    assert talk(connect(nobody, mode=mode)) == {"whoami"}
    assert talk(connect(viewer, mode=mode)) == {
        "whoami",
        "count_users",
        "count_users_async",
    }


@pytest.mark.parametrize("mode", [LEGACY, MODERN])
def test_sync_and_async_tools_use_the_orm(mode):
    token = token_for(user("viewer", "view_user"))
    user("other").save()
    synced = talk(connect(token, mode=mode), "count_users")
    awaited = talk(connect(token, mode=mode), "count_users_async", active_only=True)
    assert synced.structured_content == {"result": 2}
    assert awaited.structured_content == {"result": 2}


def test_unlisted_tools_cannot_be_called_either():
    token = token_for(user("viewer", "view_user"))
    result = talk(connect(token), "remove_user", username="viewer")
    assert result.is_error
    assert User.objects.filter(username="viewer").exists()


def test_django_failures_reach_the_assistant_as_messages():
    token = token_for(user("admin", "delete_user"))
    result = talk(connect(token), "remove_user", username="ghost")
    assert result.is_error
    assert "Not found" in result.content[0].text


def test_under_wsgi_too():
    """Django's test client goes through the WSGI handler: plain JSON-RPC."""
    token = token_for(user("viewer", "view_user"))
    http = DjangoClient(HTTP_AUTHORIZATION=f"Bearer {token}")
    headers = {
        "accept": "application/json, text/event-stream",
        "mcp-protocol-version": "2025-11-25",
    }
    response = http.post(
        ENDPOINT,
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "count_users", "arguments": {}},
            }
        ),
        content_type="application/json",
        headers=headers,
    )
    assert response.status_code == 200, response.content
    assert response.json()["result"]["structuredContent"] == {"result": 1}


def test_instructions_join_the_settings_and_each_app():
    server = registry.server(AnonymousUser())
    assert server.instructions == "Tools for testing.\n\nwhoami says who you are."


def test_stdio_runs_as_the_given_user():
    alice = user("alice", "view_user")
    server = registry.server(alice)

    async def run() -> Any:
        async with Client(server) as client:
            return await client.call_tool("whoami", {})

    with calling_as(Caller(alice)):
        result = asyncio.run(run())
    assert result.structured_content == {"user": "alice", "host": None}


def test_native_apps_log_in_on_any_localhost_port():
    """Claude Code registers http://localhost/callback and listens on a
    random port: RFC 8252 loopback redirects, extended to "localhost"."""
    application = Application.objects.create(
        name="Claude Code",
        client_type=Application.CLIENT_PUBLIC,
        authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
        redirect_uris="http://localhost/callback http://127.0.0.1/callback",
    )
    browser = DjangoClient()
    browser.force_login(user("alice"))
    query = {
        "response_type": "code",
        "client_id": application.client_id,
        "redirect_uri": "http://localhost:54321/callback",
        "code_challenge": "x" * 43,
        "code_challenge_method": "S256",
    }
    response = browser.get(f"/authorize/?{urlencode(query)}")
    assert response.status_code == 200, response.content
    assert b"Mismatching redirect URI" not in response.content
