"""Changes to how indexes are configured, one module per kind of setting.

The console and the admin write through these, so a change looks the same
wherever it was made, and the admin shows (and can undo) whatever an
assistant did. Saving never touches an engine: a change that needs a
rebuild shows up as pending until one runs.
"""

from django_sift.configuration.changes.analyzers import (
    analyzer_spec,
    analyzer_steps,
    delete_analyzer,
    save_analyzer,
)
from django_sift.configuration.changes.base import NAME, ChangeError, check_name
from django_sift.configuration.changes.fields import (
    FLAGS,
    FieldValues,
    Recipe,
    add_field,
    add_variant,
    can_have_groups,
    checked_buckets,
    checked_groups,
    field_values,
    remove_added_field,
    reset_field,
    resolve_analyzer,
    save_field,
)
from django_sift.configuration.changes.forms import (
    EntryValues,
    Picking,
    add_entry,
    check_rule,
    check_widget,
    checked_widget_options,
    entry_names,
    entry_source,
    entry_values,
    pickings,
    remove_entry,
    save_entry,
    save_picking,
    save_rules,
)
from django_sift.configuration.changes.looks import save_look_sources, save_looks
from django_sift.configuration.changes.profiles import (
    ProfileEntry,
    add_to_profile,
    profile_settings_now,
    reset_profile,
    save_profile,
)
from django_sift.configuration.changes.rewrites import (
    delete_synonym,
    save_stopwords,
    toggle_synonym,
)
from django_sift.configuration.changes.suggestions import (
    check_suggestions,
    decide_suggestion,
    reset_suggestion,
    reset_suggestions,
    save_suggestions,
)
from django_sift.configuration.changes.typos import reset_typos, save_typos

__all__ = [
    "FLAGS",
    "NAME",
    "ChangeError",
    "EntryValues",
    "FieldValues",
    "Picking",
    "ProfileEntry",
    "add_entry",
    "add_field",
    "add_to_profile",
    "profile_settings_now",
    "add_variant",
    "analyzer_spec",
    "analyzer_steps",
    "can_have_groups",
    "check_name",
    "check_rule",
    "check_suggestions",
    "check_widget",
    "checked_buckets",
    "checked_groups",
    "checked_widget_options",
    "decide_suggestion",
    "delete_analyzer",
    "delete_synonym",
    "entry_names",
    "entry_source",
    "entry_values",
    "field_values",
    "pickings",
    "remove_added_field",
    "remove_entry",
    "reset_field",
    "reset_profile",
    "reset_typos",
    "reset_suggestion",
    "reset_suggestions",
    "resolve_analyzer",
    "save_analyzer",
    "save_entry",
    "save_field",
    "save_look_sources",
    "save_looks",
    "save_picking",
    "save_profile",
    "save_typos",
    "save_rules",
    "save_stopwords",
    "save_suggestions",
    "toggle_synonym",
    "Recipe",
]
