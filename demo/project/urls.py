from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path
from django.views.generic import TemplateView

from journal import views as journal_views
from rest_framework.routers import SimpleRouter
from shop import api, views
from wagtail import urls as wagtail_urls
from wagtail.admin import urls as wagtailadmin_urls
from wagtail.documents import urls as wagtaildocs_urls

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
    path("cms/", include(wagtailadmin_urls)),
    path("documents/", include(wagtaildocs_urls)),
    # Before Wagtail's pages, which take every other path under journal/.
    path(
        "journal/search/",
        journal_views.ArticleSearchView.as_view(),
        name="journal-search",
    ),
    path(
        "journal/autocomplete/",
        journal_views.ArticleAutocomplete.as_view(),
        name="journal-autocomplete",
    ),
    path("journal/", include(wagtail_urls)),
    path("", include(router.urls)),
]
# The products' pictures, served by runserver while developing.
urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
