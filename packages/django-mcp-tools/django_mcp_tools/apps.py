from django.apps import AppConfig
from django.utils.module_loading import autodiscover_modules


class MCPToolsConfig(AppConfig):
    name = "django_mcp_tools"
    verbose_name = "MCP tools"

    def ready(self) -> None:
        # Like admin.py: every installed app's mcp_tools module registers its tools.
        autodiscover_modules("mcp_tools")
