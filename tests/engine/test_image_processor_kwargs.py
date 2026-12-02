"""Each image processor of the copy on the bare mixin declares `valid_kwargs`.

`ImageProcessingMixin.from_dict` reads `cls.valid_kwargs`, and only
`BaseImageProcessor` declares it. Without the attribute, a processor fails when
a model loads, which the fast layer never does, so this test reads the source.
"""

from __future__ import annotations

import ast

from ._helpers import copy_root

_MIXIN = "ImageProcessingMixin"
_ATTRIBUTE = "valid_kwargs"


def _base_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _declares(cls: ast.ClassDef, attribute: str) -> bool:
    for statement in cls.body:
        if isinstance(statement, ast.Assign):
            targets = statement.targets
        elif isinstance(statement, ast.AnnAssign):
            targets = [statement.target]
        else:
            continue
        if any(isinstance(t, ast.Name) and t.id == attribute for t in targets):
            return True
    return False


def _mixin_classes() -> dict[str, ast.ClassDef]:
    root = copy_root()
    classes: dict[str, ast.ClassDef] = {}
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and _MIXIN in map(_base_name, node.bases):
                classes[f"{path.relative_to(root).as_posix()}:{node.name}"] = node
    return classes


def test_mixin_image_processors_declare_valid_kwargs() -> None:
    classes = _mixin_classes()
    assert classes
    missing = sorted(
        name for name, cls in classes.items() if not _declares(cls, _ATTRIBUTE)
    )
    assert missing == []
