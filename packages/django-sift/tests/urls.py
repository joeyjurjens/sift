from django.contrib import admin
from django.urls import include, path
from django.views.generic import TemplateView

from rest_framework.routers import SimpleRouter

from tests.testapp import api, views
from tests.testapp.every_widget import EveryWidgetView

router = SimpleRouter()
router.register("api/articles", api.ArticleViewSet)

urlpatterns = [
    path("live/", views.LiveSearchView.as_view()),
    path("live/widgets/", views.LiveWidgetsView.as_view()),
    path("ranked/", views.RankedSearchView.as_view()),
    path("every-widget/", EveryWidgetView.as_view()),
    path("popular/", views.PopularFirstView.as_view()),
    path("live-json/", TemplateView.as_view(template_name="testapp/live_json.html")),
    path(
        "live-form-json/",
        TemplateView.as_view(template_name="testapp/live_form_json.html"),
    ),
    path("paged.json", views.PagedJsonView.as_view()),
    path("configured/", views.ConfiguredSearchView.as_view()),
    path("managed/", views.ManagedSearchView.as_view()),
    path("managed/c/<category>/", views.ManagedSearchView.as_view()),
    path("managed.json", views.ManagedJsonView.as_view()),
    path("configured.json", views.ConfiguredJsonView.as_view()),
    path("admin/", admin.site.urls),
    path("search/", views.ArticleSearchView.as_view()),
    path("async/search/", views.AsyncArticleSearchView.as_view()),
    path("search.json", views.ArticleSearchJsonView.as_view()),
    path("unconfigured.json", views.UnconfiguredJsonView.as_view()),
    path("autocomplete/", views.ArticleAutocomplete.as_view()),
    path("facet-values/", views.ArticleFacetValuesView.as_view()),
    path("async/facet-values/", views.AsyncArticleFacetValuesView.as_view()),
    path("async/autocomplete/", views.AsyncArticleAutocomplete.as_view()),
    path("async/search.json", views.AsyncArticleSearchJsonView.as_view()),
    path("api/search/", api.ArticleSearchAPI.as_view()),
    path("api/search/cursor/", api.ArticleCursorSearchAPI.as_view()),
    path("api/search/filtered/", api.FilteredSearchAPI.as_view()),
    path("filtered.json", views.FilteredJsonView.as_view()),
    path("api/search/objects/", api.ArticleObjectSearchAPI.as_view()),
    path("", include(router.urls)),
]
