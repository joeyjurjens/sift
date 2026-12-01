from django.contrib import admin
from django.urls import include, path

from rest_framework.routers import SimpleRouter
from shop import api, views

router = SimpleRouter()
router.register("api/products", api.ProductViewSet)

urlpatterns = [
    path("", views.ProductSearchView.as_view(), name="search"),
    path("async/", views.AsyncProductSearchView.as_view(), name="async-search"),
    path("search.json", views.ProductSearchJsonView.as_view(), name="search-json"),
    path("autocomplete/", views.ProductAutocomplete.as_view(), name="autocomplete"),
    path("api/search/", api.ProductSearchAPI.as_view(), name="api-search"),
    path("admin/", admin.site.urls),
    path("", include(router.urls)),
]
