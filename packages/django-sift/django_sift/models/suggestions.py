"""What the autocomplete suggests as visitors type (``django_sift.suggestions``)."""

from django.db import models
from django.utils.translation import gettext_lazy as _


class SuggestedSearch(models.Model):
    """An admin's decision about a search suggested as visitors type: add
    one nobody typed yet (a campaign's name), or hide a popular one (it's
    personal, embarrassing, or leads nowhere useful). Without a row, a
    search is suggested only when a source of popular searches offers it,
    such as ``django_sift.contrib.analytics``."""

    index_name = models.CharField(
        _("index"),
        max_length=200,
        help_text=_("The search index whose autocomplete suggests it."),
    )
    query = models.CharField(
        _("search"),
        max_length=200,
        help_text=_(
            "The search as suggested, e.g. “opening hours”; matched lowercased, "
            "without punctuation."
        ),
    )
    hidden = models.BooleanField(
        _("hidden"),
        default=False,
        help_text=_(
            "Never suggest it, however often it's searched. Unticked: always "
            "suggest it to those who type its start, even if nobody searched it yet."
        ),
    )
    updated_at = models.DateTimeField(_("updated"), auto_now=True)

    class Meta:
        ordering = ["index_name", "query"]
        verbose_name = _("suggested search")
        verbose_name_plural = _("suggested searches")
        constraints = [
            models.UniqueConstraint(
                fields=["index_name", "query"],
                name="django_sift_suggested_search_unique",
            )
        ]

    def __str__(self) -> str:
        return self.query
