"""The journal's models in Wagtail's admin. Neither has ``search_fields``,
so Wagtail would filter their listings with ``icontains``; sift's index
views search their sift indexes instead (as you type: the names are
``autocomplete=True``)."""

from wagtail import hooks
from wagtail.admin.viewsets.model import ModelViewSet
from wagtail.snippets.models import register_snippet
from wagtail.snippets.views.snippets import SnippetViewSet

from django_sift_wagtail.views import ModelIndexView, SnippetIndexView

from .models import Author, Category


class AuthorViewSet(SnippetViewSet):
    model = Author
    index_view_class = SnippetIndexView
    icon = "user"
    list_display = ["name", "role"]
    add_to_admin_menu = True
    menu_order = 300


class CategoryViewSet(ModelViewSet):
    model = Category
    index_view_class = ModelIndexView
    icon = "folder-open-inverse"
    form_fields = ["name", "description"]
    list_display = ["name", "description"]
    add_to_admin_menu = True
    menu_order = 310


register_snippet(AuthorViewSet)


@hooks.register("register_admin_viewset")
def register_category_viewset() -> ModelViewSet:
    return CategoryViewSet("categories")
