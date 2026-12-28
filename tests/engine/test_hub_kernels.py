"""The engine copy loads its models without the compute kernels of the Hub."""

from __future__ import annotations

import ast

from ._helpers import copy_root


def _model_loads() -> dict[str, ast.Call]:
    """Each `from_pretrained` call of the copy that does not load a processor.

    The sources are parsed, not imported: the calls sit in code that needs torch.
    """
    root = copy_root()
    return {
        f"{path.relative_to(root).as_posix()}:{node.lineno}": node
        for path in root.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "from_pretrained"
        and not ast.unparse(node.func.value).endswith("Processor")
    }


def test_each_model_load_turns_the_hub_kernels_off() -> None:
    loads = _model_loads()

    # No call at all would leave the check blind.
    assert loads
    assert [
        place
        for place, call in loads.items()
        if not any(
            keyword.arg == "use_kernels"
            and isinstance(keyword.value, ast.Constant)
            and keyword.value.value is False
            for keyword in call.keywords
        )
    ] == []
