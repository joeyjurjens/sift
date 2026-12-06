"""FieldSetting and AddedField become one model, FieldConfig: a field of the
code with the admin's settings over it, or a field the admin added from an
attribute source."""

import django.db.models.deletion
from django.db import migrations, models

import django_sift.models

COMMON = (
    "searchable",
    "filterable",
    "facetable",
    "sortable",
    "boost",
    "language",
    "analyzer_id",
    "analyzer_preset",
    "label",
    "groups",
    "options",
)


def merge(apps, schema_editor):
    FieldSetting = apps.get_model("django_sift", "FieldSetting")
    AddedField = apps.get_model("django_sift", "AddedField")
    FieldConfig = apps.get_model("django_sift", "FieldConfig")
    db = schema_editor.connection.alias
    configs = FieldConfig.objects.using(db)
    for row in FieldSetting.objects.using(db):
        configs.create(
            index_name=row.index_name,
            name=row.field_name,
            origin="code",
            code_defaults=row.code_defaults,
            **{name: getattr(row, name) for name in COMMON},
        )
    for row in AddedField.objects.using(db):
        configs.create(
            index_name=row.index_name,
            name=row.name,
            origin="attribute",
            source=row.source,
            key=row.key,
            type=row.type,
            many=row.many,
            enabled=row.enabled,
            **{name: getattr(row, name) for name in COMMON},
        )


def split(apps, schema_editor):
    FieldSetting = apps.get_model("django_sift", "FieldSetting")
    AddedField = apps.get_model("django_sift", "AddedField")
    FieldConfig = apps.get_model("django_sift", "FieldConfig")
    db = schema_editor.connection.alias
    for row in FieldConfig.objects.using(db):
        values = {name: getattr(row, name) for name in COMMON}
        if row.origin == "code":
            FieldSetting.objects.using(db).create(
                index_name=row.index_name,
                field_name=row.name,
                code_defaults=row.code_defaults,
                **values,
            )
        else:
            for flag in ("searchable", "filterable", "facetable", "sortable"):
                values[flag] = bool(values[flag])
            values["boost"] = values["boost"] or 1.0
            AddedField.objects.using(db).create(
                index_name=row.index_name,
                name=row.name,
                source=row.source,
                key=row.key,
                type=row.type,
                many=row.many,
                enabled=row.enabled,
                **values,
            )


class Migration(migrations.Migration):
    dependencies = [
        ("django_sift", "0020_search_query_days"),
    ]

    operations = [
        migrations.CreateModel(
            name="FieldConfig",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("index_name", models.CharField(max_length=200, verbose_name="index")),
                ("name", models.CharField(max_length=200, verbose_name="name")),
                (
                    "origin",
                    models.CharField(
                        default="code", max_length=20, verbose_name="origin"
                    ),
                ),
                (
                    "source",
                    models.CharField(
                        blank=True, max_length=100, verbose_name="attribute source"
                    ),
                ),
                (
                    "key",
                    models.CharField(
                        blank=True, max_length=200, verbose_name="attribute"
                    ),
                ),
                (
                    "type",
                    models.CharField(blank=True, max_length=20, verbose_name="type"),
                ),
                (
                    "many",
                    models.BooleanField(default=False, verbose_name="several values"),
                ),
                (
                    "searchable",
                    models.BooleanField(
                        blank=True, null=True, verbose_name="searchable"
                    ),
                ),
                (
                    "filterable",
                    models.BooleanField(
                        blank=True, null=True, verbose_name="filterable"
                    ),
                ),
                (
                    "facetable",
                    models.BooleanField(
                        blank=True, null=True, verbose_name="facetable"
                    ),
                ),
                (
                    "sortable",
                    models.BooleanField(blank=True, null=True, verbose_name="sortable"),
                ),
                (
                    "boost",
                    models.FloatField(blank=True, null=True, verbose_name="boost"),
                ),
                (
                    "language",
                    models.CharField(
                        blank=True, max_length=10, verbose_name="language"
                    ),
                ),
                (
                    "analyzer_preset",
                    models.CharField(
                        blank=True, max_length=40, verbose_name="built-in analyzer"
                    ),
                ),
                (
                    "label",
                    models.CharField(blank=True, max_length=100, verbose_name="label"),
                ),
                (
                    "groups",
                    models.JSONField(
                        blank=True,
                        default=list,
                        validators=[django_sift.models.validate_groups],
                        verbose_name="value groups",
                    ),
                ),
                (
                    "options",
                    models.JSONField(
                        blank=True, default=dict, verbose_name="engine options"
                    ),
                ),
                ("enabled", models.BooleanField(default=True, verbose_name="enabled")),
                (
                    "code_defaults",
                    models.JSONField(
                        default=dict,
                        editable=False,
                        verbose_name="code defaults when saved",
                    ),
                ),
                (
                    "updated_at",
                    models.DateTimeField(auto_now=True, verbose_name="updated"),
                ),
                (
                    "analyzer",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to="django_sift.analyzer",
                        verbose_name="analyzer",
                    ),
                ),
            ],
            options={
                "verbose_name": "field configuration",
                "verbose_name_plural": "field configurations",
                "ordering": ["index_name", "name"],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("index_name", "name"), name="sift_field_config_unique"
                    )
                ],
            },
        ),
        migrations.AlterField(
            model_name="fieldconfig",
            name="analyzer",
            field=models.ForeignKey(
                blank=True,
                help_text="For text fields, on engines with custom analysis (Elasticsearch, OpenSearch, Solr): your analyzer for how the text becomes tokens. Empty: the built-in one below, the language's or the code's. Needs a rebuild.",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to="django_sift.analyzer",
                verbose_name="analyzer",
            ),
        ),
        migrations.AlterField(
            model_name="fieldconfig",
            name="analyzer_preset",
            field=models.CharField(
                blank=True,
                choices=django_sift.models._preset_choices,
                help_text="A built-in analyzer, used as it is, when no analyzer of your own is chosen above: e.g. “Names”, so accents don't matter. Needs a rebuild.",
                max_length=40,
                verbose_name="built-in analyzer",
            ),
        ),
        migrations.AlterField(
            model_name="fieldconfig",
            name="boost",
            field=models.FloatField(
                blank=True,
                help_text="For text fields: how much a match here weighs against other fields, e.g. 3 for a title. Empty keeps the code's (1 for added fields). Applies at once.",
                null=True,
                verbose_name="boost",
            ),
        ),
        migrations.AlterField(
            model_name="fieldconfig",
            name="code_defaults",
            field=models.JSONField(
                default=dict,
                editable=False,
                help_text="For the code's fields: what the code said when this was last saved, to notice when the code changes under the settings.",
                verbose_name="code defaults when saved",
            ),
        ),
        migrations.AlterField(
            model_name="fieldconfig",
            name="enabled",
            field=models.BooleanField(
                default=True,
                help_text="For added fields: turn the field off without deleting it. Adding or removing a field takes effect for documents after a rebuild.",
                verbose_name="enabled",
            ),
        ),
        migrations.AlterField(
            model_name="fieldconfig",
            name="facetable",
            field=models.BooleanField(
                blank=True,
                help_text="Whether the field's values can be counted as a facet (and shown as one in search forms). Leave empty to keep what the code says (shown as the default). Changing it may need a rebuild, which the index's page tells you.",
                null=True,
                verbose_name="facetable",
            ),
        ),
        migrations.AlterField(
            model_name="fieldconfig",
            name="filterable",
            field=models.BooleanField(
                blank=True,
                help_text="Whether searches can be filtered by this field. Leave empty to keep what the code says (shown as the default). Changing it may need a rebuild, which the index's page tells you.",
                null=True,
                verbose_name="filterable",
            ),
        ),
        migrations.AlterField(
            model_name="fieldconfig",
            name="groups",
            field=models.JSONField(
                blank=True,
                default=list,
                help_text='For keyword fields: raw values shown as one facet value, e.g. “navy”, “marine blue” and “sky blue” as “Blue”. Each is {"label": …, "values": […], "contains": […]}: exact values, then words a value contains. Values in no group stay as they are. Needs a rebuild.',
                validators=[django_sift.models.validate_groups],
                verbose_name="value groups",
            ),
        ),
        migrations.AlterField(
            model_name="fieldconfig",
            name="index_name",
            field=models.CharField(
                help_text="The search index the field belongs to.",
                max_length=200,
                verbose_name="index",
            ),
        ),
        migrations.AlterField(
            model_name="fieldconfig",
            name="key",
            field=models.CharField(
                blank=True,
                help_text="For added fields: the attribute to read from the source, e.g. “color”. The index's fields page lists the attributes found in its documents.",
                max_length=200,
                verbose_name="attribute",
            ),
        ),
        migrations.AlterField(
            model_name="fieldconfig",
            name="label",
            field=models.CharField(
                blank=True,
                help_text="The name people see, e.g. a facet's heading on the search page. Empty keeps the code's label, or the field's name.",
                max_length=100,
                verbose_name="label",
            ),
        ),
        migrations.AlterField(
            model_name="fieldconfig",
            name="language",
            field=models.CharField(
                blank=True,
                choices=django_sift.models._language_choices,
                help_text="For text fields: the language whose stemming and stopwords apply, on engines that analyse text per language. Empty keeps the code's. Needs a rebuild.",
                max_length=10,
                verbose_name="language",
            ),
        ),
        migrations.AlterField(
            model_name="fieldconfig",
            name="many",
            field=models.BooleanField(
                default=False,
                help_text="For added fields: whether a document can have several values (e.g. several colors). Such fields can't be sorted on.",
                verbose_name="several values",
            ),
        ),
        migrations.AlterField(
            model_name="fieldconfig",
            name="name",
            field=models.CharField(
                help_text="The field's name in the index (sub-fields like “author.name”). An added field's is lowercase letters, digits and underscores, e.g. “color”, and can't be a name the code uses.",
                max_length=200,
                verbose_name="name",
            ),
        ),
        migrations.AlterField(
            model_name="fieldconfig",
            name="options",
            field=models.JSONField(
                blank=True,
                default=dict,
                help_text='Settings per engine, for experts, merged over the code\'s: e.g. {"elasticsearch": {"analyzer": "my_analyzer"}}. Needs a rebuild.',
                verbose_name="engine options",
            ),
        ),
        migrations.AlterField(
            model_name="fieldconfig",
            name="origin",
            field=models.CharField(
                choices=[
                    ("code", "Defined in code"),
                    ("attribute", "Read from an attribute source"),
                ],
                default="code",
                help_text="Where the field comes from: the index's code, or an attribute source, added here.",
                max_length=20,
                verbose_name="origin",
            ),
        ),
        migrations.AlterField(
            model_name="fieldconfig",
            name="searchable",
            field=models.BooleanField(
                blank=True,
                help_text="Whether search text is matched against this field. Leave empty to keep what the code says (shown as the default). Changing it may need a rebuild, which the index's page tells you.",
                null=True,
                verbose_name="searchable",
            ),
        ),
        migrations.AlterField(
            model_name="fieldconfig",
            name="sortable",
            field=models.BooleanField(
                blank=True,
                help_text="Whether results can be sorted by this field. Leave empty to keep what the code says (shown as the default). Changing it may need a rebuild, which the index's page tells you.",
                null=True,
                verbose_name="sortable",
            ),
        ),
        migrations.AlterField(
            model_name="fieldconfig",
            name="source",
            field=models.CharField(
                blank=True,
                help_text="For added fields: where the values come from, one of the index's attribute sources declared in its code (e.g. a JSON field or an attribute table).",
                max_length=100,
                verbose_name="attribute source",
            ),
        ),
        migrations.AlterField(
            model_name="fieldconfig",
            name="type",
            field=models.CharField(
                blank=True,
                choices=[
                    ("keyword", "Keyword: exact values (colors, brands, sizes)"),
                    ("text", "Text: words to search in"),
                    ("integer", "Whole number"),
                    ("float", "Number with decimals"),
                    ("decimal", "Exact decimal (prices)"),
                    ("boolean", "Yes/no"),
                    ("date", "Date"),
                    ("datetime", "Date and time"),
                ],
                help_text="For added fields: how values are stored and compared. Values that don't fit (text in a number field) are left out of that document.",
                max_length=20,
                verbose_name="type",
            ),
        ),
        migrations.RunPython(merge, split),
        migrations.DeleteModel(name="FieldSetting"),
        migrations.DeleteModel(name="AddedField"),
    ]
