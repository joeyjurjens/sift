from django.urls import path

from tests.testapp import views

urlpatterns = [
    path("search/", views.ArticleSearchView.as_view()),
    path("async/search/", views.AsyncArticleSearchView.as_view()),
    path("search.json", views.ArticleSearchJsonView.as_view()),
    path("async/search.json", views.AsyncArticleSearchJsonView.as_view()),
]
