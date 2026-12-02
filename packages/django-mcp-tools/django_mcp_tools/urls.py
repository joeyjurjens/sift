"""``path("mcp", include("django_mcp_tools.urls"))``: the endpoint, at the
URL clients are given. Mount django-oauth-toolkit's ``urls`` too, and its
``metadata_urlpatterns`` at the site root (see the README)."""

from django.urls import path

from django_mcp_tools.views import endpoint

app_name = "django_mcp_tools"

urlpatterns = [path("", endpoint, name="endpoint")]
