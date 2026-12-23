import dataclasses

from django.core.exceptions import ValidationError
from django.test import Client

import pytest

from django_sift import configuration
from django_sift.configuration import changes, drift
from django_sift.models import Analyzer, AnalyzerStep, FieldConfig
from python_sift.backends.base.features import Feature
from python_sift.backends.base.handler import backends
from python_sift.backends.memory import MemoryBackend
from python_sift.text.analysis import PRESETS, Stage
from tests.test_field_configuration import FIELDS, field_data, reload
from tests.testapp.sift import ArticleIndex

pytestmark = pytest.mark.django_db


def test_infix_lengths_are_saved_and_checked_before_replacing_a_recipe():
    saved = changes.save_analyzer(
        "inside", steps=[{"kind": "infixes", "min": 4, "max": 7}]
    )
    assert saved.to_spec().filters[0].options == {"min": 4, "max": 7}
    with pytest.raises(changes.ChangeError, match="Infix lengths"):
        changes.save_analyzer("inside", steps=[{"kind": "infixes", "min": 8, "max": 2}])
    assert saved.to_spec().filters[0].options == {"min": 4, "max": 7}


class ExplainingBackend(MemoryBackend):
    """Stands in for Elasticsearch: tokens are the words, lowercased."""

    field_options = True

    features = dataclasses.replace(
        MemoryBackend.features,
        supported=MemoryBackend.features.supported | {Feature.TEXT_ANALYZERS},
        emulated=MemoryBackend.features.emulated
        - {Feature.TEXT_LANGUAGE, Feature.TEXT_STEMMING},
    )

    def _explain(self, analyzer, text, searching):
        words = tuple(text.split())
        lowered = tuple(word.lower() for word in words)
        stages = [Stage("Words", "", words), Stage("Lowercase", "", lowered)]
        if not searching:
            stages.append(Stage("Prefixes", "", (*lowered, lowered[0][:3])))
        return stages


@pytest.fixture(autouse=True)
def reset():
    yield
    configuration.loader.invalidate()
    backends.close_all()


def prefixes() -> Analyzer:
    analyzer = Analyzer.objects.create(name="typing", label="Typing")
    AnalyzerStep.objects.create(analyzer=analyzer, position=10, kind="lowercase")
    AnalyzerStep.objects.create(
        analyzer=analyzer, position=20, kind="prefixes", minimum=3, maximum=10
    )
    return analyzer


def test_an_analyzer_becomes_the_portable_definition():
    spec = prefixes().to_spec()
    assert spec.name == "typing"
    assert [step.kind for step in spec.filters] == ["lowercase", "prefixes"]
    assert spec.filters[1].options == {"min": 3, "max": 10}
    assert [step.kind for step in spec.search_filters] == ["lowercase"]


def test_fields_get_analyzers_and_changes_need_a_rebuild():
    drift.record_applied(ArticleIndex, "default")
    analyzer = prefixes()
    FieldConfig.objects.create(
        index_name="testapp.article", name="title", analyzer=analyzer
    )
    reload()
    applied = ArticleIndex.get_field("title").analyzer
    assert applied is not None and applied.name == "typing"
    assert drift.Change("title", "changed", ("analyzer",)) in drift.pending_changes(
        ArticleIndex, "default"
    )
    drift.record_applied(ArticleIndex, "default")
    AnalyzerStep.objects.create(analyzer=analyzer, position=5, kind="asciifolding")
    reload()
    assert drift.pending_changes(ArticleIndex, "default"), "editing steps counts"


def test_the_fields_tab_picks_analyzers(analyzing, admin_client: Client):
    prefixes()
    admin_client.post(FIELDS + "title/", field_data("title", analyzer="typing"))
    assert FieldConfig.objects.get(name="title").analyzer.name == "typing"
    page = admin_client.get(FIELDS + "title/").content.decode()
    assert '<option value="typing" selected>Typing</option>' in page


def test_built_in_analyzers_need_no_copy(analyzing, admin_client: Client):
    admin_client.post(FIELDS + "title/", field_data("title", analyzer="names"))
    setting = FieldConfig.objects.get(name="title")
    assert (setting.analyzer, setting.analyzer_preset) == (None, "names")
    reload()
    assert ArticleIndex.get_field("title").analyzer == PRESETS["names"]
    page = admin_client.get(FIELDS + "title/").content.decode()
    assert '<option value="names" selected>Names</option>' in page
    admin_client.post(FIELDS + "title/", field_data("title", analyzer=""))
    assert not FieldConfig.objects.filter(name="title").exists(), (
        "back to the code's: nothing left to store"
    )


def test_built_in_names_are_reserved():
    with pytest.raises(ValidationError, match="built-in analyzer"):
        Analyzer(name="names").full_clean()


def test_presets_fill_the_add_page(admin_client: Client):
    page = admin_client.get(
        "/admin/django_sift/analyzer/add/?preset=search_as_you_type"
    ).content.decode()
    assert 'value="my_search_as_you_type"' in page, "built-in names are taken"
    assert '<option value="prefixes" selected>' in page
    assert "Start from a common recipe:" in page and "What each choice does" in page
    assert "<q>zoe saldana</q> finds <q>Zoë Saldaña</q>" in page


def test_admin_checks_the_infix_range_against_its_default(admin_client):
    page = admin_client.post(
        "/admin/django_sift/analyzer/add/",
        {
            "name": "inside",
            "tokenizer": "standard",
            "steps-TOTAL_FORMS": 1,
            "steps-INITIAL_FORMS": 0,
            "steps-0-position": 10,
            "steps-0-kind": "infixes",
            "steps-0-minimum": 10,
        },
    )
    assert "Infix lengths" in page.content.decode()
    assert not Analyzer.objects.filter(name="inside").exists()


def test_invalid_saved_analyzer_does_not_block_search_or_repairs(admin_client, caplog):
    analyzer = Analyzer.objects.create(name="broken")
    AnalyzerStep.objects.create(analyzer=analyzer, kind="infixes", minimum=10)
    configuration.load()
    assert "Ignoring analyzer broken" in caplog.text
    page = admin_client.get("/admin/django_sift/searchindex/analyzers/")
    assert "broken" in page.content.decode()


def test_the_change_form_links_to_trying_it_in_the_console(admin_client: Client):
    analyzer = prefixes()
    page = admin_client.get(
        f"/admin/django_sift/analyzer/{analyzer.pk}/change/"
    ).content.decode()
    assert f'href="/admin/django_sift/searchindex/analyzers/{analyzer.name}/"' in page
