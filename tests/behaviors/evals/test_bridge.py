"""``contracts.gig_scorer`` and ``contracts.core_grader``: a core ``Grader`` as a gigai ``Scorer`` and back.

Through ``gig_scorer`` a core grader scores a ``ScoredTrace`` exactly as it scores the equivalent core ``Sample``;
through ``core_grader`` a gig scorer grades a ``Sample`` as it scores the trace, under the id and version the ledger
stores; ``CannotGrade`` and gigai's ``EvalsError`` refusal map onto each other; and a bridged scorer runs inside
core ``run()`` over a three-item dataset with a scripted provider, then ``ledger.write``/``ledger.read`` round-trips
the run. No socket is opened.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from gigai.evals import contracts, ledger
from gigai.evals.contracts import CORRECT, INCORRECT, NOANSWER, Score, ScoredTrace, core_grader, gig_scorer
from gigai.evals.ledger import GigRunInfo
from gigai.evals.records import EvalsError
from gigai_core import graders
from gigai_core.budget import CallBudget
from gigai_core.dataset import Dataset, DatasetItem
from gigai_core.graders import CannotGrade
from gigai_core.providers import CallSettings, Turn
from gigai_core.sample import Sample
from gigai_core.score import Score as CoreScore
from gigai_core.run import run
from tests.behaviors.evals import test_ledger
from tests.behaviors.evals.test_ledger import GIG, MANIFEST_DIGEST, _Scripted

fresh_db = test_ledger.fresh_db  # the empty-ledger fixture, by name, for the round-trip test

MATCH = "gigai.evals.contracts:match"
CASES = (("ANSWER: 42", "42"), ("So the total is $1,234.50", "1234.5"), ("I think ANSWER: 43", "42"), ("", "42"), ("Paris", ["paris", "Bern"]))


def _trace(output: str, parsed: Any = None, *, input: str = "q") -> ScoredTrace:
    return ScoredTrace("trace_1", "solve", "item-1", 2, input, output, parsed, "ok" if parsed is not None else "invalid")


def _sample(trace: ScoredTrace) -> Sample:
    return Sample(
        trace_id=trace.trace_id,
        run_id="run_1",
        item_id=trace.item_id,
        item_version="1",
        cluster_id="cluster-1",
        repeat_index=trace.repeat_index,
        input=(Turn(role="user", content=trace.input),),
        output_text=trace.output,
        output_parsed=trace.parsed,
        parse_status=trace.parse_status,
        outcome="succeeded",
        error=None,
        recorded_at=datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
    )


def parsed_yes(trace: ScoredTrace, reference: Any) -> Score:
    """A gig scorer that reads the postprocessed answer, as the fixture gig's ``exact_match`` does."""

    answer = trace.parsed.get("answer") if isinstance(trace.parsed, dict) else None
    if not isinstance(answer, str):
        return Score(INCORRECT, explanation=f"parse status {trace.parse_status}")
    return Score(CORRECT if answer == str(reference) else INCORRECT, answer=answer, explanation=trace.input)


def refusing(trace: ScoredTrace, reference: Any) -> Score:
    raise EvalsError("this scorer cannot grade that")


def not_a_score(trace: ScoredTrace, reference: Any) -> Any:
    return 1.0


class _Unable:
    id = "unable"
    version = "0"
    kind = "code"

    def grade(self, sample: Sample, expected: Any) -> CoreScore:
        raise CannotGrade("no verdict in the output")


class _ReadsParsed:
    """A core grader over the postprocessed output: it reports what the sample carried."""

    id = "reads-parsed"
    version = "0"
    kind = "code"

    def grade(self, sample: Sample, expected: Any) -> CoreScore:
        parsed = sample.output_parsed
        answer = parsed.get("answer") if isinstance(parsed, dict) else None
        return CoreScore(value=1.0 if answer == expected else 0.0, answer=answer, explanation=f"{sample.parse_status}: {parsed!r}")


@pytest.mark.parametrize(("output", "target"), CASES)
def test_a_core_grader_through_gig_scorer_scores_as_it_does_directly(output: str, target: Any) -> None:
    trace = _trace(output)
    for grader in (graders.match(), graders.includes(), graders.pattern(r"ANSWER:\s*(\d+)")):
        direct = grader.grade(_sample(trace), target)
        bridged = gig_scorer(grader)(trace, target)
        assert isinstance(bridged, Score)
        assert (bridged.value, bridged.answer, bridged.explanation) == (direct.value, direct.answer, direct.explanation)
        assert contracts.score_value(bridged) == direct.value


@pytest.mark.parametrize(("output", "target"), CASES)
def test_a_gig_scorer_through_core_grader_grades_as_it_scores_under_the_stored_id(output: str, target: Any) -> None:
    grader = core_grader(contracts.match, id=MATCH, version=contracts.LIFTED_VERSION)
    assert (grader.id, grader.version, grader.kind) == (MATCH, contracts.LIFTED_VERSION, "code")
    trace = _trace(output)
    direct = contracts.match(trace, target)
    bridged = grader.grade(_sample(trace), target)
    assert (bridged.value, bridged.answer, bridged.explanation) == (contracts.score_value(direct), direct.answer, direct.explanation)


def test_core_grader_hands_the_scorer_the_sample_as_a_trace() -> None:
    grader = core_grader(parsed_yes, id="tests:parsed_yes", version="7", kind="human")
    assert (grader.id, grader.version, grader.kind) == ("tests:parsed_yes", "7", "human")
    trace = _trace("the answer: 42", {"answer": "42"}, input="what is 6 x 7?")
    assert grader.grade(_sample(trace), 42) == CoreScore(value=1.0, answer="42", explanation="what is 6 x 7?")
    assert grader.grade(_sample(_trace("nothing")), 42) == CoreScore(value=0.0, explanation="parse status invalid", answer=None)


def test_gig_scorer_passes_the_parsed_output_and_parse_status_to_the_sample() -> None:
    scorer = gig_scorer(_ReadsParsed())
    assert scorer(_trace("x", {"answer": "42"}), "42") == Score(1.0, answer="42", explanation="ok: {'answer': '42'}")
    assert scorer(_trace("x", {"answer": "41"}), "42") == Score(0.0, answer="41", explanation="ok: {'answer': '41'}")
    assert scorer(_trace("x"), "42") == Score(0.0, explanation="invalid: None")


def test_core_grader_refuses_a_kind_core_does_not_know() -> None:
    for kind in ("code", "model", "human"):
        assert core_grader(parsed_yes, id="tests:parsed_yes", version="1", kind=kind).kind == kind
    with pytest.raises(EvalsError, match="grader kind 'llm' is not one of code, model, human"):
        core_grader(parsed_yes, id="tests:parsed_yes", version="1", kind="llm")


def test_cannot_grade_and_the_gigai_refusal_map_onto_each_other() -> None:
    trace = _trace("ANSWER: 42")
    unable = gig_scorer(_Unable())(trace, "42")
    assert unable == Score(NOANSWER, explanation="no verdict in the output") and contracts.score_value(unable) == 0.0

    with pytest.raises(CannotGrade, match="this scorer cannot grade that"):
        core_grader(refusing, id="tests:refusing", version="1").grade(_sample(trace), "42")
    with pytest.raises(CannotGrade, match="score value 'maybe' is not C/I/P/N"):
        core_grader(lambda trace, reference: Score("maybe"), id="tests:maybe", version="1").grade(_sample(trace), "42")
    with pytest.raises(CannotGrade, match="a scorer returns a Score, not float"):
        core_grader(not_a_score, id="tests:float", version="1").grade(_sample(trace), "42")


def test_a_bridged_scorer_runs_inside_core_run_and_the_ledger_round_trips_it(fresh_db: sqlite3.Connection, tmp_path: Path) -> None:
    items = [DatasetItem(id=f"item-{n}", cluster_id=f"cluster-{n}", prompt=f"question {n}", expected=str(40 + n), version="1") for n in range(3)]
    answers = {"question 0": "ANSWER: 40", "question 1": "ANSWER: 42", "question 2": "So the total is $42.00"}
    bridged = core_grader(contracts.match, id=MATCH, version=contracts.LIFTED_VERSION)
    core_run = run(Dataset.of("three", items, version="1"), _Scripted(answers), [bridged, graders.includes()], settings=CallSettings(model="scripted"), budget=CallBudget(), trace_dir=tmp_path / "traces")

    assert core_run.values(MATCH) == {"item-0": 1.0, "item-1": 0.0, "item-2": 1.0}
    assert core_run.values("includes") == {"item-0": 1.0, "item-1": 0.0, "item-2": 1.0}
    by_item = {(score.grader_id, next(s.item_id for s in core_run.samples if s.trace_id == score.trace_id)): score for score in core_run.scores}
    assert by_item[(MATCH, "item-1")].explanation == "ANSWER: 42", "the ScoreRecord keeps the trace text 0.3.6 stored as the explanation"
    assert all(score.grader_version == contracts.LIFTED_VERSION and score.kind == "code" for score in core_run.scores)

    ledger.write(fresh_db, core_run, GigRunInfo(core_run.record.run_id, GIG, MANIFEST_DIGEST, "solve", "ci"))
    again = ledger.read(fresh_db, core_run.record.run_id)
    assert again.values(MATCH) == core_run.values(MATCH) and again.values("includes") == core_run.values("includes")
    assert {(score.score_id, score.trace_id, score.grader_id, score.grader_version, score.kind, score.value, score.explanation) for score in again.scores} == {
        (score.score_id, score.trace_id, score.grader_id, score.grader_version, score.kind, score.value, score.explanation) for score in core_run.scores
    }
    assert fresh_db.execute("SELECT DISTINCT scorer_id, scorer_version FROM scores ORDER BY scorer_id").fetchall() == [(MATCH, contracts.LIFTED_VERSION), ("includes", contracts.LIFTED_VERSION)]
