from __future__ import annotations

import ast
from pathlib import Path


PRODUCT_ROOT = Path(__file__).parents[3] / "src" / "gigai"
CANONICAL_IDS_MODULE = PRODUCT_ROOT / "canonical_ids.py"
# Owned by gigai_core.canonical since 0.4.0: no gigai module may define or re-implement them.
CORE_CANONICAL_API_NAMES = {
    "canonical_json_bytes",
    "canonical_json_digest",
    "canonicalize_owned_text",
    "digest_imported_bytes",
    "digest_owned_text",
}
# Owned by gigai.canonical_ids: no second gigai module may define them.
CANONICAL_IDS_API_NAMES = {
    "parse_json_front_matter",
    "render_json_front_matter",
}


def test_no_product_module_implements_sha256() -> None:
    """Every digest gigai writes comes from gigai_core.canonical: no module (canonical_ids included)

    imports hashlib or calls a ``.sha256`` method.
    """
    violations: list[str] = []
    for path in PRODUCT_ROOT.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = (
                    [alias.name for alias in node.names]
                    if isinstance(node, ast.Import)
                    else [node.module or ""]
                )
                if any(name == "hashlib" or name.startswith("hashlib.") for name in names):
                    violations.append(f"{path.relative_to(PRODUCT_ROOT)} imports hashlib")
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "sha256"
            ):
                violations.append(f"{path.relative_to(PRODUCT_ROOT)} calls sha256")
    assert violations == []


def test_no_product_module_defines_canonical_api() -> None:
    violations: list[str] = []
    for path in PRODUCT_ROOT.rglob("*.py"):
        owned_here = CANONICAL_IDS_API_NAMES if path == CANONICAL_IDS_MODULE else set()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name in (CORE_CANONICAL_API_NAMES | CANONICAL_IDS_API_NAMES) - owned_here
            ):
                violations.append(f"{path.relative_to(PRODUCT_ROOT)} defines {node.name}")
    assert violations == []
