"""`gigai.canonical_ids` returns exactly what the 0.3.5 `gigai.canonical` returned.

The expected values below were produced by running 0.3.5's `canonical.py` (commit 7183033b) on the same
inputs before its logic moved, so a digest or id that drifts after the move to `gigai_core.canonical` fails here.
"""

from __future__ import annotations

import pytest

from gigai_core.canonical import digest_owned_text
from gigai.canonical_ids import (
    derive_deterministic_id,
    parse_json_front_matter,
    render_json_front_matter,
    resolve_gig_version,
)


@pytest.mark.parametrize(
    ("prefix", "value", "expected"),
    [
        ("run", {"a": 1, "b": [1, 2]}, "run_8baa7319-8470-47bb-8c3c-e142a8fd651a"),
        ("gig", "text", "gig_1e1d0f25-1d3a-46fa-ab1b-fc8116407857"),
        ("occurrence", {"x": {"y": "é"}}, "occurrence_75a66b3f-24b3-4b63-9f3c-1a7582c6da55"),
        ("project", [], "project_4f53cda1-8c2b-4a0c-8354-bb5f9a3ecbe5"),
    ],
)
def test_derive_deterministic_id_matches_0_3_5(prefix: str, value: object, expected: str) -> None:
    assert derive_deterministic_id(prefix, value) == expected


def test_front_matter_round_trip_matches_0_3_5() -> None:
    body = "Run paused for operator review.\r\n"
    body_digest = "sha256:f60f503c1e55c78d26c443d5c36d68521f9d7daa8883405e7be29b0ae9bb7bf0"
    assert digest_owned_text(body) == body_digest
    metadata = {"body_sha256": body_digest, "kind": "note"}
    document = render_json_front_matter(metadata, body)
    assert document == (
        b"---gigai-json\n"
        b'{"body_sha256":"' + body_digest.encode() + b'","kind":"note"}\n'
        b"---\n"
        b"Run paused for operator review.\n"
    )
    assert parse_json_front_matter(document) == (metadata, b"Run paused for operator review.\n")


@pytest.mark.parametrize(
    ("requested", "active", "approved", "expected"),
    [
        (None, 2, {1, 2}, 2),
        (1, 2, {1, 2}, 1),
        (None, 1, {1}, 1),
    ],
)
def test_resolve_gig_version_matches_0_3_5(
    requested: int | None, active: int, approved: set[int], expected: int
) -> None:
    assert resolve_gig_version(requested, active_version=active, approved_versions=approved) == expected
