"""What every search endpoint does around running a form's search, whatever
it answers with: the page and JSON views (``django_sift.views``) and DRF's
``SearchAPIView`` (``django_sift.contrib.drf``) each hold a ``SearchRequest``,
so redirects, recording, "did you mean" and facet JSON stay alike."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from django.http import QueryDict

from django_sift import analytics
from django_sift.configuration import rewrites
from django_sift.forms import FacetField, SearchForm
from sift.query.facets import Bucket
from sift.query.spelling import Suggestion
from sift.results import Results

TYPING = "sift_typing"
"""Set by sift.js on searches made while typing: those show results even
when the admin redirects the search, so typing doesn't jump away, and
aren't recorded ("cop", "copp" and "coppe" aren't what anyone searched for)."""
PREVIOUS = "sift_previous"
"""Sent by sift.js with a search: the visitor's search before it, for
counting reformulations (``analytics.record_reformulation``)."""


@dataclass(frozen=True)
class SearchRequest:
    """One request's search form, with the query string it was bound to and
    the path it came in on."""

    form: SearchForm
    params: QueryDict
    path: str

    @property
    def typing(self) -> bool:
        return TYPING in self.params

    def removal_url(self) -> str | None:
        """After a ``sift_remove`` button: the clean URL of what's left, so
        the address can be shared and never carries the button."""
        if not self.form.removed:
            return None
        query = self.form.query().urlencode()
        return self.path + (f"?{query}" if query else "")

    def admin_redirect(self) -> str:
        """Where the admin sends this search instead of showing results (a
        curation's "redirect to", e.g. “returns” to the returns page); ""
        to show results. Only a search with nothing ticked, not typed live:
        someone filtering wants results. Reads the admin's rules, so from
        async code call it through ``sync_to_async``."""
        if self.typing:
            return ""
        text = self.form.typed()
        if not text or self.form.selected():
            return ""
        return rewrites.redirect_for(self.form.index._meta.name, text)

    def record(self, results: Results[Any]) -> None:
        """For analytics: the search, and what it rephrased (``sift_previous``).
        Not searches made while typing."""
        if self.typing:
            return
        analytics.record(results)
        previous = self.params.get(PREVIOUS, "")
        if previous and results.query_text and results.page == 1:
            analytics.record_reformulation(
                results.index._meta.name, previous, results.query_text
            )

    def facets_json(
        self, results: Results[Any], facets: Mapping[str, list[dict[str, Any]]]
    ) -> dict[str, list[dict[str, Any]]]:
        """``facets`` (as ``Results.to_json()`` gives them) the way the form
        shows them: keyed by the form's names (a grouped facet by its
        entry, not the grouped field), with the widget's labels and the
        values' looks (colours, images, symbols)."""
        named = {
            field.param.field.name: (name, field)
            for name, field in reversed(self.form.fields.items())
            if isinstance(field, FacetField)
        }
        shown = {
            named[source][0] if source in named else source: items
            for source, items in facets.items()
        }
        for source, (name, field) in named.items():
            if source not in facets:
                continue
            items = shown[name]
            buckets = results.facets[source].buckets
            element = getattr(field.index_field, "inner", field.index_field)
            # The widget's labels: a toggle's yes says what yes means.
            choices: Any = field.choices
            chosen = {str(key): str(label) for key, label in choices}
            for item, bucket in zip(items, buckets, strict=True):
                item["value"] = field.param.json_value(element, bucket.value)
                item["label"] = chosen.get(
                    field.param.key(bucket.value), field.label_for(bucket)
                )
                for kind in sorted(field.param.kinds() - {"label"}):
                    found = field.param.look(kind, bucket.value)
                    if found is not None:
                        item[kind] = found
        return shown


def suggestion_for(results: Results[Any]) -> Suggestion | None:
    """A "did you mean" for a search that found nothing (an extra query)."""
    return results.suggest() if not results.total else None


async def asuggestion_for(results: Results[Any]) -> Suggestion | None:
    return await results.asuggest() if not results.total else None


def facet_values_json(
    form: SearchForm, name: str, field: FacetField, buckets: Sequence[Bucket]
) -> dict[str, Any]:
    """The values a facet's search box found, as JSON, each with ``key``
    (its checkbox's value) and ``html`` (its markup from the widget's
    option template)."""
    field.show(tuple(buckets))
    markup = field.option_html(form[name])
    values = field.param.describe_buckets(buckets)
    for item, bucket in zip(values, buckets, strict=True):
        item["key"] = field.param.key(bucket.value)
        if item["key"] in markup:
            item["html"] = markup[item["key"]]
    return {"facet": name, "values": values}
