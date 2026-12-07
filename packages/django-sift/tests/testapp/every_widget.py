"""A public search page with every facet widget on it, for the
accessibility checks: rentals with a pool, a region and a rating."""

from typing import Any

import django_sift as sift
from django_sift.forms import FacetField, QueryField, RangeField, SearchForm, SortField
from django_sift.views import SearchView
from python_sift import params


class RentalIndex(sift.Index):
    name = sift.TextField()
    pool = sift.BooleanField(filterable=True, facetable=True)
    region = sift.KeywordField(filterable=True, facetable=True)
    rating = sift.IntegerField(filterable=True, facetable=True, sortable=True)

    class Meta:
        name = "testapp.rentals"

    @classmethod
    def get_documents(cls) -> list[dict[str, Any]]:
        return [
            {
                "id": 1,
                "name": "Dune cottage",
                "pool": True,
                "region": "coast",
                "rating": 5,
            },
            {
                "id": 2,
                "name": "Forest cabin",
                "pool": False,
                "region": "woods",
                "rating": 3,
            },
            {
                "id": 3,
                "name": "Harbour flat",
                "pool": False,
                "region": "coast",
                "rating": 4,
            },
        ]


class EveryWidgetForm(SearchForm):
    q = QueryField()
    pool = FacetField(RentalIndex.pool, widget="toggle")
    region = FacetField(RentalIndex.region, widget="checkboxes")
    region_list = FacetField(RentalIndex.region, widget="dropdown", label="Region")
    rating = FacetField(
        param=params.Buckets(
            RentalIndex.rating,
            [params.Band("4 stars & up", 4), params.Band("2 stars & up", 2)],
        ),
        widget="stars",
    )
    rating_range = RangeField(RentalIndex.rating, label="Rating between")
    sort = SortField(
        {
            "relevance": ("Relevance", sift.score.desc()),
            "rating": ("Best rated", RentalIndex.rating.desc()),
        }
    )

    class Meta:
        index = RentalIndex


class EveryWidgetView(SearchView):
    form_class = EveryWidgetForm
    template_name = "testapp/every_widget.html"
