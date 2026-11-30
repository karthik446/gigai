from __future__ import annotations

import uuid

import pytest

from gigai_core.canonical import ExactBytesRequiredError, digest_owned_text
from gigai.canonical_ids import (
    DigestMismatchError,
    EntityPrefix,
    IdentifierCollisionError,
    InconsistentActiveVersionError,
    InvalidFrontMatterError,
    InvalidIdentifierError,
    InvalidVersionError,
    UnsupportedSchemaVersionError,
    VersionNotApprovedError,
    generate_entity_id,
    parse_json_front_matter,
    render_json_front_matter,
    require_supported_schema_version,
    resolve_gig_version,
    validate_entity_id,
)


def test_front_matter_round_trip_uses_canonical_body_digest() -> None:
    body = "Run paused for operator review.\r\n"
    body_digest = digest_owned_text(body)
    metadata = {
        "body_sha256": body_digest,
        "run_id": "run_77777777-7777-4777-8777-777777777777",
        "schema_version": "1.0",
    }
    document = render_json_front_matter(metadata, body)
    parsed_metadata, parsed_body = parse_json_front_matter(document)
    assert parsed_metadata == metadata
    assert parsed_body == b"Run paused for operator review.\n"


def test_front_matter_render_rejects_body_digest_mismatch() -> None:
    with pytest.raises(DigestMismatchError) as raised:
        render_json_front_matter({"body_sha256": "sha256:" + "0" * 64}, "body")
    assert raised.value.code == "digest_mismatch"


@pytest.mark.parametrize(
    ("document", "error"),
    [
        (b"body\n", InvalidFrontMatterError),
        (b"---gigai-json\n{}\nbody\n", InvalidFrontMatterError),
        (b"---gigai-json\n[]\n---\nbody\n", InvalidFrontMatterError),
        (
            b'---gigai-json\n{"schema_version": "1.0"}\n---\nbody\n',
            InvalidFrontMatterError,
        ),
        (
            b'---gigai-json\n{"body_sha256":"sha256:'
            + b"0" * 64
            + b'","schema_version":"1.0"}\n---\nbody\r\n',
            InvalidFrontMatterError,
        ),
        (
            b'---gigai-json\n{"body_sha256":"sha256:'
            + b"0" * 64
            + b'","schema_version":"1.0"}\n---\n\xff',
            InvalidFrontMatterError,
        ),
        (
            b'---gigai-json\n{"body_sha256":"sha256:'
            + b"0" * 64
            + b'","schema_version":"1.0"}\n---\nbody\n',
            DigestMismatchError,
        ),
    ],
)
def test_malformed_front_matter_fails_with_typed_error(
    document: bytes,
    error: type[Exception],
) -> None:
    with pytest.raises(error):
        parse_json_front_matter(document)


def test_front_matter_parser_requires_exact_bytes() -> None:
    with pytest.raises(ExactBytesRequiredError):
        parse_json_front_matter("document")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("prefix", "identifier"),
    [
        (EntityPrefix.PROJECT, "project_123e4567-e89b-42d3-a456-426614174000"),
        (EntityPrefix.GIG, "gig_123e4567-e89b-42d3-a456-426614174001"),
        (EntityPrefix.GIG_PROPOSAL, "gp_123e4567-e89b-42d3-a456-426614174002"),
        (EntityPrefix.GRAPH, "graph_123e4567-e89b-42d3-a456-426614174003"),
        (EntityPrefix.GOAL, "goal_123e4567-e89b-42d3-a456-426614174004"),
        (EntityPrefix.EDGE, "edge_123e4567-e89b-42d3-a456-426614174005"),
        (EntityPrefix.RUN, "run_123e4567-e89b-42d3-a456-426614174006"),
        (EntityPrefix.HANDOFF, "handoff_123e4567-e89b-42d3-a456-426614174007"),
        (EntityPrefix.INVOCATION, "inv_123e4567-e89b-42d3-a456-426614174008"),
    ],
)
def test_all_documented_entity_id_prefixes_are_accepted(
    prefix: EntityPrefix,
    identifier: str,
) -> None:
    assert validate_entity_id(identifier, expected_prefix=prefix) == identifier


@pytest.mark.parametrize(
    "identifier",
    [
        "G00",
        "run_123E4567-E89B-42D3-A456-426614174006",
        "run_123e4567-e89b-72d3-a456-426614174006",
        "unknown_123e4567-e89b-42d3-a456-426614174006",
    ],
)
def test_noncanonical_entity_ids_are_rejected(identifier: str) -> None:
    with pytest.raises(InvalidIdentifierError) as raised:
        validate_entity_id(identifier)
    assert raised.value.code == "invalid_identifier"


def test_entity_id_expected_prefix_is_enforced() -> None:
    with pytest.raises(InvalidIdentifierError):
        validate_entity_id(
            "run_123e4567-e89b-42d3-a456-426614174006",
            expected_prefix=EntityPrefix.GOAL,
        )


def test_entity_id_generation_retries_three_collisions() -> None:
    values = iter(
        [
            uuid.UUID("123e4567-e89b-42d3-a456-426614174000"),
            uuid.UUID("123e4567-e89b-42d3-a456-426614174001"),
            uuid.UUID("123e4567-e89b-42d3-a456-426614174002"),
            uuid.UUID("123e4567-e89b-42d3-a456-426614174003"),
        ]
    )
    checked: list[str] = []

    def is_persisted(candidate: str) -> bool:
        checked.append(candidate)
        return len(checked) <= 3

    generated = generate_entity_id(
        EntityPrefix.RUN,
        is_persisted=is_persisted,
        uuid_factory=lambda: next(values),
    )
    assert generated == "run_123e4567-e89b-42d3-a456-426614174003"
    assert len(checked) == 4


def test_entity_id_generation_fails_after_three_regenerations() -> None:
    with pytest.raises(IdentifierCollisionError) as raised:
        generate_entity_id(EntityPrefix.RUN, is_persisted=lambda _: True)
    assert raised.value.code == "identifier_collision"


def test_version_resolution_uses_explicit_active_pointer_or_requested_version() -> None:
    assert resolve_gig_version(None, active_version=2, approved_versions={1, 2}) == 2
    assert resolve_gig_version(1, active_version=2, approved_versions={1, 2}) == 1


@pytest.mark.parametrize("requested", ["latest", 0, -1, True])
def test_version_resolution_rejects_lexical_latest_and_invalid_values(
    requested: object,
) -> None:
    with pytest.raises(InvalidVersionError):
        resolve_gig_version(
            requested,  # type: ignore[arg-type]
            active_version=2,
            approved_versions={1, 2},
        )


def test_version_resolution_rejects_unapproved_explicit_version() -> None:
    with pytest.raises(VersionNotApprovedError) as raised:
        resolve_gig_version(3, active_version=2, approved_versions={1, 2})
    assert raised.value.code == "version_not_approved"


def test_version_resolution_rejects_inconsistent_active_pointer() -> None:
    with pytest.raises(InconsistentActiveVersionError) as raised:
        resolve_gig_version(None, active_version=3, approved_versions={1, 2})
    assert raised.value.code == "inconsistent_active_version"


def test_schema_version_support_is_exact_not_range_based() -> None:
    assert require_supported_schema_version("1.0", supported_versions={"1.0"}) == "1.0"
    for unsupported in ("1.1", "2.0", "latest"):
        with pytest.raises(UnsupportedSchemaVersionError) as raised:
            require_supported_schema_version(
                unsupported,
                supported_versions={"1.0"},
            )
        assert raised.value.code == "unsupported_schema_version"
