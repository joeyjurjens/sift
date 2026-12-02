from django.contrib import admin
from django.urls import include, path
from django.views.generic import TemplateView

from rest_framework.routers import SimpleRouter
from shop import api, views

router = SimpleRouter()
router.register("api/products", api.ProductViewSet)

urlpatterns = [
    path("", views.ProductSearchView.as_view(), name="search"),
    path("async/", views.AsyncProductSearchView.as_view(), name="async-search"),
    path("configured/", views.ConfiguredSearchView.as_view(), name="configured-search"),
    path("search.json", views.ProductSearchJsonView.as_view(), name="search-json"),
    path(
        "json/", TemplateView.as_view(template_name="shop/json.html"), name="json-page"
    ),
    path("autocomplete/", views.ProductAutocomplete.as_view(), name="autocomplete"),
    path("api/search/", api.ProductSearchAPI.as_view(), name="api-search"),
    path("admin/", admin.site.urls),
    path("mcp", include("django_mcp_tools.urls")),
    path("", include(router.urls)),
    path("", include("oauth2_provider.urls")),
]
