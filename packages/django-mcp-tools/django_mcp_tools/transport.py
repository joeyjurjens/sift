"""One HTTP request through the SDK's own Streamable HTTP app.

The SDK's app is an ASGI app with a lifespan (its session manager). In
stateless JSON mode one POST is one JSON-RPC exchange, so it is built and
run per request inside a Django view, which works the same under WSGI and
ASGI. Authentication happens before, in Django; the SDK's host checks are
off because Django's ``ALLOWED_HOSTS`` already applies.
"""

from typing import Any

from django.http import HttpRequest, HttpResponse
from django.http.request import split_domain_port

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.types import Message

NO_HOST_CHECK = TransportSecuritySettings(enable_dns_rebinding_protection=False)


def _scope(request: HttpRequest) -> dict[str, Any]:
    headers = [
        (name.lower().encode("latin-1", "ignore"), value.encode("latin-1", "ignore"))
        for name, value in request.headers.items()
    ]
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": request.method,
        "scheme": request.scheme,
        "path": request.path,
        "raw_path": request.path.encode("latin-1", "ignore"),
        "query_string": request.META.get("QUERY_STRING", "").encode("latin-1"),
        "root_path": "",
        "headers": headers,
        "client": (request.META.get("REMOTE_ADDR") or "127.0.0.1", 0),
        "server": _server(request),
    }


def _server(request: HttpRequest) -> tuple[str, int]:
    domain, port = split_domain_port(request.get_host())
    return domain, int(port) if port else 443 if request.is_secure() else 80


async def respond(server: MCPServer, request: HttpRequest) -> HttpResponse:
    app = server.streamable_http_app(
        streamable_http_path=request.path,
        json_response=True,
        stateless_http=True,
        transport_security=NO_HOST_CHECK,
    )
    body = request.body
    sent = False
    started: dict[str, Any] = {}
    chunks: list[bytes] = []

    async def receive() -> Message:
        nonlocal sent
        if sent:  # the client is still there; nothing more to read
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message: Message) -> None:
        if message["type"] == "http.response.start":
            started.update(message)
        elif message["type"] == "http.response.body":
            chunks.append(message.get("body", b""))

    async with app.router.lifespan_context(app):
        await app(_scope(request), receive, send)

    response = HttpResponse(b"".join(chunks), status=started.get("status", 500))
    for name, value in started.get("headers", []):
        key = name.decode("latin-1")
        if key.lower() != "content-length":
            response[key] = value.decode("latin-1")
    return response
