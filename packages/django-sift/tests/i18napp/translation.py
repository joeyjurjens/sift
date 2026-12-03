from modeltranslation.translator import TranslationOptions, register

from tests.i18napp.models import Book


@register(Book)
class BookTranslation(TranslationOptions):
    fields = ("title",)
