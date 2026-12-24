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

import json
from typing import Any

from django import forms
from django.apps import apps
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Sum
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from django_sift import configuration
from django_sift.configuration import changes, rewrites
from django_sift.console import access
from django_sift.console import languages as index_languages
from django_sift.console.base import ANALYTICS, IndexPage, console_search, index_title
from django_sift.console.capabilities import Capabilities
from django_sift.console.controls import SwitchField, WeightField, WeightInput, on
from django_sift.console.search_preview import moving_rules, title_field
from django_sift.models import (
    ProfileField,
    SearchProfile,
    StopwordList,
    SynonymRule,
    TypoRules,
)
from python_sift.configuration import ProfileSettings
from python_sift.exceptions import SiftError
from python_sift.query import stopwords, typos
from python_sift.query.profiles import AUTOCOMPLETE, MAIN, Matching, Searched, Words
from python_sift.query.typos import Typos
from python_sift.schema.fields import KeywordField
from python_sift.schema.index import Index
from python_sift.text.words import words

ALL = "all"
MATCH_CHOICES = [
    (ProfileField.Match.WORDS.value, gettext_lazy("Its words, in any order")),
    (ProfileField.Match.PREFIX.value, gettext_lazy("While typing (word starts)")),
    (ProfileField.Match.FUZZY.value, gettext_lazy("Despite typos")),
    (ProfileField.Match.PHRASE.value, gettext_lazy("The words in this order")),
]
"""How a field of a search can match, in a few words each."""
KEYWORD_MATCH_CHOICES = [
    (ProfileField.Match.WORDS.value, gettext_lazy("Exact value")),
    (ProfileField.Match.PREFIX.value, gettext_lazy("Start of the value")),
]
"""How a keyword field matches: its whole value, or the start of it, as
cleaned (``python_sift.query.keywords``)."""


def keyword_fields(index: type[Index], can: Capabilities) -> frozenset[str]:
    """The searchable keyword fields, matched by their whole value on the
    index's engines; none where the engines read them as words."""
    if not can.keyword_values:
        return frozenset()
    fields = {**index.public_fields(), **index.get_fields()}
    return frozenset(
        name
        for name, declared in fields.items()
        if declared.searchable and isinstance(declared.element, KeywordField)
    )


def matching_data(matches: list[tuple[str, Any]], keywords: frozenset[str]) -> str:
    """What the page's script needs to offer each row's matching for its
    field: the keyword fields, and the choices for text and for keywords."""
    return json.dumps(
        {
            "keywords": sorted(keywords),
            "text": [[value, str(label)] for value, label in matches],
            "keyword": [[value, str(label)] for value, label in KEYWORD_MATCH_CHOICES],
        }
    )


class SynonymForm(forms.ModelForm):
    scope = forms.ChoiceField(
        label=gettext_lazy("Applies to"),
        choices=[
            ("index", gettext_lazy("This search index")),
            (ALL, gettext_lazy("All search indexes")),
        ],
        initial="index",
        widget=forms.Select,
        help_text=gettext_lazy(
            "Synonyms for all search indexes show on each index's page."
        ),
    )
    language = forms.ChoiceField(
        label=gettext_lazy("In"),
        required=False,
        help_text=gettext_lazy(
            "Searches in which language use it: words often mean the same in one "
            "language only."
        ),
    )

    class Meta:
        model = SynonymRule
        fields = ["rule", "language", "note"]
        widgets = {
            "rule": forms.TextInput(attrs={"placeholder": "tv, television, telly"}),
            "note": forms.TextInput(
                attrs={
                    "placeholder": gettext_lazy("A note for other editors (optional)")
                }
            ),
        }

    def __init__(
        self,
        *args: Any,
        index_name: str,
        languages: index_languages.IndexLanguages | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.index_name = index_name
        if self.instance.pk:
            self.initial["scope"] = "index" if self.instance.index_name else ALL
        language = self.fields["language"]
        if languages is None and not self.instance.language:
            del self.fields["language"]
        elif isinstance(language, forms.ChoiceField):
            known = languages.languages if languages is not None else ()
            language.choices = [
                ("", _("Every language")),
                *((found.code, found.name) for found in known),
                *(
                    [(self.instance.language, self.instance.language)]
                    if self.instance.language
                    and all(found.code != self.instance.language for found in known)
                    else []
                ),
            ]

    def save(self, commit: bool = True) -> SynonymRule:
        rule = super().save(commit=False)
        rule.index_name = "" if self.cleaned_data["scope"] == ALL else self.index_name
        if commit:
            rule.save()
        return rule


class StopwordsForm(forms.Form):
    """The index's ignored words: for every language, and, where it has
    languages, for each (``words_nl``)."""

    words = forms.CharField(
        label=gettext_lazy("Ignored in every search"),
        required=False,
        widget=forms.Textarea(
            attrs={"rows": 3, "spellcheck": "false", "data-sift-tags": "words"}
        ),
        help_text=gettext_lazy(
            "Separated by spaces, commas or new lines, e.g. “the, a, of, and”. "
            "Capitals don't matter."
        ),
    )

    def __init__(
        self,
        *args: Any,
        languages: index_languages.IndexLanguages | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.languages = languages.languages if languages is not None else ()
        if self.languages:
            self.fields["words"].label = _("Ignored in every language")
        for language in self.languages:
            self.fields[f"words_{language.code}"] = forms.CharField(
                label=_("Ignored in %(language)s searches")
                % {"language": language.name},
                required=False,
                widget=forms.Textarea(
                    attrs={
                        "rows": 2,
                        "spellcheck": "false",
                        "data-sift-tags": "words",
                        "lang": language.code,
                    }
                ),
            )

    def by_language(self) -> dict[str, str]:
        """The words typed, by language ("": every language)."""
        found = {"": self.cleaned_data.get("words", "")}
        for language in self.languages:
            found[language.code] = self.cleaned_data.get(f"words_{language.code}", "")
        return found


class TyposForm(forms.Form):
    """Which typos the index's searches forgive (``python_sift.query.typos``)."""

    one_from = forms.IntegerField(
        label=gettext_lazy("Letters before one typo"),
        min_value=1,
        max_value=30,
        help_text=gettext_lazy(
            "A word this long or longer may have one typo: with 4, “lmap” finds "
            "“lamp”, but “tv” never finds “to”."
        ),
    )
    two_from = forms.IntegerField(
        label=gettext_lazy("Letters before two typos"),
        min_value=2,
        max_value=30,
        required=False,
        help_text=gettext_lazy(
            "A word this long or longer may have two. Leave it empty to forgive "
            "one at most."
        ),
    )
    numbers = SwitchField(
        label=gettext_lazy("Typos in words with digits"),
        help_text=gettext_lazy(
            "Whether “iphone 15” may find “iphone 16”. Usually not: a typo there "
            "is another model, size or year."
        ),
    )
    exact = forms.CharField(
        label=gettext_lazy("Words kept exact"),
        required=False,
        widget=forms.Textarea(
            attrs={"rows": 2, "spellcheck": "false", "data-sift-tags": "words"}
        ),
        help_text=gettext_lazy(
            "Never read as a typo of another word: brand names close to common "
            "words, say. Separated by spaces, commas or new lines."
        ),
    )

    def __init__(self, *args: Any, can: Capabilities, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if not can.typo_exact_words:
            del self.fields["exact"]

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or {}
        one, two = cleaned.get("one_from"), cleaned.get("two_from")
        if one is not None and two is not None and two <= one:
            self.add_error("two_from", _("Two typos need more letters than one."))
        return cleaned


ENGINE_TYPOS = {
    "Elasticsearch": (3, 6),
    "OpenSearch": (3, 6),
    "Solr": (3, 6),
    "Meilisearch": (5, 9),
    "Typesense": (4, 7),
    "SQLite": (3, 6),
    "the memory backend": (3, 6),
}
"""Letters before one and two typos where nobody set rules, per engine."""


def engine_typos(engines: tuple[str, ...]) -> str:
    """What the index's engines forgive without rules, in a sentence."""
    said = []
    for engine in dict.fromkeys(engines):
        if engine == "PostgreSQL":
            said.append(_("PostgreSQL forgives words that look alike enough."))
        elif engine in ENGINE_TYPOS:
            one, two = ENGINE_TYPOS[engine]
            said.append(
                _(
                    "%(engine)s forgives one typo from %(one)s letters and two "
                    "from %(two)s."
                )
                % {"engine": engine, "one": one, "two": two}
            )
    return " ".join(said)


def forgives_typos(index: type[Index]) -> bool:
    """Whether any of ``index``'s searches reads a field despite typos."""
    return any(
        entry.match is Matching.FUZZY
        for profile in index.get_profiles().values()
        for entry in profile.entries
    )


def typo_rules_now(index: type[Index]) -> tuple[Typos | None, str]:
    """``index``'s typo rules and where they come from: ``"here"`` (the
    admin's), ``"code"`` or ``"engine"`` (none: each engine's own)."""
    if TypoRules.objects.filter(index_name=index._meta.name).exists():
        return typos.for_index(index), "here"
    if index._meta.typos is not None:
        return index._meta.typos, "code"
    return None, "engine"


def shown_rule(rule: str) -> dict[str, Any]:
    """A rule as the page shows it: the words that mean the same, or, one
    way, the words searched and what they also find."""
    left, arrow, right = rule.partition("=>")

    def terms(part: str) -> list[str]:
        return [term.strip() for term in part.split(",") if term.strip()]

    return {"one_way": bool(arrow), "terms": terms(left), "targets": terms(right)}


TABS = (
    ("weights", gettext_lazy("Field importance")),
    ("synonyms", gettext_lazy("Synonyms")),
    ("stopwords", gettext_lazy("Ignored words")),
    ("typos", gettext_lazy("Typos")),
    ("advanced", gettext_lazy("Other kinds of search")),
)
"""The parts of the Ranking and synonyms page: key (``?tab=``) and label."""


class Relevance(IndexPage):
    tab = "relevance"
    template_name = "sift/console/relevance.html"

    def get(self, request: HttpRequest, name: str) -> HttpResponse:
        return self._page(request)

    def post(self, request: HttpRequest, name: str) -> HttpResponse:
        action = request.POST.get("action", "")
        here = self.host.url("relevance", name)
        if action == "stopwords":
            return self._save_stopwords(request, f"{here}?tab=stopwords")
        if action == "weights":
            return self._save_weights(request, here)
        if action in ("typos", "typos_reset"):
            return self._save_typos(request, f"{here}?tab=typos")
        if not access.has_perm(request, *access.EDIT_SYNONYMS):
            raise PermissionDenied
        synonyms = f"{here}?tab=synonyms"
        found = self._rule(request.POST.get("pk"))
        if action == "delete" and found is not None:
            changes.delete_synonym(found)
            messages.success(request, _("Deleted “%(rule)s”.") % {"rule": found.rule})
            return HttpResponseRedirect(synonyms)
        if action == "toggle" and found is not None:
            on = changes.toggle_synonym(found)
            messages.success(
                request,
                (_("“%(rule)s” is on.") if on else _("“%(rule)s” is off."))
                % {"rule": found.rule},
            )
            return HttpResponseRedirect(synonyms)
        prefix = f"rule-{found.pk}" if found is not None else "new"
        form = SynonymForm(
            request.POST,
            instance=found,
            prefix=prefix,
            index_name=name,
            languages=index_languages.of_index(self.index),
        )
        if form.is_valid():
            saved = form.save()
            messages.success(request, _("Saved “%(rule)s”.") % {"rule": saved.rule})
            return HttpResponseRedirect(synonyms)
        return self._page(request, failed=form, tab="synonyms")

    def _save_typos(self, request: HttpRequest, here: str) -> HttpResponse:
        if not access.has_perm(request, *access.EDIT_TYPOS):
            raise PermissionDenied
        if request.POST.get("action") == "typos_reset":
            try:
                changes.reset_typos(self.index)
            except changes.ChangeError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, _("Typos are forgiven as before again."))
            return HttpResponseRedirect(here)
        form = TyposForm(request.POST, can=self.capabilities())
        if form.is_valid():
            try:
                changes.save_typos(
                    self.index,
                    one_from=form.cleaned_data["one_from"],
                    two_from=form.cleaned_data["two_from"],
                    numbers=form.cleaned_data["numbers"],
                    exact=words(form.cleaned_data.get("exact", "")),
                )
            except changes.ChangeError as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(request, _("Saved the typo rules."))
                return HttpResponseRedirect(here)
        return self._page(request, typos_form=form, tab="typos")

    def _rule(self, pk: Any) -> SynonymRule | None:
        if not str(pk or "").isdigit():
            return None
        return SynonymRule.objects.filter(
            pk=int(pk), index_name__in=("", self.index._meta.name)
        ).first()

    def _save_stopwords(self, request: HttpRequest, here: str) -> HttpResponse:
        if not access.has_perm(request, *access.EDIT_STOPWORDS):
            raise PermissionDenied
        form = StopwordsForm(
            request.POST, languages=index_languages.of_index(self.index)
        )
        form.is_valid()
        name = self.index._meta.name
        kept = [
            changes.save_stopwords(name, words, language)
            for language, words in form.by_language().items()
        ]
        if any(kept):
            messages.success(request, _("Saved the ignored words."))
        else:
            messages.success(
                request,
                _("No words are ignored in %(index)s's own searches now.")
                % {"index": index_title(self.index)},
            )
        return HttpResponseRedirect(here)

    def _weights(self, data: Any = None) -> Any:
        """The main search's fields and weights, as a profile's entries."""
        main = self.index.get_profiles().get(MAIN)
        return ProfileEntries(
            data,
            prefix="weights",
            initial=[
                {"field": e.name, "boost": e.boost, "match": e.match.value}
                for e in (main.entries if main is not None else ())
            ],
            form_kwargs={
                "choices": searchable_choices(self.index),
                "matches": MATCH_CHOICES,
                "keywords": keyword_fields(self.index, self.capabilities()),
            },
        )

    def _save_weights(self, request: HttpRequest, here: str) -> HttpResponse:
        if not access.has_perm(request, *access.EDIT_PROFILES):
            raise PermissionDenied
        weights = self._weights(request.POST)
        if weights.is_valid():
            try:
                changes.save_profile(
                    self.index,
                    MAIN,
                    _entries(weights),
                    **changes.profile_settings_now(self.index, MAIN),
                )
            except changes.ChangeError as exc:
                return self._page(request, weights=weights, weights_error=str(exc))
            messages.success(request, _("Saved the fields' importance."))
            return HttpResponseRedirect(here)
        return self._page(request, weights=weights)

    def _page(
        self,
        request: HttpRequest,
        failed: SynonymForm | None = None,
        tab: str = "",
        weights: Any = None,
        weights_error: str = "",
        typos_form: TyposForm | None = None,
    ) -> HttpResponse:
        context = self.context(request)
        name = self.index._meta.name
        languages = index_languages.of_index(self.index)
        text = request.GET.get("try", "").strip()[:200]
        tried_language = request.GET.get("language", "")
        if languages is None or languages.get(tried_language) is None:
            tried_language = (
                next((found.code for found in languages.languages if found.default), "")
                if languages is not None
                else ""
            )
        # ``?rule=`` starts a rule, e.g. from a search that found nothing.
        started = request.GET.get("rule", "")[:500]
        can = self.capabilities()
        shown_tabs = [
            (key, label) for key, label in TABS if key != "typos" or can.typo_rules
        ]
        tabs = dict(shown_tabs)
        chosen = tab or request.GET.get("tab", "")
        if chosen not in tabs:
            chosen = "synonyms" if started else "weights"
        rules = []
        for rule in SynonymRule.objects.filter(index_name__in=("", name)).order_by(
            "rule"
        ):
            form = (
                failed
                if failed is not None and failed.instance.pk == rule.pk
                else SynonymForm(
                    instance=rule,
                    prefix=f"rule-{rule.pk}",
                    index_name=name,
                    languages=languages,
                )
            )
            rules.append(
                {
                    "rule": rule,
                    "shared": not rule.index_name,
                    "language": index_languages.language_name(rule.language)
                    if rule.language
                    else "",
                    "shown": shown_rule(rule.rule),
                    "form": form,
                    "open": form is failed,
                }
            )
        new = (
            failed
            if failed is not None and not failed.instance.pk
            else SynonymForm(
                prefix="new",
                index_name=name,
                initial={"rule": started},
                languages=languages,
            )
        )
        own = {
            row.language: row for row in StopwordList.objects.filter(index_name=name)
        }
        shared = StopwordList.objects.filter(index_name="", enabled=True)
        own_words = sorted(
            {
                word
                for row in own.values()
                if row.enabled
                for word in stopwords.parse(row.words)
            }
        )
        weights = weights if weights is not None else self._weights()
        profiles = self._profiles()
        typo_rules, typos_from = typo_rules_now(self.index)
        if typos_form is None:
            known = [ENGINE_TYPOS[e] for e in can.engines if e in ENGINE_TYPOS]
            # Unset, the form starts from what the engine does now.
            shown = typo_rules or (Typos(*known[0]) if known else Typos())
            typos_form = TyposForm(
                initial={
                    "one_from": shown.one_from,
                    "two_from": shown.two_from,
                    "numbers": shown.numbers,
                    "exact": "\n".join(sorted(shown.exact)),
                },
                can=can,
            )
        counts = {
            "typos": 0,
            "weights": len(weights.initial or ()),
            "synonyms": len(rules),
            "stopwords": len(own_words),
            "advanced": sum(1 for profile in profiles if profile["key"] != MAIN),
        }
        context.update(
            title=_("Ranking and synonyms · %(index)s")
            % {"index": index_title(self.index)},
            text=text,
            languages=languages,
            tried_language=tried_language,
            explained=rewrites.explain(name, text, tried_language or None)
            if text
            else None,
            moving=moving_rules(
                self.index, console_search(self.index, request).query(text)
            )
            if text
            else [],
            tabs=[
                {
                    "key": key,
                    "label": label,
                    "count": counts[key],
                    "url": f"{self.host.url('relevance', name)}?tab={key}",
                }
                for key, label in shown_tabs
            ],
            chosen_tab=chosen,
            weights=weights,
            weight_rows=self._weight_rows(weights),
            weights_matching=matching_data(
                MATCH_CHOICES, keyword_fields(self.index, self.capabilities())
            ),
            weights_error=weights_error,
            main_url=self.host.url("profile", name, MAIN),
            profiles=[profile for profile in profiles if profile["key"] != MAIN],
            rules=rules,
            new_rule=new,
            new_open=new is failed or bool(started),
            stopwords_form=StopwordsForm(
                initial={
                    "words": own[""].words if "" in own else "",
                    **{
                        f"words_{language}": row.words
                        for language, row in own.items()
                        if language
                    },
                },
                languages=languages,
            ),
            own_stopwords=own_words,
            shared_stopwords=sorted(
                {word for row in shared for word in stopwords.parse(row.words)}
            ),
            can_edit_synonyms=access.has_perm(request, *access.EDIT_SYNONYMS),
            can_edit_stopwords=access.has_perm(request, *access.EDIT_STOPWORDS),
            can_edit_profiles=access.has_perm(request, *access.EDIT_PROFILES),
            can_edit_typos=access.has_perm(request, *access.EDIT_TYPOS),
            typos_form=typos_form,
            typos_from=typos_from,
            typos_by_engine=engine_typos(can.engines),
            typos_unused=not can.typos_everywhere and not forgives_typos(self.index),
            new_profile_url=self.host.url("profile_new", name),
        )
        return self.respond(request, context)

    def _weight_rows(self, weights: Any) -> list[dict[str, Any]]:
        """Each of the main search's fields: its form, and its name in words."""
        labels = dict(searchable_choices(self.index))
        matches = dict(MATCH_CHOICES)
        rows = []
        for form in weights.forms:
            field = form["field"].value() or ""
            match = form["match"].value() or "words"
            keyword = form.keyword
            rows.append(
                {
                    "form": form,
                    "label": labels.get(field, field),
                    "name": field,
                    "keyword": keyword,
                    "match": ""
                    if match == "words" or keyword
                    else matches.get(match, match),
                }
            )
        return rows

    def _profiles(self) -> list[dict[str, Any]]:
        """Each kind of search, the fields it reads, their weights and how
        each matches."""
        fields = self.index.get_fields()
        names = {MAIN: _("The search box"), AUTOCOMPLETE: _("As you type")}
        matches = dict(MATCH_CHOICES)
        saved = set(
            SearchProfile.objects.filter(index_name=self.index._meta.name).values_list(
                "key", flat=True
            )
        )
        keywords = keyword_fields(self.index, self.capabilities())
        found = []
        for key, profile in self.index.get_profiles().items():
            entries = []
            for entry in sorted(profile.entries, key=lambda item: -item.boost):
                declared = fields.get(entry.name)
                shown = (
                    dict(KEYWORD_MATCH_CHOICES) if entry.name in keywords else matches
                )
                entries.append(
                    {
                        "name": entry.name,
                        "label": declared.display_label
                        if declared is not None
                        else entry.name,
                        "boost": entry.boost,
                        "match": ""
                        if entry.match.value == "words" and entry.name not in keywords
                        else shown.get(entry.match.value, entry.match.value),
                    }
                )
            found.append(
                {
                    "key": key,
                    "url": self.host.url("profile", self.index._meta.name, key),
                    "saved": key in saved,
                    "label": profile.label or names.get(key, key),
                    "description": profile.description,
                    "entries": entries,
                }
            )
        return found


class ProfileEntryForm(forms.Form):
    field = forms.ChoiceField(label=gettext_lazy("Field"))
    boost = WeightField(
        label=gettext_lazy("Importance"),
        min_value=0.01,
        initial=1.0,
        widget=WeightInput(attrs={"data-min": "0.5"}),
    )
    match = forms.ChoiceField(
        label=gettext_lazy("Matching"),
        choices=MATCH_CHOICES,
        initial="words",
    )

    def __init__(
        self,
        *args: Any,
        choices: list[tuple[str, str]],
        matches: list[tuple[str, str]],
        keywords: frozenset[str] = frozenset(),
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        field = self.fields["field"]
        assert isinstance(field, forms.ChoiceField)
        field.choices = [("", "—"), *choices]
        match = self.fields["match"]
        assert isinstance(match, forms.ChoiceField)
        match.choices = matches
        self.keyword = self["field"].value() in keywords
        """Whether the row's field is a keyword field, matched by its value."""
        if self.keyword:
            # Offered in words that fit a whole value; any choice is taken.
            match.widget.choices = KEYWORD_MATCH_CHOICES


def match_choices(can: Capabilities, used: set[str]) -> list[tuple[str, Any]]:
    """How a profile's fields can match on the index's engines: "Despite
    typos" only where an engine forgives typos, or where it's already used
    (so the page shows what's saved)."""
    return [
        (value, label)
        for value, label in MATCH_CHOICES
        if value != ProfileField.Match.FUZZY or can.fuzzy or value in used
    ]


ProfileEntries = forms.formset_factory(ProfileEntryForm, extra=0, can_delete=True)


class ProfileMetaForm(forms.Form):
    key = forms.SlugField(
        label=gettext_lazy("Name in the code"),
        max_length=60,
        help_text=gettext_lazy(
            "How your developer and search pages' settings refer to it: lowercase "
            "letters, digits and dashes, e.g. “lookup”."
        ),
    )
    label = forms.CharField(
        label=gettext_lazy("Name"),
        max_length=100,
        required=False,
        help_text=gettext_lazy("What people call it, e.g. “Reference numbers”."),
    )
    description = forms.CharField(
        label=gettext_lazy("Description"),
        max_length=300,
        required=False,
        help_text=gettext_lazy("What it's for, for whoever changes it next."),
    )
    words = forms.ChoiceField(
        label=gettext_lazy("Words a result needs"),
        choices=SearchProfile.Words.choices,
        initial=Words.ANY.value,
        required=False,
        help_text=gettext_lazy(
            "Of the words visitors type, how many a result must contain. “All "
            "but one” keeps a stray word from emptying the results."
        ),
    )
    relax = SwitchField(
        label=gettext_lazy("Leave out words when nothing matches"),
        help_text=gettext_lazy(
            "When no result has enough of the words, search again without the "
            "last one, so “blue linen shirt xl” still shows the blue linen shirts."
        ),
    )

    def __init__(self, *args: Any, can: Capabilities, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # A number or share of the words only where an engine can count
        # them, or where it's saved already (so the page shows it).
        saved = self.initial.get("words")
        words = self.fields["words"]
        assert isinstance(words, forms.ChoiceField)
        words.choices = [
            (value, label)
            for value, label in SearchProfile.Words.choices
            if value in (Words.ANY, Words.ALL) or can.some_words or value == saved
        ]


def searchable_choices(index: Any) -> list[tuple[str, str]]:
    """The fields a profile can read: every searchable one, variants marked."""
    found = []
    # Translated fields once, read in the search's language; and each
    # language's field, for a profile that reads one language.
    fields = {**index.public_fields(), **index.get_fields()}
    for name, declared in fields.items():
        if not declared.searchable:
            continue
        label = declared.display_label
        of = fields.get(declared.variant_of) if declared.variant_of else None
        # A variant's label may name its field already ("Title, sorted").
        if of is not None and not str(label).startswith(str(of.display_label)):
            label = _("%(label)s (another way to match %(of)s)") % {
                "label": label,
                "of": of.display_label,
            }
        found.append((name, str(label)))
    # Two fields of one label are told apart by their names.
    seen: dict[str, int] = {}
    for _name, label in found:
        seen[label] = seen.get(label, 0) + 1
    return [
        (name, f"{label} ({name})" if seen[label] > 1 else label)
        for name, label in found
    ]


class ProfilePage(IndexPage):
    """One kind of search: the fields it reads, their weights and how each
    matches, with its results compared before and after a change."""

    tab = "relevance"
    template_name = "sift/console/profile.html"
    edit_permissions = access.EDIT_PROFILES

    def setup(self, request: HttpRequest, *args: Any, **kwargs: Any) -> None:
        super().setup(request, *args, **kwargs)
        self.key = kwargs.get("key")
        self.matching = ""
        """The rows' ways of matching per kind of field, for the script."""

    def _forms(self, data: Any = None) -> tuple[ProfileMetaForm, Any]:
        choices = searchable_choices(self.index)
        current = self.index.get_profiles().get(self.key) if self.key else None
        saved = (
            SearchProfile.objects.filter(
                index_name=self.index._meta.name, key=self.key
            ).first()
            if self.key
            else None
        )
        meta = ProfileMetaForm(
            data,
            initial={
                "key": self.key or "",
                "label": (saved.label if saved else current.label if current else ""),
                "description": (
                    saved.description
                    if saved
                    else current.description
                    if current
                    else ""
                ),
                "words": (
                    saved.words if saved else current.words.value if current else "any"
                ),
                "relax": saved.relax if saved else bool(current and current.relax),
            },
            can=self.capabilities(),
        )
        if self.key:
            meta.fields["key"].disabled = True
        entries_now = current.entries if current else ()
        initial = [
            {"field": e.name, "boost": e.boost, "match": e.match.value}
            for e in entries_now
        ]
        matches = match_choices(
            self.capabilities(), {e.match.value for e in entries_now}
        )
        entries = ProfileEntries(
            data,
            prefix="entries",
            initial=initial,
            form_kwargs={
                "choices": choices,
                "matches": matches,
                "keywords": keyword_fields(self.index, self.capabilities()),
            },
        )
        self.matching = matching_data(
            matches, keyword_fields(self.index, self.capabilities())
        )
        return meta, entries

    def get(
        self, request: HttpRequest, name: str, key: str | None = None
    ) -> HttpResponse:
        if key and key not in self.index.get_profiles():
            raise Http404(f"{name} has no search profile {key!r}.")
        meta, entries = self._forms()
        return self._page(request, meta, entries)

    def post(
        self, request: HttpRequest, name: str, key: str | None = None
    ) -> HttpResponse:
        here = self.host.url("relevance", name)
        if request.POST.get("action") == "reset" and key:
            try:
                changes.reset_profile(self.index, key)
            except changes.ChangeError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(
                    request,
                    _("%(search)s is as your developer set it up again.")
                    % {"search": self._label(key)},
                )
            return HttpResponseRedirect(here)
        meta, entries = self._forms(request.POST)
        if meta.is_valid() and entries.is_valid():
            chosen = key or meta.cleaned_data["key"]
            try:
                changes.save_profile(
                    self.index,
                    chosen,
                    _entries(entries),
                    label=meta.cleaned_data["label"],
                    description=meta.cleaned_data["description"],
                    words=meta.cleaned_data["words"] or Words.ANY.value,
                    relax=meta.cleaned_data["relax"],
                )
            except changes.ChangeError as exc:
                meta.add_error(None, str(exc))
            else:
                saved_as = meta.cleaned_data["label"] or self._label(chosen)
                messages.success(
                    request, _("Saved “%(search)s”.") % {"search": saved_as}
                )
                return HttpResponseRedirect(here)
        return self._page(request, meta, entries)

    def _label(self, key: str) -> str:
        """What people call the search ``key``: its label, else a name for
        the two every index has, else its key."""
        current = self.index.get_profiles().get(key)
        names = {MAIN: _("The search box"), AUTOCOMPLETE: _("As you type")}
        return (current.label if current is not None else "") or names.get(key, key)

    def _page(
        self, request: HttpRequest, meta: ProfileMetaForm, entries: Any
    ) -> HttpResponse:
        context = self.context(request)
        name = self.index._meta.name
        in_code = self.key in self.index._profiles or self.key in (
            "main",
            "autocomplete",
        )
        label = self._label(self.key) if self.key else _("New kind of search")
        context["crumbs"][-1]["url"] = self.host.url("relevance", name)
        context["crumbs"].append({"label": str(label), "url": ""})
        context.update(
            title=_("%(search)s · %(index)s") % {"search": label, "index": name},
            key=self.key,
            label=label,
            meta=meta,
            entries=entries,
            sample=sample_text(self.index, request),
            meta_open=bool(meta.errors)
            or bool(meta["label"].value() or meta["description"].value())
            and not in_code,
            saved=bool(
                self.key
                and SearchProfile.objects.filter(index_name=name, key=self.key).exists()
            ),
            in_code=in_code,
            can_edit=access.has_perm(request, *access.EDIT_PROFILES),
            back_url=self.host.url("relevance", name),
            preview_url=self.host.url("profile_preview", name),
            matching=self.matching,
        )
        return self.respond(request, context)


def moved(before: dict[str, Any] | None, after: dict[str, Any]) -> None:
    """Mark each result with your changes with how far it moved from where
    it was as saved (``moved``, up is positive), or as ``new`` to the list."""
    if not before or "hits" not in before or "hits" not in after:
        return
    was = {hit["id"]: position for position, hit in enumerate(before["hits"])}
    for position, hit in enumerate(after["hits"]):
        hit["new"] = hit["id"] not in was
        hit["moved"] = was[hit["id"]] - position if hit["id"] in was else 0


def sample_text(index: type[Index], request: HttpRequest) -> str:
    """Text to compare a search's results with before anyone types: what
    visitors search for most, else the first word of a document's title."""
    if apps.is_installed(ANALYTICS):
        from django_sift.contrib.analytics.models import SearchQueryDay

        top = (
            SearchQueryDay.objects.filter(index_name=index._meta.name)
            .exclude(query="")
            .values("query")
            .annotate(total=Sum("searches"))
            .order_by("-total")
            .first()
        )
        if top is not None:
            return top["query"]
    title = title_field(index)
    if title is None:
        return ""
    try:
        results = console_search(index, request).page(1, size=1).execute()
    except (SiftError, ValueError, TypeError):
        return ""
    for hit in results.hits:
        found = words(str(hit.doc._data.get(title) or ""))
        if found:
            return found[0]
    return ""


def _entries(formset: Any) -> list[changes.ProfileEntry]:
    return [
        changes.ProfileEntry(
            form.cleaned_data["field"],
            form.cleaned_data["boost"],
            form.cleaned_data["match"],
        )
        for form in formset.forms
        if form.cleaned_data
        and form.cleaned_data.get("field")
        and not form.cleaned_data.get("DELETE")
    ]


class ProfilePreview(IndexPage):
    """Results for some text with the profile as saved and as edited, side
    by side: an HTML fragment."""

    tab = "relevance"
    template_name = "sift/console/profile_preview.html"
    size = 8

    def post(self, request: HttpRequest, name: str) -> HttpResponse:
        text = request.POST.get("try", "").strip()[:200]
        key = request.POST.get("key") or request.POST.get("profile_key") or ""
        entries = ProfileEntries(
            request.POST,
            prefix="entries",
            form_kwargs={
                "choices": searchable_choices(self.index),
                "matches": MATCH_CHOICES,
            },
        )
        result: dict[str, Any] = {"text": text}
        if text and key and entries.is_valid() and _entries(entries):
            words = request.POST.get("words", "")
            draft = ProfileSettings(
                tuple(
                    Searched(e.field, e.boost, Matching(e.match))
                    for e in _entries(entries)
                ),
                words=words if words in Words else Words.ANY.value,
                relax=on(request.POST.get("relax")),
            )
            existing = key in self.index.get_profiles()
            result["before"] = self._hits(text, key) if existing else None
            with configuration.trying_profile(name, key, draft):
                result["after"] = self._hits(text, key)
            moved(result["before"], result["after"])
        return TemplateResponse(request, self.template_name, {"preview": result})

    def _hits(self, text: str, key: str) -> dict[str, Any]:
        title = title_field(self.index)
        try:
            results = (
                console_search(self.index, self.request)
                .query(text, profile=key)
                .page(1, size=self.size)
                .cache(False)
                .execute()
            )
        except (SiftError, ValueError, TypeError) as exc:
            return {"error": str(exc)}
        return {
            "total": results.total,
            "hits": [
                {
                    "id": hit.id,
                    "title": str(hit.doc._data.get(title) or hit.id)
                    if title
                    else hit.id,
                }
                for hit in results.hits
            ],
        }
