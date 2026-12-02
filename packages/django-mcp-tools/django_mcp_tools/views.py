"""The MCP endpoint: OAuth by django-oauth-toolkit, the protocol by the SDK.

An async view, which Django serves under ASGI as it is and under WSGI
through ``async_to_sync``; sync tools run on the request's thread either
way (``sync_to_async``), as Django runs sync code in async views.
"""

from django.http import HttpRequest, HttpResponse
from django.views.decorators.csrf import csrf_exempt

from asgiref.sync import sync_to_async

from django_mcp_tools.auth import authenticate
from django_mcp_tools.context import calling_as
from django_mcp_tools.registry import registry
from django_mcp_tools.transport import respond


@csrf_exempt  # bearer tokens, not cookies: there is no session to forge
async def endpoint(request: HttpRequest) -> HttpResponse:
    caller = await sync_to_async(authenticate)(request)
    if isinstance(caller, HttpResponse):
        return caller
    server = await sync_to_async(registry.server)(caller.user)
    with calling_as(caller):
        return await respond(server, request)
