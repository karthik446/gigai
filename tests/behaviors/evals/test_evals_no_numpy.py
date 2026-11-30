"""Nothing under ``gigai.evals`` imports numpy: the statistics come from ``gigai_core.stats`` and every eval test runs
with numpy blocked (``conftest._block_numpy``)."""

from __future__ import annotations

import ast
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
EVALS = REPO / "src" / "gigai" / "evals"


def test_nothing_under_gigai_evals_imports_numpy() -> None:
    offenders = []
    for path in sorted(EVALS.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
            modules: list[str] = []
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                modules = [node.module]
            elif isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) in {"__import__", "import_module"}:
                modules = [arg.value for arg in node.args[:1] if isinstance(arg, ast.Constant) and isinstance(arg.value, str)]
            offenders += [f"{path.relative_to(REPO)}:{node.lineno} {name}" for name in modules if name.split(".")[0] == "numpy"]
    assert offenders == []
