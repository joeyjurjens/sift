"""The plain words the search console uses for sift's concepts, so every
page names them the same way. Templates say them in their own text; Python
code takes them from here.

======================  ==============================================
In the code             In the console
======================  ==============================================
index                   search index: what visitors search through,
                        e.g. your products
document                item
field                   field: one piece of information on every item
searchable              "Visitors can find items by typing this"
boost, weight           importance (×3)
filterable              "Visitors can narrow results by this"
facet, facetable        filter list: "Show as a filter list with counts"
sortable                "Visitors can sort results by this"
profile                 kind of search; the main one is "the search box"
relevance               ranking
stopwords               ignored words
curation                pinned results
ranking rule            rule that moves results up or down
analyzer                word handling
normalizer, cleaning    "What doesn't matter when comparing"
variant                 extra way to match this field
partition               part (language partitions: an index per language)
backend                 storage: "Stored in Elasticsearch"
rebuild                 rebuild: build the search index again from your
                        site's items
update                  refresh items
setup                   prepare the storage
code (from code)        default, as your developer set it up
======================  ==============================================
"""

from django.utils.translation import gettext_lazy as _

OVERVIEW = _("Overview")
TRY_A_SEARCH = _("Try a search")
FIELDS = _("Fields")
SEARCH_PAGES = _("Search pages")
RANKING = _("Ranking and synonyms")
MOVED = _("Move up or down")
PINNED = _("Pinned results")
INSIGHTS = _("Insights")
WORD_HANDLING = _("Word handling")
SEARCH_INDEXES = _("Search indexes")

FIELD_USES = {
    "searchable": (
        _("Visitors can find items by typing this"),
        _(
            "Words typed in the search box are looked for in this field. With a "
            "title, typing “rome” finds the items with “Rome” in their title."
        ),
    ),
    "filterable": (
        _("Visitors can narrow results by this"),
        _(
            "Search pages can show only the items with a chosen value, such as "
            "only one brand, or only the articles in Travel."
        ),
    ),
    "facetable": (
        _("Show as a filter list with counts"),
        _(
            "Search pages list its values with how many items have each, such "
            "as “Travel (12)”, for visitors to tick."
        ),
    ),
    "sortable": (
        _("Visitors can sort results by this"),
        _(
            "Results can be put in its order, such as newest first or lowest price first."
        ),
    ),
}
"""What each yes/no use of a field means for visitors: its label and help."""

FIELD_USE_CHIPS = {
    "searchable": _("Search box"),
    "filterable": _("Narrowing"),
    "facetable": _("Filter list"),
    "sortable": _("Sorting"),
}
"""The same uses, as the fields list's short chips."""

JOBS = {
    "setup": (
        _("Prepare storage"),
        _("Creates the place the items are stored in, if it's missing. Safe to run."),
    ),
    "update": (
        _("Refresh items"),
        _(
            "Reads every item from your site again and saves it, in place. "
            "Searches keep working meanwhile."
        ),
    ),
    "rebuild": (
        _("Rebuild"),
        _(
            "Builds the search index again from your site's items, then switches "
            "over at once. Needed for settings marked “applies after a rebuild”."
        ),
    ),
    "clear": (
        _("Remove all items"),
        _("Empties the search index: searches find nothing until it's rebuilt."),
    ),
}
"""The jobs an index can run: the button's words and what it does."""

STORED_SETTINGS = {
    "type": _("type"),
    "many": _("one value or several"),
    "searchable": FIELD_USE_CHIPS["searchable"],
    "filterable": FIELD_USE_CHIPS["filterable"],
    "facetable": FIELD_USE_CHIPS["facetable"],
    "sortable": FIELD_USE_CHIPS["sortable"],
    "language": _("language"),
    "analyzer": _("word handling"),
    "normalizer": _("what doesn't matter when comparing"),
    "options": _("search engine options"),
    "attribute": _("where its value comes from"),
    "grouping": _("value groups"),
}
"""The settings that change what's stored for a field, as the list of
changes waiting for a rebuild names them."""

STORAGE_MISSING = _(
    "The search index hasn't been built here yet. Rebuild it to fill it with "
    "your site's items."
)
STORAGE_ERROR = _(
    "The search engine gave an error when asked about this index, so its "
    "searches may fail too."
)
