from django.urls import include, path

urlpatterns = [
    path("mcp", include("django_mcp_tools.urls")),
    path("", include("oauth2_provider.urls")),
]
