from django.contrib import admin
from django.urls import include, path

from wagtail import urls as wagtail_urls
from wagtail.admin import urls as wagtailadmin_urls

from tests.site.views import SiteSearchView

urlpatterns = [
    path("admin/", include(wagtailadmin_urls)),
    # Both admins, as in a site that keeps Django's next to Wagtail's.
    path("django-admin/", admin.site.urls),
    path("search/", SiteSearchView.as_view()),
    path("", include(wagtail_urls)),
]
