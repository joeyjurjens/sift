from django.urls import include, path

from wagtail import urls as wagtail_urls
from wagtail.admin import urls as wagtailadmin_urls

from tests.site.views import SiteSearchView

urlpatterns = [
    path("admin/", include(wagtailadmin_urls)),
    path("search/", SiteSearchView.as_view()),
    path("", include(wagtail_urls)),
]
