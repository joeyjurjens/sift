"""Annotations that only work because a dev dependency patched Django.

django-stubs-ext's ``monkeypatch()`` makes Django classes such as
``models.Field`` subscriptable at runtime. django-tasks calls it on import,
so in this workspace ``models.Field[Any, Any]`` in a signature works; in a
project that hasn't imported django-tasks yet, the same module fails to
import. Annotations Python evaluates at import time (signatures, module and
class level, base classes) must not depend on it: use a ``type`` alias,
which is evaluated lazily, or a string.
"""

import ast
import importlib
import pkgutil
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest

PACKAGES = ["django_sift", "django_sift_modelsearch", "django_sift_wagtail"]


def patched_by_stubs(obj: object) -> bool:
    getitem = getattr(obj, "__class_getitem__", None)
    module = getattr(getitem, "__module__", None) or ""
    return module.startswith("django_stubs_ext")


def evaluated_annotations(
    node: ast.AST, in_function: bool = False
) -> Iterator[ast.expr]:
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
            if not in_function:
                arguments = child.args
                for argument in [
                    *arguments.posonlyargs,
                    *arguments.args,
                    *arguments.kwonlyargs,
                    arguments.vararg,
                    arguments.kwarg,
                ]:
                    if argument is not None and argument.annotation is not None:
                        yield argument.annotation
                if child.returns is not None:
                    yield child.returns
            yield from evaluated_annotations(child, in_function=True)
        elif isinstance(child, ast.ClassDef):
            if not in_function:
                yield from child.bases
            yield from evaluated_annotations(child, in_function)
        elif isinstance(child, ast.AnnAssign):
            if not in_function:
                yield child.annotation
        elif isinstance(child, ast.If) and ast.unparse(child.test) == "TYPE_CHECKING":
            continue
        else:
            yield from evaluated_annotations(child, in_function)


def modules() -> Iterator[ModuleType]:
    for name in PACKAGES:
        package = importlib.import_module(name)
        yield package
        for info in pkgutil.walk_packages(package.__path__, f"{name}."):
            yield importlib.import_module(info.name)


@pytest.mark.parametrize("module", list(modules()), ids=lambda module: module.__name__)
def test_annotations_import_without_django_stubs_ext(module: ModuleType) -> None:
    tree = ast.parse(Path(module.__file__ or "").read_text())
    offending = []
    for annotation in evaluated_annotations(tree):
        for node in ast.walk(annotation):
            if not isinstance(node, ast.Subscript):
                continue
            try:
                base = eval(ast.unparse(node.value), vars(module))  # noqa: S307
            except Exception:  # noqa: BLE001 - names only typing can resolve
                continue
            if patched_by_stubs(base):
                offending.append(f"line {node.lineno}: {ast.unparse(node)}")
    assert not offending, offending
