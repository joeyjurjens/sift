"""Value display becomes looks: a row per value and kind of look (label,
colour, image), so kinds come and go without new columns."""

from django.db import migrations, models


def display_to_looks(apps, schema_editor):
    ValueDisplay = apps.get_model("django_sift", "ValueDisplay")
    ValueLook = apps.get_model("django_sift", "ValueLook")
    db = schema_editor.connection.alias
    looks = ValueLook.objects.using(db)
    for row in ValueDisplay.objects.using(db):
        key = {
            "index_name": row.index_name,
            "field_name": row.field_name,
            "value": row.value,
        }
        if row.label:
            looks.create(**key, kind="label", data=row.label)
        if row.swatch:
            looks.create(**key, kind="colour", data=row.swatch.lower())


class Migration(migrations.Migration):
    dependencies = [("django_sift", "0015_form_widget")]

    operations = [
        migrations.CreateModel(
            name="ValueLook",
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
                (
                    "field_name",
                    models.CharField(
                        help_text="The field whose value this is, e.g. “color”.",
                        max_length=100,
                        verbose_name="field",
                    ),
                ),
                (
                    "kind",
                    models.CharField(
                        help_text="What this sets: “label”, “colour”, “image”, or a project's own.",
                        max_length=40,
                        verbose_name="kind",
                    ),
                ),
                (
                    "value",
                    models.CharField(
                        help_text="The value as stored, or a value group's label, e.g. “navy”, “Blue” or “True”.",
                        max_length=200,
                        verbose_name="value",
                    ),
                ),
                (
                    "data",
                    models.CharField(
                        help_text="The look itself: the label's text, a colour like #1e40af, an image's address.",
                        max_length=300,
                        verbose_name="data",
                    ),
                ),
                (
                    "updated_at",
                    models.DateTimeField(auto_now=True, verbose_name="updated"),
                ),
            ],
            options={
                "verbose_name": "value look",
                "verbose_name_plural": "value looks",
                "ordering": ["index_name", "field_name", "kind", "value"],
                "unique_together": {("index_name", "field_name", "kind", "value")},
            },
        ),
        migrations.RunPython(display_to_looks, migrations.RunPython.noop),
        migrations.DeleteModel(name="ValueDisplay"),
    ]
