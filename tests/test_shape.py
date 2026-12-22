"""No function of the hub grows past 200 lines again: what one does must fit on a few screens."""
import ast
from pathlib import Path

import hub


def test_no_function_is_longer_than_200_lines():
    long = []
    for path in Path(hub.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.end_lineno - node.lineno >= 200:
                long.append(f"{path.name}: {node.name} {node.end_lineno - node.lineno + 1}")
    assert long == []
