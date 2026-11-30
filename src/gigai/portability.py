"""Read-only authority and portability checks for G23.

This module never writes a workpad, installs a capability, or consults a
network.  It verifies that the live active-version pointer is the pointer
published by the one journal child that accepted the Gig, then validates the
optional capability-manifest reference and proposal lineage from sealed Git
history.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import subprocess
from typing import Any, Mapping

from gigai_core.canonical import (
    canonical_json_bytes,
    digest_imported_bytes,
    parse_json_bytes,
)
from .canonical_ids import (
    parse_json_front_matter,
)
from .validators import validate_serialized_contract


class PortabilityError(ValueError):
    """A G23 authority or portability invariant failed closed."""

    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class PortabilityResult:
    outcome: str
    sealed_commit: str
    publication_commit: str
    pointer: Mapping[str, Any]
    capability_manifest: Mapping[str, Any] | None


@dataclass(frozen=True)
class ProposalLineage:
    gig_id: str
    proposal_ids: tuple[str, ...]
    proposals: tuple[Mapping[str, Any], ...]


def export_definition(*, workpad: Path, destination: Path):
    """Export only portable Scout definition material.

    Kept as a thin compatibility seam so callers that already use the
    portability module do not accidentally reach the private-transfer format.
    """
    from .private_transfer import export_definition as _export_definition

    return _export_definition(workpad=workpad, destination=destination)


def import_definition(*, archive: Path, destination: Path):
    """Import a definition archive into a new, non-existing destination."""
    from .private_transfer import import_definition as _import_definition

    return _import_definition(archive=archive, destination=destination)


def backup_private(*, workpad: Path, destination: Path, project_id: str | None = None, gig_id: str | None = None, selected_paths: Any = None):
    """Explicitly create the separate private Scout transfer format."""
    from .private_transfer import backup_private as _backup_private

    return _backup_private(workpad=workpad, destination=destination, project_id=project_id, gig_id=gig_id, selected_paths=selected_paths)


def restore_private(*, archive: Path, destination: Path, expected_project_id: str | None = None, expected_gig_id: str | None = None):
    """Restore a private transfer into a new destination after full validation."""
    from .private_transfer import restore_private as _restore_private

    return _restore_private(archive=archive, destination=destination, expected_project_id=expected_project_id, expected_gig_id=expected_gig_id)


def bind_restored_private(*, restored: Path, home_root: Path, requested_target: Path, project_id: str, gig_id: str):
    """Explicitly bind restored history to a fresh local journal substrate."""
    from .private_transfer import bind_restored_private as _bind_restored_private

    return _bind_restored_private(
        restored=restored,
        home_root=home_root,
        requested_target=requested_target,
        project_id=project_id,
        gig_id=gig_id,
    )


def read_scout_source_snapshot(*, workpad: Path, project_id: str, gig_id: str, inventory_ref: Mapping[str, object]):
    """Read inert Scout source members from one authenticated journal head."""
    from .sdk import hooks

    _read_scout_source_snapshot = hooks.get("read_source_snapshot")

    return _read_scout_source_snapshot(
        workpad=workpad,
        project_id=project_id,
        gig_id=gig_id,
        inventory_ref=inventory_ref,
    )


def verify_active_version_portability(workpad: Path) -> PortabilityResult:
    """Verify the live pointer against its sealed publication and manifest."""

    root = workpad.expanduser().resolve(strict=False)
    pointer_path = root / "manifests" / "active-gig-version.json"
    if pointer_path.is_symlink():
        raise PortabilityError("active-version pointer is not a regular file", code="refused_unsealed_pointer")
    if not pointer_path.is_file():
        tags = tuple(value for value in _git(root, "tag", "--list", "gig-v[0-9]*").stdout.splitlines() if value)
        if len(tags) != 1:
            raise PortabilityError("missing active-version pointer has no unambiguous approval tag", code="refused_unsealed_pointer")
        sealed_commit = _git(root, "rev-parse", "--verify", tags[0]).stdout.strip()
        if not _publication_children(root, sealed_commit):
            raise PortabilityError("active-version pointer has not been published", code="refused_unpublished_pointer")
        raise PortabilityError("published active-version pointer is missing", code="refused_unsealed_pointer")
    live_bytes = pointer_path.read_bytes()
    if validate_serialized_contract("active-gig-version-v2.schema.json", live_bytes).valid:
        live_v2 = parse_json_bytes(live_bytes)
        if not isinstance(live_v2, dict):
            raise PortabilityError("active-version pointer is not an object", code="refused_unsealed_pointer")
        sealed_commit = _required_string(live_v2, "journal_commit", "refused_unsealed_pointer")
        tag = _required_string(live_v2, "journal_tag", "refused_unsealed_pointer")
        _require_approval_tag(root, tag, sealed_commit)
        raise PortabilityError(
            "graph-selected active versions are inspection-only for G23 portability",
            code="unsupported_schema_version",
        )
    _require_schema("active-gig-version.schema.json", live_bytes, "refused_unsealed_pointer")
    live = parse_json_bytes(live_bytes)
    if not isinstance(live, dict):
        raise PortabilityError("active-version pointer is not an object", code="refused_unsealed_pointer")
    sealed_commit = _required_string(live, "journal_commit", "refused_unsealed_pointer")
    tag = _required_string(live, "journal_tag", "refused_unsealed_pointer")
    _require_approval_tag(root, tag, sealed_commit)

    publication_commits = _publication_children(root, sealed_commit)
    if not publication_commits:
        raise PortabilityError("active-version pointer has not been published", code="refused_unpublished_pointer")
    if len(publication_commits) != 1:
        raise PortabilityError("active-version pointer has ambiguous publication", code="refused_ambiguous_publication")
    publication_commit = publication_commits[0]
    sealed_pointer = _git_bytes(root, "show", f"{publication_commit}:manifests/active-gig-version.json")
    _require_schema("active-gig-version.schema.json", sealed_pointer, "refused_unsealed_pointer")
    if canonical_json_bytes(live) != canonical_json_bytes(parse_json_bytes(sealed_pointer)):
        raise PortabilityError("live active-version pointer differs from sealed publication", code="refused_unsealed_pointer")

    reference = live.get("capability_manifest")
    if reference is None:
        return PortabilityResult("reported_non_portable", sealed_commit, publication_commit, live, None)
    manifest_bytes = _read_referenced_manifest(root, reference)
    _require_schema("capability-manifest.schema.json", manifest_bytes, "refused_digest_mismatch")
    manifest = parse_json_bytes(manifest_bytes)
    _validate_manifest_binding(manifest, live.get("gig_id"))
    return PortabilityResult("verified_portable", sealed_commit, publication_commit, live, manifest)


def resolve_proposal_lineage(
    workpad: Path, *, approved_proposal_id: str, gig_id: str, sealed_commit: str
) -> ProposalLineage:
    """Resolve the complete proposal chain using only ancestors of sealed_commit."""

    root = workpad.expanduser().resolve(strict=False)
    proposals = _historical_proposals(root, sealed_commit)
    current = approved_proposal_id
    seen: set[str] = set()
    ordered: list[Mapping[str, Any]] = []
    while True:
        if current in seen:
            raise PortabilityError("proposal lineage contains a cycle", code="refused_cycle")
        seen.add(current)
        proposal = proposals.get(current)
        if proposal is None:
            raise PortabilityError("proposal lineage parent is missing from sealed history", code="refused_missing_parent")
        if proposal.get("gig_id") != gig_id:
            raise PortabilityError("proposal lineage crosses Gig identities", code="refused_cross_gig_lineage")
        ordered.append(proposal)
        parent = proposal.get("parent_proposal_id")
        if parent is None:
            if proposal.get("kind") != "create":
                raise PortabilityError("proposal lineage does not terminate at a create proposal", code="refused_lineage_authority")
            break
        if not isinstance(parent, str):
            raise PortabilityError("proposal lineage parent is malformed", code="refused_missing_parent")
        current = parent
    return ProposalLineage(gig_id, tuple(item["proposal_id"] for item in ordered), tuple(ordered))


def _publication_children(root: Path, sealed_commit: str) -> tuple[str, ...]:
    result = _git(root, "rev-list", "--all", "--children")
    try:
        sealed_proposal = parse_json_bytes(
            _git_bytes(root, "show", f"{sealed_commit}:manifests/gig-proposal.json")
        )
    except (OSError, subprocess.CalledProcessError, ValueError) as exc:
        raise PortabilityError(
            "sealed approval proposal is unavailable",
            code="refused_ambiguous_publication",
        ) from exc
    if not isinstance(sealed_proposal, Mapping):
        raise PortabilityError(
            "sealed approval proposal is malformed",
            code="refused_ambiguous_publication",
        )
    expected_proposal_id = sealed_proposal.get("proposal_id")
    expected_gig_id = sealed_proposal.get("gig_id")
    matches: list[str] = []
    for line in result.stdout.splitlines():
        parts = line.split()
        if not parts or parts[0] != sealed_commit:
            continue
        for child in parts[1:]:
            names = _git(root, "show", "--format=", "--name-only", child).stdout.splitlines()
            handoffs = [name for name in names if name.startswith("handoffs/") and name.endswith(".txt")]
            if len(handoffs) != 1 or "manifests/active-gig-version.json" not in names:
                continue
            metadata, _body = parse_json_front_matter(
                _git_bytes(root, "show", f"{child}:{handoffs[0]}")
            )
            if metadata.get("transition") != "gig_accepted":
                continue
            if metadata.get("previous_journal_commit") != sealed_commit:
                raise PortabilityError(
                    "publication child has an inconsistent handoff parent",
                    code="refused_ambiguous_publication",
                )
            try:
                pointer_bytes = _git_bytes(
                    root, "show", f"{child}:manifests/active-gig-version.json"
                )
                _require_schema(
                    "active-gig-version.schema.json",
                    pointer_bytes,
                    "refused_ambiguous_publication",
                )
                pointer = parse_json_bytes(pointer_bytes)
                if (
                    not isinstance(pointer, Mapping)
                    or pointer.get("journal_commit") != sealed_commit
                    or pointer.get("approved_proposal_id") != expected_proposal_id
                    or pointer.get("gig_id") != expected_gig_id
                    or metadata.get("gig_id") != expected_gig_id
                ):
                    raise PortabilityError(
                        "publication child pointer names another approval",
                        code="refused_ambiguous_publication",
                    )
                child_tag = pointer.get("journal_tag")
                if not isinstance(child_tag, str):
                    raise PortabilityError(
                        "publication child pointer has no tag",
                        code="refused_ambiguous_publication",
                    )
                resolved_tag = _git(root, "rev-parse", "--verify", child_tag, check=False)
                if resolved_tag.returncode != 0 or resolved_tag.stdout.strip() != sealed_commit:
                    raise PortabilityError(
                        "publication child pointer tag names another approval",
                        code="refused_ambiguous_publication",
                    )
            except PortabilityError:
                raise
            except (OSError, subprocess.CalledProcessError, ValueError) as exc:
                raise PortabilityError(
                    "publication child pointer is inconsistent",
                    code="refused_ambiguous_publication",
                ) from exc
            matches.append(child)
    return tuple(sorted(set(matches)))


def _require_approval_tag(root: Path, tag: str, sealed_commit: str) -> None:
    resolved_tag = _git(root, "rev-parse", "--verify", tag, check=False)
    if resolved_tag.returncode != 0 or resolved_tag.stdout.strip() != sealed_commit:
        raise PortabilityError(
            "active-version tag does not resolve to journal_commit",
            code="refused_unsealed_pointer",
        )


def _historical_proposals(root: Path, sealed_commit: str) -> dict[str, Mapping[str, Any]]:
    result = _git(root, "rev-list", "--reverse", sealed_commit)
    found: dict[str, Mapping[str, Any]] = {}
    for commit in result.stdout.splitlines():
        probe = _git(root, "cat-file", "-e", f"{commit}:manifests/gig-proposal.json", check=False)
        if probe.returncode != 0:
            continue
        payload = parse_json_bytes(_git_bytes(root, "show", f"{commit}:manifests/gig-proposal.json"))
        if not isinstance(payload, dict) or not isinstance(payload.get("proposal_id"), str):
            raise PortabilityError("historical proposal is malformed", code="refused_lineage_authority")
        _require_schema("gig-proposal.schema.json", canonical_json_bytes(payload), "refused_lineage_authority")
        found[payload["proposal_id"]] = payload
    return found


def _read_referenced_manifest(root: Path, reference: object) -> bytes:
    if not isinstance(reference, Mapping):
        raise PortabilityError("capability_manifest is not an artifact reference", code="refused_unbound_manifest")
    path_value = reference.get("path")
    if not isinstance(path_value, str) or path_value.startswith("/") or "\\" in path_value or ".." in Path(path_value).parts:
        raise PortabilityError("capability manifest path is unsafe", code="refused_unsafe_path")
    path = root / path_value
    try:
        path.resolve(strict=False).relative_to(root)
    except ValueError as exc:
        raise PortabilityError("capability manifest path escapes workpad", code="refused_unsafe_path") from exc
    if path.is_symlink() or not path.is_file():
        raise PortabilityError("capability manifest path is not a regular file", code="refused_unsafe_path")
    payload = path.read_bytes()
    if reference.get("content_sha256") != digest_imported_bytes(payload) or reference.get("size_bytes") != len(payload):
        raise PortabilityError("capability manifest bytes differ from the pointer", code="refused_digest_mismatch")
    return payload


def _validate_manifest_binding(manifest: object, gig_id: object) -> None:
    if not isinstance(manifest, Mapping) or manifest.get("gig_id") != gig_id:
        raise PortabilityError("capability manifest belongs to another Gig", code="refused_unbound_manifest")


def _require_schema(schema_name: str, payload: bytes, code: str) -> None:
    if not validate_serialized_contract(schema_name, payload).valid:
        raise PortabilityError(f"{schema_name} validation failed", code=code)


def _required_string(payload: Mapping[str, Any], key: str, code: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise PortabilityError(f"{key} is missing", code=code)
    return value


def _git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", os.fspath(root), *args],
        capture_output=True,
        text=True,
        check=check,
        shell=False,
        env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"},
    )


def _git_bytes(root: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", "-C", os.fspath(root), *args],
        capture_output=True,
        check=True,
        shell=False,
        env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"},
    ).stdout


__all__ = ["PortabilityError", "PortabilityResult", "ProposalLineage", "resolve_proposal_lineage", "verify_active_version_portability"]
