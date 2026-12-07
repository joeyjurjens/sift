"""Form fields asking for a span: a period field's days (a stay, a visit),
and a range of moments."""

import datetime as dt

from django.core.exceptions import ImproperlyConfigured

import pytest

import python_sift as sift
from django_sift.forms import DateRangeField, RangeField, SearchForm, form_for
from python_sift import indexing


class Cottages(sift.Index):
    name = sift.TextField(searchable=True)
    available = sift.NestedField(sift.Period)

    class Meta:
        name = "period_forms_cottages"

    @classmethod
    def get_documents(cls):
        return [
            {
                "id": 1,
                "name": "Dune cottage",
                "available": [
                    {"start": dt.date(2027, 7, 1), "end": dt.date(2027, 7, 10)},
                    {"start": dt.date(2027, 8, 1), "end": dt.date(2027, 8, 31)},
                ],
            },
            {
                "id": 2,
                "name": "Forest cottage",
                "available": [
                    {"start": dt.date(2027, 7, 5), "end": dt.date(2027, 7, 20)}
                ],
            },
        ]


class StayForm(SearchForm):
    stay = DateRangeField(Cottages.available)

    class Meta:
        index = Cottages


@pytest.fixture(autouse=True)
def cottages():
    indexing.rebuild(Cottages)
    yield
    indexing.clear(Cottages)


def found(data):
    form = StayForm(data)
    assert form.is_valid(), form.errors
    return sorted(hit.doc.name for hit in form.apply_to(Cottages.search()).execute())


def test_one_period_must_cover_the_stay():
    assert found({"stay_from": "2027-07-06", "stay_to": "2027-07-09"}) == [
        "Dune cottage",
        "Forest cottage",
    ]
    assert found({"stay_from": "2027-07-08", "stay_to": "2027-07-12"}) == [
        "Forest cottage"
    ]
    assert found({"stay_from": "2027-07-08", "stay_to": "2027-08-05"}) == []


def test_one_day_alone_is_that_day():
    assert found({"stay_from": "2027-08-10"}) == ["Dune cottage"]
    assert found({"stay_to": "2027-07-15"}) == ["Forest cottage"]


def test_empty_leaves_the_search_alone():
    assert found({}) == ["Dune cottage", "Forest cottage"]


def test_an_end_before_the_start_is_an_error():
    form = StayForm({"stay_from": "2027-07-09", "stay_to": "2027-07-01"})
    assert not form.is_valid()
    assert "stay" in form.errors


def test_inputs_are_dates_named_for_each_end():
    html = str(StayForm()["stay"])
    assert 'name="stay_from"' in html and 'name="stay_to"' in html
    assert 'type="date"' in html
    assert "first day" in html


def test_needs_a_period_field():
    with pytest.raises(ImproperlyConfigured):
        DateRangeField(Cottages.name)


def test_a_period_shows_as_a_selected_filter():
    form = StayForm({"stay_from": "2027-07-06", "stay_to": "2027-07-09", "q": "x"})
    [chip] = form.selected()
    assert chip.name == "stay" and "2027-07-06" in chip.label
    assert "stay_from" not in chip.params and "q=x" in chip.params


def test_a_period_can_be_removed():
    form = StayForm(
        {"stay_from": "2027-07-06", "stay_to": "2027-07-09", "sift_remove": "stay"}
    )
    assert form.removed and not form.query()
    assert "stay_from" not in form.clear_filters()


def test_a_period_counts_toward_the_filter_limit():
    class OneFilter(SearchForm):
        stay = DateRangeField(Cottages.available)

        class Meta:
            index = Cottages
            max_filters = 0

    form = OneFilter({"stay_from": "2027-07-06"})
    assert not form.is_valid()


def test_a_period_is_described_with_its_inputs():
    described = StayForm({"stay_from": "2027-07-06"}).describe()["stay"]
    assert described["kind"] == "period"
    assert described["names"] == ["stay_from", "stay_to"]
    assert described["values"] == ["2027-07-06", ""]


def test_a_form_made_from_its_params_keeps_the_period():
    remade = form_for(StayForm.params())
    assert isinstance(remade.base_fields["stay"], DateRangeField)


class Sessions(sift.Index):
    starts = sift.DateTimeField(filterable=True)

    class Meta:
        name = "period_forms_sessions"


def test_moments_typed_in_a_form_are_in_the_current_time_zone(settings):
    settings.TIME_ZONE = "Europe/Amsterdam"

    class SessionForm(SearchForm):
        starts = RangeField(Sessions.starts)

        class Meta:
            index = Sessions

    form = SessionForm({"starts_min": "2026-03-01T09:00"})
    assert form.is_valid(), form.errors
    lowest, highest = form.cleaned_data["starts"]
    assert lowest == dt.datetime(2026, 3, 1, 8, tzinfo=dt.UTC)
    assert highest is None
