# django-mcp-tools

Serve [MCP](https://modelcontextprotocol.io) tools from Django apps, so assistants (Claude, ChatGPT, editors) can use them. You get:

- **One endpoint** at a URL you choose. It works under WSGI and ASGI, with no extra process.
- **OAuth**, done by [django-oauth-toolkit](https://github.com/django-oauth/django-oauth-toolkit). Clients discover your login, register themselves and get a token, which is what Claude's connectors expect. This package implements no OAuth itself.
- **Django permissions per tool.** A user sees and can call only the tools their permissions allow, so assistant access matches admin access.
- **Sync and async tools.** Sync tools use the ORM as in any view, and async tools run as they are.
- **The official MCP SDK** for the protocol. Its own Streamable HTTP app answers each request, in both protocol eras: the older handshake one, and 2026-07-28, where each request stands alone.
- **stdio** for assistants on your machine, as a given user.

## Writing tools

In any installed app, an `mcp_tools` module (found at startup, like `admin`):

```python
from django_mcp_tools import add_instructions, current_user, tool

add_instructions("The shop_ tools look up products and orders.")


@tool(name="shop_find_products", permissions=["shop.view_product"], read_only=True)
def find_products(text: str, limit: int = 10) -> list[dict]:
    """Products whose name contains the text, best sellers first."""
    return list(
        Product.objects.filter(name__icontains=text)
        .order_by("-sold")
        .values("id", "name", "price")[:limit]
    )


@tool(name="shop_cancel_order", permissions=["shop.change_order"], destructive=True)
async def cancel_order(order: int) -> str:
    """Cancel an order that hasn't shipped."""
    found = await Order.objects.aget(pk=order, shipped=False)
    await found.acancel(by=current_user())
    return f"Cancelled order {order}."
```

- **The function becomes the tool.** Its name, docstring and type hints become the tool's name, description and argument schema. The function itself is returned unchanged.
- **`permissions`** are Django permissions the caller needs, all of them. A tool the user lacks them for is neither listed nor callable.
- **`read_only`, `destructive` and `idempotent`** are hints for clients, for example to ask before a destructive call.
- **`current_user()` and `current_request()`** tell a tool who it runs for, and the HTTP request when there is one.
- **Failures:** Django's `PermissionDenied`, `ValidationError` and `DoesNotExist` reach the assistant as messages, and so does the SDK's `ToolError`. Other exceptions are reported only as a failure, so internals don't leak.
- **Names** are shared by every app on the server, so prefix them (`shop_…`). Two tools with one name are refused at startup.

## Setting up

```python
INSTALLED_APPS = [
    ...,
    "oauth2_provider",
    "django_mcp_tools",
]

OAUTH2_PROVIDER = {
    # MCP clients register themselves, then log in with the authorization
    # code flow and PKCE.
    "DCR_ENABLED": True,
    "DCR_REGISTRATION_PERMISSION_CLASSES": (
        "oauth2_provider.dcr.AllowAllDCRPermission",
    ),
    "CIMD_ENABLED": True,
    "PKCE_REQUIRED": True,
    # Native apps (Claude Code) receive the login on http://localhost:<any port>.
    "ALLOW_LOCALHOST_LOOPBACK": True,
}

MCP_TOOLS = {
    "NAME": "My shop",
    "INSTRUCTIONS": "Tools for the shop's back office.",
}

LOGIN_URL = "/admin/login/"  # where users log in before allowing access
```

```python
urlpatterns = [
    path("mcp", include("django_mcp_tools.urls")),
    path("", include("oauth2_provider.urls")),
    ...,
]
```

Then run `manage.py migrate`. The endpoint is `https://your.site/mcp`: give that URL to the client.

django-oauth-toolkit is included at the site root here, because clients look for its discovery documents (`/.well-known/oauth-authorization-server` and `/.well-known/oauth-protected-resource/mcp`) there. To keep its other URLs under a prefix, see its docs on mounting `metadata_urlpatterns` at the root.

**What a client does:**
1. It calls the endpoint and gets a 401 pointing at the protected-resource metadata.
2. It finds the authorization server, and registers there, by dynamic registration or a client ID metadata document.
3. It sends the user to log in and allow access.
4. It gets a token for this endpoint (RFC 8707) and calls the tools as that user.

The user sees, and can revoke, the access they gave at `/authorized_tokens/`.

**Open registration** (`AllowAllDCRPermission`) lets any client register itself, which is how MCP clients work. A registered client can do nothing until a user logs in and allows it access. To restrict which clients may register, use django-oauth-toolkit's registration permission classes, or its CIMD host allowlist.

## Settings

`MCP_TOOLS`, all optional:

| Key | Default | Meaning |
|---|---|---|
| `NAME` | `"django"` | The server's name, shown by clients |
| `VERSION` | `""` | The server's version |
| `INSTRUCTIONS` | `""` | Told to assistants on connecting, before each app's `add_instructions()` |
| `SCOPES` | `()` | OAuth scopes a token needs to use the endpoint at all |
| `REQUIRE_AUTHENTICATION` | `True` | Off, calls without a token run as an anonymous user, who only gets tools needing no permissions. Only for trying things locally |

## On this machine: stdio

```sh
python manage.py mcp_stdio --user alice
```

This serves the same tools over stdio, with alice's permissions, for Claude Code or an editor running locally:

```sh
claude mcp add myshop -- python manage.py mcp_stdio --user alice
```

## How it works

- **The view.** It is an async view, which Django serves as it is under ASGI and through `async_to_sync` under WSGI.
- **Authentication.** django-oauth-toolkit verifies the token: expiry, scopes, audience, and an application still usable. It also builds the `WWW-Authenticate` challenge.
- **Per caller.** An `MCPServer` is built holding the user's tools. The tools are built once and shared, so this is cheap.
- **The protocol.** The SDK's `streamable_http_app()` runs once per request, in stateless JSON mode. That is the SDK's public API, with no private attributes.
- **Hosts.** Django's `ALLOWED_HOSTS` guards the host, so the SDK's own host check is off.
- **Sync tools** run through `sync_to_async`, on the request's thread under WSGI, like any sync code in an async Django view.
