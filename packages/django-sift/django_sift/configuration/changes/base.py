"""What every kind of change shares."""

import re

NAME = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
"""Names the admin gives fields, entries and profiles: safe in every engine."""


class ChangeError(ValueError):
    """A change that can't be made, said so it can be fixed."""


def check_name(name: str, subject: str = "A name") -> None:
    if not NAME.match(name):
        raise ChangeError(
            f"{subject} is lowercase letters, digits and underscores, starting "
            "with a letter."
        )
