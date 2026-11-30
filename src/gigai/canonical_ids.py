"""Entity identifiers, JSON front matter, and version selection for GigAI.

The canonical bytes and digests these helpers build on live in
``gigai_core.canonical``; this module owns only the gigai-side contracts:
entity ID prefixes, deterministic and generated IDs, the ``---gigai-json``
front-matter format, and Gig/schema version resolution.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Collection
from enum import StrEnum
from typing import Any

from gigai_core.canonical import (
    SAFE_INTEGER_MAX,
    CanonicalizationError,
    ExactBytesRequiredError,
    canonical_json_bytes,
    canonicalize_owned_text,
    parse_json_bytes,
    sha256_hex,
)


ID_COLLISION_RETRIES = 3
ENTITY_ID = re.compile(
    r"^(?P<prefix>project|gig|gp|graph|graph_set|graph_selection|goal|edge|run|run_plan|handoff|inv|learning|improve_manifest|draft_manifest|occurrence|comparison|package|ref|input|record|revision|operation|layout|checkpoint|receipt|task_context)_"
    r"(?P<uuid>[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-"
    r"[89ab][0-9a-f]{3}-[0-9a-f]{12})$"
)
FRONT_MATTER_OPEN = b"---gigai-json\n"
FRONT_MATTER_CLOSE = b"---\n"


class InvalidFrontMatterError(CanonicalizationError):
    code = "invalid_front_matter"


class DigestMismatchError(CanonicalizationError):
    code = "digest_mismatch"


class InvalidIdentifierError(CanonicalizationError):
    code = "invalid_identifier"


class IdentifierCollisionError(InvalidIdentifierError):
    code = "identifier_collision"


class InvalidVersionError(CanonicalizationError):
    code = "invalid_version"


class VersionNotApprovedError(InvalidVersionError):
    code = "version_not_approved"


class InconsistentActiveVersionError(InvalidVersionError):
    code = "inconsistent_active_version"


class UnsupportedSchemaVersionError(InvalidVersionError):
    code = "unsupported_schema_version"


class EntityPrefix(StrEnum):
    PROJECT = "project"
    GIG = "gig"
    GIG_PROPOSAL = "gp"
    GRAPH = "graph"
    GRAPH_SET = "graph_set"
    GRAPH_SELECTION = "graph_selection"
    GOAL = "goal"
    EDGE = "edge"
    RUN = "run"
    RUN_PLAN = "run_plan"
    HANDOFF = "handoff"
    INVOCATION = "inv"
    LEARNING = "learning"
    IMPROVEMENT_MANIFEST = "improve_manifest"
    DRAFT_MANIFEST = "draft_manifest"
    DISCOVERY_MANIFEST = "discovery_manifest"
    OCCURRENCE = "occurrence"
    COMPARISON = "comparison"
    PACKAGE = "package"
    REFERENCE = "ref"
    RUN_INPUT = "input"
    RECORD = "record"
    REVISION = "revision"
    OPERATION = "operation"
    LAYOUT = "layout"
    CHECKPOINT = "checkpoint"
    RECEIPT = "receipt"
    TASK_CONTEXT = "task_context"


def _sha256_digest(data: bytes) -> str:
    return "sha256:" + sha256_hex(data)


def derive_deterministic_id(prefix: str, value: Any) -> str:
    """Derive a canonical UUIDv4-shaped ID from a canonical JSON value."""

    if type(prefix) is not str or not re.fullmatch(r"[a-z][a-z0-9_]*", prefix):
        raise InvalidIdentifierError("identifier prefix is invalid")
    raw = bytearray(bytes.fromhex(sha256_hex(canonical_json_bytes(value)))[:16])
    raw[6] = (raw[6] & 0x0F) | 0x40
    raw[8] = (raw[8] & 0x3F) | 0x80
    return f"{prefix}_{uuid.UUID(bytes=bytes(raw))}"


def render_json_front_matter(metadata: dict[str, Any], body: str) -> bytes:
    """Render canonical JSON front matter and a normalized owned-text body."""

    if type(metadata) is not dict:
        raise InvalidFrontMatterError("front matter metadata must be a JSON object")
    body_bytes = canonicalize_owned_text(body)
    expected = _sha256_digest(body_bytes)
    if metadata.get("body_sha256") != expected:
        raise DigestMismatchError(
            "body_sha256 does not match canonical GigAI-owned body bytes"
        )
    return (
        FRONT_MATTER_OPEN
        + canonical_json_bytes(metadata)
        + b"\n"
        + FRONT_MATTER_CLOSE
        + body_bytes
    )


def parse_json_front_matter(document: bytes) -> tuple[dict[str, Any], bytes]:
    """Parse front matter and require exact canonical metadata and body bytes."""

    if type(document) is not bytes:
        raise ExactBytesRequiredError("front-matter document must be exact bytes")
    if not document.startswith(FRONT_MATTER_OPEN):
        raise InvalidFrontMatterError("missing GigAI JSON front-matter opener")
    metadata_start = len(FRONT_MATTER_OPEN)
    metadata_end = document.find(b"\n" + FRONT_MATTER_CLOSE, metadata_start)
    if metadata_end < 0:
        raise InvalidFrontMatterError("missing GigAI JSON front-matter closer")

    metadata_bytes = document[metadata_start:metadata_end]
    metadata = parse_json_bytes(metadata_bytes)
    if type(metadata) is not dict:
        raise InvalidFrontMatterError("front matter must be a JSON object")
    if canonical_json_bytes(metadata) != metadata_bytes:
        raise InvalidFrontMatterError("front matter is not canonical JSON")

    body = document[metadata_end + 1 + len(FRONT_MATTER_CLOSE) :]
    try:
        body_text = body.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise InvalidFrontMatterError("front-matter body is not UTF-8") from exc
    if canonicalize_owned_text(body_text) != body:
        raise InvalidFrontMatterError(
            "front-matter body is not canonical GigAI-owned text"
        )
    if metadata.get("body_sha256") != _sha256_digest(body):
        raise DigestMismatchError("front-matter body digest does not match")
    return metadata, body


def validate_entity_id(
    value: str,
    *,
    expected_prefix: EntityPrefix | None = None,
) -> str:
    """Require a known prefix and canonical lowercase RFC 9562 UUIDv4 text."""

    if type(value) is not str:
        raise InvalidIdentifierError("entity ID must be a string")
    match = ENTITY_ID.fullmatch(value)
    if match is None:
        raise InvalidIdentifierError(
            "entity ID must use a known prefix and lowercase UUIDv4"
        )
    actual_prefix = EntityPrefix(match.group("prefix"))
    if expected_prefix is not None and actual_prefix is not expected_prefix:
        raise InvalidIdentifierError(
            f"expected {expected_prefix.value!r} entity ID, got {actual_prefix.value!r}"
        )
    parsed = uuid.UUID(match.group("uuid"))
    if parsed.version != 4 or str(parsed) != match.group("uuid"):
        raise InvalidIdentifierError("entity ID UUID must be canonical lowercase UUIDv4")
    return value


def generate_entity_id(
    prefix: EntityPrefix,
    *,
    is_persisted: Callable[[str], bool],
    uuid_factory: Callable[[], uuid.UUID] = uuid.uuid4,
) -> str:
    """Generate an ID, allowing three collision regenerations before failure.

    ``is_persisted`` must check both the authoritative workpad and the local
    registry before first persistence.
    """

    if type(prefix) is not EntityPrefix:
        raise InvalidIdentifierError("entity prefix must be an EntityPrefix")
    for _ in range(ID_COLLISION_RETRIES + 1):
        generated = uuid_factory()
        if type(generated) is not uuid.UUID or generated.version != 4:
            raise InvalidIdentifierError("UUID factory must return UUIDv4 values")
        candidate = f"{prefix.value}_{generated}"
        validate_entity_id(candidate, expected_prefix=prefix)
        if not is_persisted(candidate):
            return candidate
    raise IdentifierCollisionError(
        "entity ID collided after three regeneration attempts"
    )


def _positive_version(value: Any, *, field: str) -> int:
    if type(value) is not int or not 1 <= value <= SAFE_INTEGER_MAX:
        raise InvalidVersionError(
            f"{field} must be a positive interoperable-range integer"
        )
    return value


def resolve_gig_version(
    requested_version: int | None,
    *,
    active_version: int,
    approved_versions: Collection[int],
) -> int:
    """Resolve an explicit approved version or the explicit active pointer.

    Strings such as ``"latest"`` are invalid. Ordering of filenames,
    timestamps, IDs, or collection members never selects authority.
    """

    active = _positive_version(active_version, field="active_version")
    approved = frozenset(
        _positive_version(version, field="approved version")
        for version in approved_versions
    )
    if active not in approved:
        raise InconsistentActiveVersionError(
            "active_version does not name an approved Gig version"
        )
    if requested_version is None:
        return active
    requested = _positive_version(requested_version, field="requested_version")
    if requested not in approved:
        raise VersionNotApprovedError(
            "requested_version does not name an approved Gig version"
        )
    return requested


def require_supported_schema_version(
    version: str,
    *,
    supported_versions: Collection[str],
) -> str:
    """Accept only an exact schema version explicitly supported by a reader."""

    if type(version) is not str or version not in frozenset(supported_versions):
        raise UnsupportedSchemaVersionError(
            "serialized contract uses an unsupported schema version"
        )
    return version


__all__ = [
    "ENTITY_ID",
    "FRONT_MATTER_CLOSE",
    "FRONT_MATTER_OPEN",
    "ID_COLLISION_RETRIES",
    "DigestMismatchError",
    "EntityPrefix",
    "IdentifierCollisionError",
    "InconsistentActiveVersionError",
    "InvalidFrontMatterError",
    "InvalidIdentifierError",
    "InvalidVersionError",
    "UnsupportedSchemaVersionError",
    "VersionNotApprovedError",
    "derive_deterministic_id",
    "generate_entity_id",
    "parse_json_front_matter",
    "render_json_front_matter",
    "require_supported_schema_version",
    "resolve_gig_version",
    "validate_entity_id",
]
