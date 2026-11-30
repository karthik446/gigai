"""uat-bug-009: an UNCHANGED posting with no successful prior assessment
must not be permanently unassessable.

Root cause (confirmed): ``market_acquisition.py``'s candidate loop treated
every ``RowOutcome.UNCHANGED`` row as excluded from ``candidates`` outright
(the same URL/content-digest was already seen in an earlier acquire batch),
regardless of whether that earlier run ever actually produced a *successful*
assessment for it -- see the pre-fix code at what is now
``market_acquisition.py``'s ``_acquire_node_body`` candidates loop (line
~588 on 332adbb: ``if outcome in {RowOutcome.NEW, RowOutcome.EDITED}``, no
UNCHANGED branch at all). ``proposal_execution.py``'s own candidate loop
mirrored the same exclusion (line ~230 on 332adbb: ``if outcome not in
(RowOutcome.NEW, RowOutcome.EDITED): continue``). A run 1 that failed at
assess (uat-bug-005) left every posting acquired but never assessed; run 2
re-acquiring the identical postings saw them all as UNCHANGED and excluded
every one of them from selection -- exactly the operator's evidence run
(``assessed=0`` on 17 UNCHANGED postings, every earlier run having failed at
assess).

These tests call ``acquire_node`` directly (EXECUTED), the same way
``test_acquire_network.py`` does, against a real, git-initialized, journaled
workpad (``_managed_workpad``, the identical helper that file uses) across
two "runs" -- a real workpad, rather than a mocked ``import_public_rows``,
is required here because ``_prior_observations``'s own UNCHANGED detection
reads back the *real* ``records/scout-acquisition/*/input.json`` acquire's
own journal write produced for the earlier run. Each run's sealed
find-jobs-run-input.json, and (where a prior run needs to have "succeeded at
assess") its outputs/assess.json, are written by hand on top of that real
workpad -- the identical fixture-construction style
``test_assess_model_policy.py``'s ``_run_assess`` already uses for its own
hand-written ``outputs/acquire.json``/sealed run input.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import json
import uuid

import pytest

from gigai_core.canonical import canonical_json_bytes
from gigai.lifecycle import create_offline
from gigai.scout.find_jobs.contracts import (
    AcquireInput,
    AcquireOutput,
    ATSProvider,
    AssessmentResult,
    AssessOutput,
    FindJobsConfig,
    MatrixStatus,
    ModelTarget,
    NodeContext,
    PinnedResume,
    PostingRow,
    PostingRowResult,
    Producer,
    RequirementMatrixRow,
    RowOutcome,
    SelectedPosting,
    SelectionRule,
    SourceKind,
    SourceToggles,
)
from gigai.scout.find_jobs.market_acquisition import acquire_node
from gigai.setup import build_config, run_setup
from gigai.target_binding import initialize_target
from tests.behaviors.scout_find_jobs.test_assess_model_policy import (
    _assess_fixture,
    _posting,
    _run_assess,
)

FIXTURES = Path(__file__).parent / "fixtures"


def _managed_workpad(tmp_path: Path, name: str = "uat-bug-009-proof") -> tuple[Path, str, str]:
    """A real, git-initialized, journaled workpad -- see test_acquire_network.py's own.

    uat-bug-009's own tests need ``import_public_rows`` to actually write
    (unlike most of test_acquire_network.py's tests, which mock it out) so
    ``_prior_observations``/``_prior_assessments`` have real, on-disk
    evidence to read back for run 2 -- so this also returns the workpad's
    real ``project_id``/``gig_id`` for ``NodeContext`` to match, rather than
    the placeholder ids a mocked-``import_public_rows`` test can get away
    with.
    """
    home, target = tmp_path / "home", tmp_path / "target"
    target.mkdir()
    run_setup(
        build_config(
            home_root=home, workpad_root=tmp_path / "workpads",
            editor_argv=("/usr/bin/true",), open_with_target=False,
        )
    )
    initialize_target(
        home_root=home, requested_target=target,
        uuid_factory=lambda: uuid.UUID("12345678-1234-4234-9234-123456789abc"),
    )
    values = iter(uuid.UUID(f"00000000-0000-4000-8000-{value:012x}") for value in range(1, 32))
    created = create_offline(
        home_root=home, requested_target=target, name=name, open_editor=False,
        uuid_factory=lambda: next(values),
    )
    return created.workpad, created.project_id, created.gig_id


def _context(workpad: Path, project_id: str, gig_id: str, run_id: str, *, operation_key: str) -> NodeContext:
    return NodeContext(
        run_id=run_id, project_id=project_id, gig_id=gig_id,
        graph_id="find-jobs:functional", graph_version=1, goal_slug="acquire",
        manifest_digest="sha256:" + "a" * 64, operation_key=operation_key,
        target_observation_digest="sha256:" + "b" * 64,
        workpad_path=str(workpad), redeemed_consent_ref="consent",
        model_target="ollama_local",
    )


def _config() -> FindJobsConfig:
    payload = json.loads((FIXTURES / "fixture-find-jobs-config-v1.json").read_text())
    config = FindJobsConfig.from_json(payload)
    return replace(config, sources=SourceToggles(exa=False, ats=False, hiringcafe=False))


def _row(url: str, *, company: str = "Acme", title: str = "Software Engineer", content_sha256: str = "sha256:" + "c" * 64) -> PostingRow:
    return PostingRow(
        url=url, normalized_url=url, provider=ATSProvider.GREENHOUSE, board_token="acme",
        company=company, title=title, location="Denver, CO",
        published_at="2026-09-20T00:00:00Z", content_sha256=content_sha256,
        source_kind=SourceKind.EXA, query_key="software-engineer",
    )


class _Exa:
    def search(self, client, config, *, home_root=None):
        return ()


class _ATS:
    def list_board(self, client, provider, board_token, config):
        return ()


class _Watchlist:
    def add_to_watchlist(self, entry):
        return entry

    def active_entries(self):
        return ()


def _seal_run_input(workpad: Path, run_id: str, *, resume_revision_id: str) -> None:
    """Hand-write the sealed find-jobs-run-input.json a real run would have.

    This is the file ``run.launch_find_jobs_run`` writes before the graph
    even starts (before acquire's node body runs) -- see
    ``market_acquisition._resume_revision_for_run``'s own docstring for why
    acquire reads this file rather than growing AcquireInput's own sealed
    contract with a resume field.
    """
    config = _config()
    run_dir = workpad / "runs" / run_id
    (run_dir / "sealed").mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": "scout-find-jobs-run-input:1",
        "config": config.to_json(),
        "config_digest": config.digest(),
        "selection_cap": 10,
        "selection_rule": "new_or_edited_role_match",
        "model_target": "ollama_local",
        "pinned_resume": {
            "record_id": "record_00000000-0000-4000-8000-000000000001",
            "revision_id": resume_revision_id,
            "content_sha256": "sha256:" + "d" * 64,
        },
    }
    (run_dir / "sealed" / "find-jobs-run-input.json").write_text(json.dumps(payload))


def _write_successful_assess_output(
    workpad: Path, run_id: str, *, posting: PostingRow, resume_revision_id: str, sealed_basis: bool = True
) -> None:
    """Hand-write outputs/assess.json for an earlier run that DID succeed.

    A minimal, contract-valid ``AssessOutput`` with exactly one successful
    assessment for ``posting`` -- everything ``_prior_assessments`` needs to
    find it, and nothing ``_validate_assessment_partition`` would reject.

    0110-035: with what a 0.1.10.5 run seals next to its assessments (the
    assess prompt version and the digest of the candidate constraints its
    prompt carried, here ``_config()``'s); ``sealed_basis=False`` writes the
    output of a run from before that, which has neither.
    """
    from gigai.scout.assessment_core import assess_prompt_version, constraints_digest

    config = _config()
    assert posting.content_sha256 is not None
    selected = SelectedPosting(posting.normalized_url, posting.url, posting.content_sha256, True)
    pinned = PinnedResume("record_00000000-0000-4000-8000-000000000001", resume_revision_id, "sha256:" + "d" * 64)
    assessment = AssessmentResult(
        posting=selected,
        matrix=(RequirementMatrixRow("Python", ("Built APIs",), MatrixStatus.MET),),
        suggestions=(), questions=(), proposal_revision_ref=None,
    )
    output = AssessOutput(
        selected_postings=(selected,), pinned_resume=pinned, target=str(workpad),
        selection_cap=10, selection_rule=SelectionRule.NEW_OR_EDITED_ROLE_MATCH,
        candidate_rows=(PostingRowResult(posting, RowOutcome.NEW),),
        assessments=(assessment,), not_assessed=(), proposal_revision_refs=(),
        model_target=ModelTarget.OLLAMA_LOCAL,
        producer=Producer("scout.find_jobs.assess", "1", "scout-assess", ModelTarget.OLLAMA_LOCAL, "fixture"),
        usage=None, failures=(),
        prompt_version=assess_prompt_version(config.effective_work_mode) if sealed_basis else None,
        constraints_digest=constraints_digest(
            visa_sponsorship_required=config.visa_sponsorship_required, countries=config.countries, location=config.location or "",
            work_mode=config.effective_work_mode,
        )
        if sealed_basis
        else None,
    )
    outputs_dir = workpad / "runs" / run_id / "outputs"
    outputs_dir.mkdir(parents=True, exist_ok=True)
    (outputs_dir / "assess.json").write_bytes(canonical_json_bytes(output.to_json()))


def _acquire(
    workpad: Path, project_id: str, gig_id: str, run_id: str, rows: list[PostingRow], *, config: FindJobsConfig | None = None
) -> "AcquireOutput":
    # A real, git-journaled workpad (not a mocked import_public_rows) is
    # required: _prior_observations's own UNCHANGED detection reads back the
    # real records/scout-acquisition/*/input.json acquire's own journal
    # write produced for the earlier run.
    input = AcquireInput(config or _config(), "sha256:" + "e" * 64, None, tuple(rows), 10, SelectionRule.NEW_OR_EDITED_ROLE_MATCH)
    return acquire_node(
        _context(workpad, project_id, gig_id, run_id, operation_key=f"acquire-{run_id}"), input,
        http_client=None, exa=_Exa(), ats=_ATS(), watchlist=_Watchlist(),
    )


# --- Acceptance test 1 (the ticket's repro): run 1 acquires postings and
# fails at assess (no outputs/assess.json is ever written for it -- exactly
# what a failed run leaves behind); run 2, re-acquiring the identical
# postings, must assess them up to the cap rather than seeing every one as
# UNCHANGED-and-therefore-excluded. This FAILS on 332adbb (candidates == 0
# in run 2, every row UNCHANGED and unconditionally excluded).


def test_run2_reassesses_postings_whose_run1_never_produced_an_assessment(tmp_path: Path) -> None:
    workpad, project_id, gig_id = _managed_workpad(tmp_path)
    rows = [
        _row("https://boards.greenhouse.io/acme/jobs/101", company="Acme", title="Senior Software Engineer"),
        _row("https://boards.greenhouse.io/acme/jobs/102", company="Globex", title="Staff Software Engineer", content_sha256="sha256:" + "f" * 64),
    ]

    run1_id = "run_00000000-0000-4000-8000-000000000001"
    _seal_run_input(workpad, run1_id, resume_revision_id="revision_00000000-0000-4000-8000-000000000001")
    out1 = _acquire(workpad, project_id, gig_id, run1_id, rows)
    assert {row.outcome for row in out1.rows} == {RowOutcome.NEW}
    assert len(out1.selected_postings) == 2
    # run 1 "fails at assess": no runs/<run1_id>/outputs/assess.json is ever
    # written (the exact shape a real AssessInput/model failure leaves).

    run2_id = "run_00000000-0000-4000-8000-000000000002"
    _seal_run_input(workpad, run2_id, resume_revision_id="revision_00000000-0000-4000-8000-000000000001")
    out2 = _acquire(workpad, project_id, gig_id, run2_id, rows)

    assert {row.outcome for row in out2.rows} == {RowOutcome.UNCHANGED}
    # The bug: both rows would be excluded from candidates entirely, leaving
    # selected_postings empty and the run "succeeds with 0 assessed" again.
    assert len(out2.selected_postings) == 2
    assert {p.normalized_url for p in out2.selected_postings} == {row.normalized_url for row in rows}
    assert out2.carried_forward_assessments == ()


# --- Acceptance test 2: a posting successfully assessed in run 1, unchanged
# in run 2 (same resume revision), is skipped in run 2 and its earlier
# assessment is carried into run 2's output.


def test_run2_skips_and_carries_forward_a_successfully_assessed_unchanged_posting(tmp_path: Path) -> None:
    workpad, project_id, gig_id = _managed_workpad(tmp_path)
    resume_revision_id = "revision_00000000-0000-4000-8000-000000000001"
    posting = _row("https://boards.greenhouse.io/acme/jobs/201")

    run1_id = "run_00000000-0000-4000-8000-000000000011"
    _seal_run_input(workpad, run1_id, resume_revision_id=resume_revision_id)
    out1 = _acquire(workpad, project_id, gig_id, run1_id, [posting])
    assert len(out1.selected_postings) == 1
    _write_successful_assess_output(workpad, run1_id, posting=posting, resume_revision_id=resume_revision_id)

    run2_id = "run_00000000-0000-4000-8000-000000000012"
    _seal_run_input(workpad, run2_id, resume_revision_id=resume_revision_id)
    out2 = _acquire(workpad, project_id, gig_id, run2_id, [posting])

    assert {row.outcome for row in out2.rows} == {RowOutcome.UNCHANGED}
    # Genuinely skippable this time: a successful prior assessment exists
    # for the same content digest and the same resume revision.
    assert out2.selected_postings == ()
    assert len(out2.carried_forward_assessments) == 1
    carried = out2.carried_forward_assessments[0]
    assert carried.normalized_url == posting.normalized_url
    assert carried.result.posting.content_sha256 == posting.content_sha256
    assert carried.result.matrix[0].requirement == "Python"


# --- Acceptance test 3: a changed resume revision makes the earlier
# assessment not count -- the posting becomes re-eligible even though its
# content digest is unchanged.


def test_changed_resume_revision_makes_the_posting_re_eligible(tmp_path: Path) -> None:
    workpad, project_id, gig_id = _managed_workpad(tmp_path)
    posting = _row("https://boards.greenhouse.io/acme/jobs/301")

    run1_id = "run_00000000-0000-4000-8000-000000000021"
    old_resume_revision_id = "revision_00000000-0000-4000-8000-000000000001"
    _seal_run_input(workpad, run1_id, resume_revision_id=old_resume_revision_id)
    _acquire(workpad, project_id, gig_id, run1_id, [posting])
    _write_successful_assess_output(workpad, run1_id, posting=posting, resume_revision_id=old_resume_revision_id)

    # run 2 is sealed with a DIFFERENT resume revision (the operator updated
    # their resume between runs) -- the prior assessment was against the old
    # resume and must not count.
    run2_id = "run_00000000-0000-4000-8000-000000000022"
    new_resume_revision_id = "revision_00000000-0000-4000-8000-000000000099"
    _seal_run_input(workpad, run2_id, resume_revision_id=new_resume_revision_id)
    out2 = _acquire(workpad, project_id, gig_id, run2_id, [posting])

    assert {row.outcome for row in out2.rows} == {RowOutcome.UNCHANGED}
    assert len(out2.selected_postings) == 1
    assert out2.selected_postings[0].normalized_url == posting.normalized_url
    assert out2.carried_forward_assessments == ()


# --- 0110-035: an assessment stands only for the prompt version and the
# candidate constraints it was made with. A launched run before 0.1.10.5
# rendered its assess prompt with NO constraints (sponsorship "no", countries
# "any", location "unknown"), and sealed neither value: its verdicts are not
# carried forward, so the fix reaches postings that did not change.


def test_an_assessment_sealed_before_the_prompt_carried_the_constraints_is_not_carried_forward(tmp_path: Path) -> None:
    workpad, project_id, gig_id = _managed_workpad(tmp_path)
    resume_revision_id = "revision_00000000-0000-4000-8000-000000000001"
    posting = _row("https://boards.greenhouse.io/acme/jobs/351")

    run1_id = "run_00000000-0000-4000-8000-000000000041"
    _seal_run_input(workpad, run1_id, resume_revision_id=resume_revision_id)
    _acquire(workpad, project_id, gig_id, run1_id, [posting])
    _write_successful_assess_output(workpad, run1_id, posting=posting, resume_revision_id=resume_revision_id, sealed_basis=False)

    run2_id = "run_00000000-0000-4000-8000-000000000042"
    _seal_run_input(workpad, run2_id, resume_revision_id=resume_revision_id)
    out2 = _acquire(workpad, project_id, gig_id, run2_id, [posting])

    assert {row.outcome for row in out2.rows} == {RowOutcome.UNCHANGED}
    assert len(out2.selected_postings) == 1, "assessed again, with the constraints in the prompt this time"
    assert out2.carried_forward_assessments == ()


def test_changed_candidate_constraints_make_the_posting_re_eligible(tmp_path: Path) -> None:
    workpad, project_id, gig_id = _managed_workpad(tmp_path)
    resume_revision_id = "revision_00000000-0000-4000-8000-000000000001"
    posting = _row("https://boards.greenhouse.io/acme/jobs/361")

    run1_id = "run_00000000-0000-4000-8000-000000000051"
    _seal_run_input(workpad, run1_id, resume_revision_id=resume_revision_id)
    _acquire(workpad, project_id, gig_id, run1_id, [posting])
    _write_successful_assess_output(workpad, run1_id, posting=posting, resume_revision_id=resume_revision_id)

    # Same constraints: skipped and carried forward (a changed TITLE is not a constraint: rule 6).
    run2_id = "run_00000000-0000-4000-8000-000000000052"
    _seal_run_input(workpad, run2_id, resume_revision_id=resume_revision_id)
    retitled = replace(_config(), roles=("software engineer", "data engineer", "platform engineer"))
    out2 = _acquire(workpad, project_id, gig_id, run2_id, [posting], config=retitled)
    assert out2.selected_postings == () and len(out2.carried_forward_assessments) == 1

    # The candidate now needs sponsorship: the verdict may differ, so the posting is assessed again.
    run3_id = "run_00000000-0000-4000-8000-000000000053"
    _seal_run_input(workpad, run3_id, resume_revision_id=resume_revision_id)
    out3 = _acquire(workpad, project_id, gig_id, run3_id, [posting], config=replace(_config(), visa_sponsorship_required=True))
    assert len(out3.selected_postings) == 1 and out3.carried_forward_assessments == ()

    # And so does a move.
    run4_id = "run_00000000-0000-4000-8000-000000000054"
    _seal_run_input(workpad, run4_id, resume_revision_id=resume_revision_id)
    out4 = _acquire(workpad, project_id, gig_id, run4_id, [posting], config=replace(_config(), location="Houston, TX"))
    assert len(out4.selected_postings) == 1 and out4.carried_forward_assessments == ()


def test_missing_sealed_run_input_never_carries_forward(tmp_path: Path) -> None:
    """No sealed find-jobs-run-input.json at all (an older run dir, or a
    direct-call test that never seals one) -- the resume revision is
    unresolvable, so an UNCHANGED row is conservatively re-eligible rather
    than silently trusted as "already assessed"."""
    workpad, project_id, gig_id = _managed_workpad(tmp_path)
    posting = _row("https://boards.greenhouse.io/acme/jobs/401")
    resume_revision_id = "revision_00000000-0000-4000-8000-000000000001"

    run1_id = "run_00000000-0000-4000-8000-000000000031"
    _seal_run_input(workpad, run1_id, resume_revision_id=resume_revision_id)
    _acquire(workpad, project_id, gig_id, run1_id, [posting])
    _write_successful_assess_output(workpad, run1_id, posting=posting, resume_revision_id=resume_revision_id)

    run2_id = "run_00000000-0000-4000-8000-000000000032"
    # No _seal_run_input call for run2_id: its sealed/find-jobs-run-input.json
    # is never written.
    out2 = _acquire(workpad, project_id, gig_id, run2_id, [posting])

    assert len(out2.selected_postings) == 1
    assert out2.carried_forward_assessments == ()


# --- uat-bug-009-r1: 5b0029e fixed acquire's own candidates loop but
# proposal_execution.py's *assess*-node loop kept a bug of its own: its
# `if outcome is UNCHANGED and selected is None: ... elif outcome not in
# (NEW, EDITED): continue` is a single if/elif chain, so a selected UNCHANGED
# row (selected is not None) falls out of the first branch and straight into
# the elif's `continue` -- it is never assessed, even though acquire itself
# already decided the row was worth assessing by selecting it. The tests
# above only ever call `acquire_node` and check `out.selected_postings`
# (the coordinator's own gigai-verify-end-outcome lesson from this exact
# bug); the tests below call `assess_node` itself and check the actual
# symptom the operator sees -- the posting lands in `output.assessments`,
# not silently dropped.


def _run2_selected_unchanged_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A selected UNCHANGED row with no prior successful assessment anywhere.

    Mirrors acceptance test 1 above (run 1 fails at assess, run 2 re-acquires
    the identical posting as UNCHANGED and re-selects it, since
    `_prior_assessments` finds nothing) but drives the *assess* node itself
    via `_run_assess`'s fixture, rather than stopping at `acquire_node`.
    """
    fixture, target = _assess_fixture(tmp_path)
    posting = _posting(
        normalized_url="https://boards.greenhouse.io/acme/jobs/501",
        text="We need Python experience.",
    )
    good = json.dumps({
        "matrix": [{"requirement": "Python", "resume_evidence": ["Built APIs"], "status": "met"}],
        "suggestions": [],
        "questions": [],
    })
    # No outputs/assess.json anywhere on disk for any run -- the exact shape
    # a run that failed at assess (uat-bug-005) leaves behind, so
    # `_prior_assessments` finds nothing for this URL.
    output, _binding = _run_assess(
        fixture, target, run_id="run_00000000-0000-4000-8000-000000000501",
        postings=[posting],
        outcomes={posting.normalized_url: "unchanged"},
        selected_postings=[posting],
        outputs=[good],
        monkeypatch=monkeypatch,
    )
    return output, posting


def test_assess_node_assesses_a_selected_unchanged_posting_with_no_prior(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ticket's repro, through assess_node: a selected UNCHANGED row with
    no successful prior assessment must land in `assessments`, not be
    silently dropped by the `elif outcome not in (NEW, EDITED): continue`
    branch. FAILS on HEAD's pre-r1 proposal_execution.py (0 assessments,
    posting entirely absent from candidate_rows)."""
    output, posting = _run2_selected_unchanged_fixture(tmp_path, monkeypatch)

    assert len(output.assessments) == 1
    assert output.assessments[0].posting.normalized_url == posting.normalized_url
    assert output.not_assessed == ()
    candidate_urls = {row.posting.normalized_url for row in output.candidate_rows}
    assert posting.normalized_url in candidate_urls


def test_assess_node_skips_a_genuinely_assessed_unchanged_posting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An UNCHANGED row that already has a successful prior assessment (same
    content digest, same resume revision) is not selected by acquire and
    must stay out of assess's own candidate set entirely -- it is carried
    forward by present_api.py from acquire's own output, not re-assessed
    here. This is the "still skipped" half of the acceptance criteria: the
    r1 fix must not turn every UNCHANGED row into a re-assess."""
    fixture, target = _assess_fixture(tmp_path)
    posting = _posting(
        normalized_url="https://boards.greenhouse.io/acme/jobs/502",
        text="We need Python experience.",
    )
    prior_run_id = "run_00000000-0000-4000-8000-000000000510"
    selected = SelectedPosting(posting.normalized_url, posting.url, posting.content_sha256, True)
    assessment = AssessmentResult(
        posting=selected,
        matrix=(RequirementMatrixRow("Python", ("Built APIs",), MatrixStatus.MET),),
        suggestions=(), questions=(), proposal_revision_ref=None,
    )
    prior_output = AssessOutput(
        selected_postings=(selected,), pinned_resume=fixture["pinned"], target=str(target),
        selection_cap=10, selection_rule=SelectionRule.NEW_OR_EDITED_ROLE_MATCH,
        candidate_rows=(PostingRowResult(posting, RowOutcome.NEW),),
        assessments=(assessment,), not_assessed=(), proposal_revision_refs=(),
        model_target=ModelTarget.OLLAMA_LOCAL,
        producer=Producer("scout.find_jobs.assess", "1", "scout-assess", ModelTarget.OLLAMA_LOCAL, "fixture"),
        usage=None, failures=(),
    )
    prior_outputs_dir = target / "runs" / prior_run_id / "outputs"
    prior_outputs_dir.mkdir(parents=True)
    (prior_outputs_dir / "assess.json").write_bytes(canonical_json_bytes(prior_output.to_json()))

    # run 2: the posting is UNCHANGED and NOT selected (acquire itself would
    # not have selected it, since a valid prior assessment already exists
    # for the same content digest + resume revision).
    output, _binding = _run_assess(
        fixture, target, run_id="run_00000000-0000-4000-8000-000000000511",
        postings=[posting],
        outcomes={posting.normalized_url: "unchanged"},
        selected_postings=[],
        outputs=[],
        monkeypatch=monkeypatch,
    )

    assert output.assessments == ()
    assert output.not_assessed == ()
    candidate_urls = {row.posting.normalized_url for row in output.candidate_rows}
    assert posting.normalized_url not in candidate_urls


def test_assess_node_partitions_a_mixed_selected_and_skippable_unchanged_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One selected UNCHANGED row (no prior -- must be assessed) alongside one
    skippable UNCHANGED row (valid prior -- must stay out of candidate_rows)
    in the same run: the two must partition correctly, neither one bleeding
    into the other's outcome."""
    fixture, target = _assess_fixture(tmp_path)
    selected_posting = _posting(
        normalized_url="https://boards.greenhouse.io/acme/jobs/521",
        text="We need Go experience.",
        company="Acme", title="Software Engineer",
    )
    skippable_posting = _posting(
        normalized_url="https://boards.greenhouse.io/acme/jobs/522",
        text="We need Rust experience.",
        company="Globex", title="Staff Software Engineer",
    )

    prior_run_id = "run_00000000-0000-4000-8000-000000000530"
    selected_ref = SelectedPosting(
        skippable_posting.normalized_url, skippable_posting.url, skippable_posting.content_sha256, True
    )
    assessment = AssessmentResult(
        posting=selected_ref,
        matrix=(RequirementMatrixRow("Rust", ("Built systems",), MatrixStatus.MET),),
        suggestions=(), questions=(), proposal_revision_ref=None,
    )
    prior_output = AssessOutput(
        selected_postings=(selected_ref,), pinned_resume=fixture["pinned"], target=str(target),
        selection_cap=10, selection_rule=SelectionRule.NEW_OR_EDITED_ROLE_MATCH,
        candidate_rows=(PostingRowResult(skippable_posting, RowOutcome.NEW),),
        assessments=(assessment,), not_assessed=(), proposal_revision_refs=(),
        model_target=ModelTarget.OLLAMA_LOCAL,
        producer=Producer("scout.find_jobs.assess", "1", "scout-assess", ModelTarget.OLLAMA_LOCAL, "fixture"),
        usage=None, failures=(),
    )
    prior_outputs_dir = target / "runs" / prior_run_id / "outputs"
    prior_outputs_dir.mkdir(parents=True)
    (prior_outputs_dir / "assess.json").write_bytes(canonical_json_bytes(prior_output.to_json()))

    good = json.dumps({
        "matrix": [{"requirement": "Go", "resume_evidence": ["Built Go services"], "status": "met"}],
        "suggestions": [],
        "questions": [],
    })
    output, _binding = _run_assess(
        fixture, target, run_id="run_00000000-0000-4000-8000-000000000531",
        postings=[selected_posting, skippable_posting],
        outcomes={
            selected_posting.normalized_url: "unchanged",
            skippable_posting.normalized_url: "unchanged",
        },
        selected_postings=[selected_posting],
        outputs=[good],
        monkeypatch=monkeypatch,
    )

    assert len(output.assessments) == 1
    assert output.assessments[0].posting.normalized_url == selected_posting.normalized_url
    assert output.not_assessed == ()
    candidate_urls = {row.posting.normalized_url for row in output.candidate_rows}
    assert candidate_urls == {selected_posting.normalized_url}
    assert skippable_posting.normalized_url not in candidate_urls
