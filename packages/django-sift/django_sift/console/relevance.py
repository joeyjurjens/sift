"""Relevance: what a search reads and how its words are taken.

One page per index: try a search to see what it becomes (synonyms added,
stopwords left out, curations that fire) and which fields it reads with
which weights; then the synonym rules and stopwords that apply to the
index, edited in place. Rules for every index show too, marked as shared.
Changes apply at once, without a rebuild; engines that apply synonyms or
stopwords themselves are given the new ones.

Boosts and languages are set on each field's page, which the profile list
links to.
"""

from typing import Any

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from django_sift import rewrites
from django_sift.console import access
from django_sift.console.base import IndexPage
from django_sift.models import StopwordList, SynonymRule
from sift import params
from sift.profiles import AUTOCOMPLETE, MAIN
from sift.query import stopwords
from sift.query.synonyms import InvalidRule, parse

EDIT_SYNONYMS = (
    "django_sift.add_synonymrule",
    "django_sift.change_synonymrule",
    "django_sift.delete_synonymrule",
)
EDIT_STOPWORDS = (
    "django_sift.add_stopwordlist",
    "django_sift.change_stopwordlist",
    "django_sift.delete_stopwordlist",
)
ALL = "all"


class SynonymForm(forms.ModelForm):
    scope = forms.ChoiceField(
        label=gettext_lazy("Applies to"),
        choices=[
            ("index", gettext_lazy("This index")),
            (ALL, gettext_lazy("Every index")),
        ],
        initial="index",
        widget=forms.RadioSelect,
        help_text=gettext_lazy("Rules for every index show on each index's page."),
    )

    class Meta:
        model = SynonymRule
        fields = ["rule", "note"]
        widgets = {
            "rule": forms.TextInput(attrs={"placeholder": "tv, television, telly"})
        }

    def __init__(self, *args: Any, index_name: str, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.index_name = index_name
        if self.instance.pk:
            self.initial["scope"] = "index" if self.instance.index_name else ALL

    def save(self, commit: bool = True) -> SynonymRule:
        rule = super().save(commit=False)
        rule.index_name = "" if self.cleaned_data["scope"] == ALL else self.index_name
        if commit:
            rule.save()
        return rule


class StopwordsForm(forms.Form):
    words = forms.CharField(
        label=gettext_lazy("Stopwords"),
        required=False,
        widget=forms.Textarea(attrs={"rows": 3, "spellcheck": "false"}),
        help_text=gettext_lazy(
            "Separated by spaces, commas or new lines, e.g. “the, a, of, and”. Case "
            "is ignored. PostgreSQL's text search already leaves out its "
            "language's stopwords."
        ),
    )


def expansions(rule: str) -> list[dict[str, Any]]:
    """What a rule does to searches: each term and what's searched with it."""
    try:
        parsed = parse([rule])
    except InvalidRule:
        return []
    return [
        {"term": " ".join(term), "also": [" ".join(target) for target in targets]}
        for term, targets in parsed.mapping.items()
    ]


class Relevance(IndexPage):
    tab = "relevance"
    template_name = "sift/console/relevance.html"

    def get(self, request: HttpRequest, name: str) -> HttpResponse:
        return self._page(request)

    def post(self, request: HttpRequest, name: str) -> HttpResponse:
        action = request.POST.get("action", "")
        here = self.host.url("relevance", name)
        if action == "stopwords":
            return self._save_stopwords(request, here)
        if not access.has_perm(request, *EDIT_SYNONYMS):
            raise PermissionDenied
        found = self._rule(request.POST.get("pk"))
        if action == "delete" and found is not None:
            found.delete()
            messages.success(request, _("Deleted “%(rule)s”.") % {"rule": found.rule})
            return HttpResponseRedirect(here)
        if action == "toggle" and found is not None:
            found.enabled = not found.enabled
            found.save(update_fields=["enabled", "updated_at"])
            messages.success(
                request,
                (_("“%(rule)s” is on.") if found.enabled else _("“%(rule)s” is off."))
                % {"rule": found.rule},
            )
            return HttpResponseRedirect(here)
        prefix = f"rule-{found.pk}" if found is not None else "new"
        form = SynonymForm(request.POST, instance=found, prefix=prefix, index_name=name)
        if form.is_valid():
            saved = form.save()
            messages.success(request, _("Saved “%(rule)s”.") % {"rule": saved.rule})
            return HttpResponseRedirect(here)
        return self._page(request, failed=form)

    def _rule(self, pk: Any) -> SynonymRule | None:
        if not str(pk or "").isdigit():
            return None
        return SynonymRule.objects.filter(
            pk=int(pk), index_name__in=("", self.index._meta.name)
        ).first()

    def _save_stopwords(self, request: HttpRequest, here: str) -> HttpResponse:
        if not access.has_perm(request, *EDIT_STOPWORDS):
            raise PermissionDenied
        form = StopwordsForm(request.POST)
        form.is_valid()
        words = form.cleaned_data.get("words", "")
        name = self.index._meta.name
        own = StopwordList.objects.filter(index_name=name).first()
        if not stopwords.parse(words):
            if own is not None:
                own.delete()
            messages.success(
                request,
                _("%(index)s has no stopwords of its own now.") % {"index": name},
            )
        else:
            own = own or StopwordList(index_name=name)
            own.words = words
            own.enabled = True
            own.save()
            messages.success(request, _("Saved the stopwords."))
        return HttpResponseRedirect(here)

    def _page(
        self, request: HttpRequest, failed: SynonymForm | None = None
    ) -> HttpResponse:
        context = self.context(request)
        name = self.index._meta.name
        text = request.GET.get("try", "").strip()[:200]
        rules = []
        for rule in SynonymRule.objects.filter(index_name__in=("", name)).order_by(
            "rule"
        ):
            form = (
                failed
                if failed is not None and failed.instance.pk == rule.pk
                else SynonymForm(
                    instance=rule, prefix=f"rule-{rule.pk}", index_name=name
                )
            )
            rules.append(
                {
                    "rule": rule,
                    "shared": not rule.index_name,
                    "expands": expansions(rule.rule),
                    "form": form,
                    "open": form is failed,
                }
            )
        # ``?rule=`` starts a rule, e.g. from a search that found nothing.
        started = request.GET.get("rule", "")[:500]
        new = (
            failed
            if failed is not None and not failed.instance.pk
            else SynonymForm(prefix="new", index_name=name, initial={"rule": started})
        )
        own = StopwordList.objects.filter(index_name=name).first()
        shared = StopwordList.objects.filter(index_name="", enabled=True)
        context.update(
            title=_("Relevance · %(index)s") % {"index": name},
            text=text,
            explained=rewrites.explain(name, text) if text else None,
            profiles=self._profiles(),
            rules=rules,
            new_rule=new,
            new_open=new is failed or bool(started),
            stopwords_form=StopwordsForm(initial={"words": own.words if own else ""}),
            own_stopwords=sorted(stopwords.parse(own.words))
            if own and own.enabled
            else [],
            shared_stopwords=sorted(
                {word for row in shared for word in stopwords.parse(row.words)}
            ),
            can_edit_synonyms=access.has_perm(request, *EDIT_SYNONYMS),
            can_edit_stopwords=access.has_perm(request, *EDIT_STOPWORDS),
        )
        return self.respond(request, context)

    def _profiles(self) -> list[dict[str, Any]]:
        """Each kind of search, the fields it reads, their weights and how
        each matches, linking to the field's page to change them."""
        fields = self.index.get_fields()
        names = {MAIN: _("Text search"), AUTOCOMPLETE: _("As you type")}
        found = []
        for key, profile in self.index.get_profiles().items():
            entries = []
            for entry in sorted(profile.entries, key=lambda item: -item.boost):
                declared = fields.get(entry.name)
                entries.append(
                    {
                        "name": entry.name,
                        "label": params.label_of(declared)
                        if declared is not None
                        else entry.name,
                        "boost": entry.boost,
                        "match": entry.match.value,
                        "url": self.host.url("field", self.index._meta.name, entry.name)
                        if declared is not None and not declared.variant_of
                        else "",
                    }
                )
            found.append(
                {
                    "key": key,
                    "label": profile.label or names.get(key, key),
                    "description": profile.description,
                    "entries": entries,
                }
            )
        return found
