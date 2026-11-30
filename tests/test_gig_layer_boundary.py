"""The gig layer (`gigai.gigs`, `gigai.sdk`, `gigai.steps`) imports only gigai_core, the standard library,

gigai's declared third-party dependencies and itself (DESIGN §6.1). Every gigai-internal import it still has
is listed in KNOWN_EDGES with the packet that removes it: a new edge fails (a), a removed edge must leave the
table (b). Measured over every import statement, including `TYPE_CHECKING` blocks and function bodies.
"""

from __future__ import annotations

import ast
import re
import sys
import tomllib
from importlib.metadata import packages_distributions
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"
LAYER = ("gigai.gigs", "gigai.sdk", "gigai.steps")

# (module, imported module, reason, packet that removes the edge)
KNOWN_EDGES: tuple[tuple[str, str, str, str], ...] = (
    ("gigai.gigs.check", "gigai.setup", "default_home_root for the checked gig's home", "G4b"),
    ("gigai.gigs.loader", "gigai.cli", "reads core's root command names to detect verb clashes", "G4b"),
    ("gigai.gigs.loader", "gigai.evals.verbs", "mounts the `eval` verbs under each gig", "G4b"),
    ("gigai.gigs.loader", "gigai.setup", "default_home_root when no --home is given", "G4b"),
    ("gigai.sdk", "gigai.evals.contracts", "re-exports Score/Scorer/Postprocess to gig authors (kept: Q2 keeps the SDK score types gigai-owned)", "G4b"),
    ("gigai.sdk", "gigai.evals.records", "re-exports the eval record types to gig authors", "G3/G4b"),
    ("gigai.sdk.budget", "gigai.secrets_store", "key presence lookup for the gig's declared keys", "G2"),
    ("gigai.sdk.budget", "gigai.credentials", "alias resolver and credential errors", "G2"),
    ("gigai.sdk.budget", "gigai.model_execution", "InvocationBudget for capped calls", "G2"),
    ("gigai.sdk.budget", "gigai.secrets_catalog", "KNOWN_SERVICES for key validation", "G2"),
    ("gigai.sdk.budget", "gigai.config", "CredentialReference for the resolver", "G2"),
    ("gigai.sdk.context", "gigai.adapters.port", "InvocationResult type of ctx.model", "G2"),
    ("gigai.sdk.context", "gigai.evals.records", "trace/replay records written by ctx", "G3/G4b"),
    ("gigai.sdk.store", "gigai.evals.records", "evals_db_path for the gig's eval store", "G3/G4b"),
    ("gigai.steps", "gigai.adapters.port", "InvocationResult, RetryPolicy, REQUEST_SETTINGS", "G2"),
    ("gigai.steps", "gigai.adapters.factory", "resolve_model_adapter for a step's target", "G2"),
    ("gigai.steps", "gigai.model_call", "invoke_bounded runs the model call", "G2"),
    ("gigai.steps", "gigai.model_targets", "resolve_model_target for a step's target", "G2"),
    ("gigai.steps", "gigai.config", "load_config / GigAIConfig / ConfigurationError", "G2/G4b"),
    ("gigai.steps", "gigai.evals.records", "Dataset/RunRecord/PromptRef written per step run", "G3/G4b"),
)


def _layer_files() -> list[Path]:
    files = [SRC / "gigai" / "steps.py"]
    for package in ("gigs", "sdk"):
        files.extend(sorted((SRC / "gigai" / package).rglob("*.py")))
    return files


def _module_name(path: Path) -> str:
    parts = path.relative_to(SRC).with_suffix("").parts
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _is_module(dotted: str) -> bool:
    base = SRC.joinpath(*dotted.split("."))
    return base.with_suffix(".py").is_file() or (base / "__init__.py").is_file()


def _imports(path: Path) -> set[str]:
    """Every module imported by ``path`` (a `from X import name` resolves to X.name when name is a module)."""
    module = _module_name(path)
    package = module if path.name == "__init__.py" else module.rpartition(".")[0]
    targets: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
        if isinstance(node, ast.Import):
            targets.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                parts = package.split(".")[: len(package.split(".")) - node.level + 1]
                base = ".".join(parts + ([node.module] if node.module else []))
            else:
                base = node.module or ""
            for alias in node.names:
                candidate = f"{base}.{alias.name}"
                targets.add(candidate if _is_module(candidate) else base)
    return targets


def _declared_import_names() -> set[str]:
    with PYPROJECT.open("rb") as handle:
        dependencies = tomllib.load(handle)["project"]["dependencies"]
    dists = {re.sub(r"[-_.]+", "-", re.match(r"[A-Za-z0-9._-]+", line).group(0)).lower() for line in dependencies}
    return {
        import_name
        for import_name, providers in packages_distributions().items()
        if any(re.sub(r"[-_.]+", "-", provider).lower() in dists for provider in providers)
    }


def _in_layer(target: str) -> bool:
    return any(target == root or target.startswith(root + ".") for root in LAYER)


def _measure() -> tuple[set[tuple[str, str]], list[str]]:
    """(gigai-internal edges leaving the layer, imports of anything not allowed at all)."""
    allowed_third_party = _declared_import_names()
    edges: set[tuple[str, str]] = set()
    foreign: list[str] = []
    for path in _layer_files():
        module = _module_name(path)
        for target in _imports(path):
            top = target.split(".")[0]
            if top in sys.stdlib_module_names or top == "gigai_core" or _in_layer(target):
                continue
            if top == "gigai":
                edges.add((module, target))
            elif top not in allowed_third_party:
                foreign.append(f"{module} imports {target}")
    return edges, foreign


def test_gig_layer_imports_only_core_stdlib_declared_dependencies_and_itself() -> None:
    _edges, foreign = _measure()
    assert foreign == []


def test_gig_layer_internal_edges_are_exactly_the_known_table() -> None:
    edges, _foreign = _measure()
    known = {(module, imported) for module, imported, _reason, _packet in KNOWN_EDGES}
    unexpected = sorted(edges - known)
    stale = sorted(known - edges)
    assert unexpected == [], f"new gigai-internal edges from the gig layer: {unexpected}"
    assert stale == [], f"KNOWN_EDGES rows no longer present (remove them): {stale}"


def test_gig_layer_never_imports_scout() -> None:
    edges, _foreign = _measure()
    assert [edge for edge in edges if edge[1].split(".")[:2] == ["gigai", "scout"]] == []
    assert [row for row in KNOWN_EDGES if row[1].startswith("gigai.scout")] == []
