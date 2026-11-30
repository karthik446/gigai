"""`gigai.canonical` is a re-export shim for installed gig content; in-repo code never imports it.

Installed gigs and the bundled Scout assets under `src/gigai/scout/data` (copied byte-for-byte into gig homes,
so their import lines are part of the content digests) still do `from gigai.canonical import ...`. The shim must
expose every public name the 0.3.5 module (commit 7183033b) exposed, as the very objects now living in
`gigai_core.canonical` or `gigai.canonical_ids`, and nothing else in `src/gigai/` or `tests/` may import it.
"""

from __future__ import annotations

import ast
from pathlib import Path

import gigai.canonical
import gigai.canonical_ids
import gigai_core.canonical

REPO = Path(__file__).resolve().parents[3]
SRC = REPO / "src"
PRODUCT_ROOT = SRC / "gigai"
TESTS = REPO / "tests"
SCOUT_DATA = PRODUCT_ROOT / "scout" / "data"
SHIM = "gigai.canonical"
#: Files allowed to import the shim outside `scout/data`: the shim itself and this test.
ALLOWED = frozenset({PRODUCT_ROOT / "canonical.py", Path(__file__).resolve()})

#: Every public name 7183033b's `src/gigai/canonical.py` defined (constants, exceptions, enum, functions).
BASE_PUBLIC_NAMES = frozenset(
    {
        "ENTITY_ID",
        "FRONT_MATTER_CLOSE",
        "FRONT_MATTER_OPEN",
        "ID_COLLISION_RETRIES",
        "MEMBER_NAME",
        "SAFE_INTEGER_MAX",
        "CanonicalizationError",
        "DigestMismatchError",
        "DuplicateJsonMemberError",
        "EntityPrefix",
        "ExactBytesRequiredError",
        "IdentifierCollisionError",
        "InconsistentActiveVersionError",
        "InvalidCanonicalValueError",
        "InvalidFrontMatterError",
        "InvalidIdentifierError",
        "InvalidJsonError",
        "InvalidOwnedTextError",
        "InvalidVersionError",
        "UnsupportedSchemaVersionError",
        "VersionNotApprovedError",
        "canonical_json_bytes",
        "canonical_json_digest",
        "canonicalize_owned_text",
        "derive_deterministic_id",
        "digest_imported_bytes",
        "digest_owned_text",
        "generate_entity_id",
        "parse_json_bytes",
        "parse_json_front_matter",
        "render_json_front_matter",
        "require_supported_schema_version",
        "resolve_gig_version",
        "sha256_file_hex",
        "sha256_hex",
        "validate_entity_id",
    }
)


def _module_name(path: Path) -> str:
    """Dotted module name of a file under `src/` (the package itself for `__init__.py`)."""

    parts = path.relative_to(SRC).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _shim_imports(path: Path) -> list[str]:
    """Names (or `*`/module) each import of `gigai.canonical` in `path` pulls in; empty when it never imports it."""

    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    package = _module_name(path) if path.is_relative_to(SRC) else ""
    if path.is_relative_to(SRC) and path.name != "__init__.py":
        package = package.rpartition(".")[0]
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names if alias.name == SHIM]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.split(".")[: len(package.split(".")) - (node.level - 1)] if package else []
                module = ".".join([*base, node.module] if node.module else base)
            else:
                module = node.module or ""
            if module == SHIM:
                names += [alias.name for alias in node.names]
            elif module == "gigai" and any(alias.name == "canonical" for alias in node.names):
                names.append("canonical")
    return names


def test_shim_exposes_every_base_public_name_as_the_moved_object() -> None:
    assert set(gigai.canonical.__all__) == BASE_PUBLIC_NAMES
    assert len(gigai.canonical.__all__) == len(BASE_PUBLIC_NAMES)
    for name in sorted(BASE_PUBLIC_NAMES):
        home = gigai_core.canonical if name in gigai_core.canonical.__all__ else gigai.canonical_ids
        assert name in home.__all__, name
        assert getattr(gigai.canonical, name) is getattr(home, name), name
    assert set(gigai_core.canonical.__all__) & set(gigai.canonical_ids.__all__) == set()


def test_only_scout_data_imports_the_shim() -> None:
    offenders = sorted(
        str(path.relative_to(REPO))
        for root in (PRODUCT_ROOT, TESTS)
        for path in root.rglob("*.py")
        if path not in ALLOWED and not path.is_relative_to(SCOUT_DATA) and _shim_imports(path)
    )
    assert offenders == []


def test_scout_data_imports_only_resolvable_public_names() -> None:
    imported = {name for path in SCOUT_DATA.rglob("*.py") for name in _shim_imports(path)}
    assert imported, "the bundled Scout assets import gigai.canonical; the shim exists for them"
    assert "*" not in imported and "canonical" not in imported
    assert imported <= BASE_PUBLIC_NAMES
    assert all(hasattr(gigai.canonical, name) for name in imported)
