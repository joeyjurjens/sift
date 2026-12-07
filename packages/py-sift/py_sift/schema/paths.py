from collections.abc import Mapping
from typing import Any


def read_path(obj: Any, path: str) -> Any:
    """The value at a dotted ``path`` on ``obj``: attributes or mapping keys
    part by part, ``None`` once a part is missing. A callable at the end is
    called (``get_absolute_url``, a related manager's method), so sources can
    name methods as well as attributes."""
    value = obj
    for part in path.split("."):
        value = (
            value.get(part)
            if isinstance(value, Mapping)
            else getattr(value, part, None)
        )
        if value is None:
            return None
    return value() if callable(value) else value
