"""Serve MCP tools from Django apps.

Register tools in an app's ``mcp_tools`` module::

    from django_mcp_tools import tool

    @tool(permissions=["shop.view_product"], read_only=True)
    def find_products(text: str) -> list[dict]:
        "Products whose name contains the text."
        ...

then mount ``django_mcp_tools.urls``. Callers authenticate with OAuth
(django-oauth-toolkit) and see the tools their Django permissions allow.
"""

from django_mcp_tools.context import current_request, current_user
from django_mcp_tools.registry import add_instructions, registry, tool

__all__ = ["add_instructions", "current_request", "current_user", "registry", "tool"]
