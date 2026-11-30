"""Compatibility re-export of the pre-0.4 ``gigai.canonical`` surface.

This module exists for installed gig content and the bundled Scout assets under ``gigai/scout/data`` (copied
byte-for-byte into gig homes, so their ``from gigai.canonical import ...`` lines cannot change without moving
every content digest). New code imports ``gigai_core.canonical`` (bytes, digests) or ``gigai.canonical_ids``
(entity ids, front matter, versions) directly; nothing in this repository outside ``scout/data`` imports this
module, and ``tests/behaviors/integrity_canonical/test_canonical_compat_surface.py`` keeps it that way.
"""

from __future__ import annotations

from gigai_core.canonical import (
    MEMBER_NAME,
    SAFE_INTEGER_MAX,
    CanonicalizationError,
    DuplicateJsonMemberError,
    ExactBytesRequiredError,
    InvalidCanonicalValueError,
    InvalidJsonError,
    InvalidOwnedTextError,
    canonical_json_bytes,
    canonical_json_digest,
    canonicalize_owned_text,
    digest_imported_bytes,
    digest_owned_text,
    parse_json_bytes,
    sha256_file_hex,
    sha256_hex,
)

from .canonical_ids import (
    ENTITY_ID,
    FRONT_MATTER_CLOSE,
    FRONT_MATTER_OPEN,
    ID_COLLISION_RETRIES,
    DigestMismatchError,
    EntityPrefix,
    IdentifierCollisionError,
    InconsistentActiveVersionError,
    InvalidFrontMatterError,
    InvalidIdentifierError,
    InvalidVersionError,
    UnsupportedSchemaVersionError,
    VersionNotApprovedError,
    derive_deterministic_id,
    generate_entity_id,
    parse_json_front_matter,
    render_json_front_matter,
    require_supported_schema_version,
    resolve_gig_version,
    validate_entity_id,
)

__all__ = [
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
]
