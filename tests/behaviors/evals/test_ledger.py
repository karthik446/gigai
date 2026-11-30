"""``gigai.evals.ledger``: the 0.3.x ledger read as a core ``Run`` and a core ``Run`` written back as 0.3.x rows.

``tests/fixtures/evals/ledger-0.3.2.sqlite`` was written by gigai 0.3.2 (``29389e9b``) with its fixture gig
``gig_eval_fixture`` over deterministic targets: ``execute(gig, "answer", "ci")`` after ``validate`` (a gigai-shape
prereg, ``exact_match`` plus the ``step:judge`` scorer, so every answer trace has a judge trace row), a two-level
``temperature`` OFAT ablation of ``solve`` on the ``release`` suite (ablation-shape preregs, 12 items in 10 clusters),
and three ``ctx.trace`` rows of a hand-made run ``note`` (item ``n1`` failed at attempt 0 and succeeded at attempt 1,
item ``n2`` once; its ``runs`` row never got ``calls_made``). The file is in ``journal_mode=DELETE`` with 512-byte
pages and vacuumed.
"""

from __future__ import annotations

import shutil
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from gigai.evals import ledger, records
from gigai.evals.ledger import GigRunInfo, LedgerError, digest_hex, digest_prefixed
from gigai_core.budget import CallBudget
from gigai_core.comparison import compare
from gigai_core.dataset import Dataset, DatasetItem, DatasetRef, SliceRecipe
from gigai_core.gate import MinLowerBound, gate
from gigai_core.graders.lifted import includes, match
from gigai_core.models import CoreModel
from gigai_core.providers import CallSettings, ModelRequest, ModelResult, ProviderIdentity, RetryPolicy, TokenUsage, Turn
from gigai_core.records import Prereg, RunRecord
from gigai_core.run import Run, open_run, run, save_run
from gigai_core.sample import Sample
from gigai_core.score import ScoreRecord
from gigai_core.trace import CallError, ModelCall, ModelSpan, TrialSpan

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "evals" / "ledger-0.3.2.sqlite"
ANSWER_CI = "run_37dc19e8-3dc1-4119-b3a9-3d7b8aae6521"
ABLATION = ("run_2be9baf9-7ff3-48bf-9e2b-e8d6700ce432", "run_2f704c89-1f0d-42b2-9b32-d56fad041052")
DIRECT = "run_b7cb139e-f96b-4454-adec-cd2233fa8bd3"
MATCH = "gigai.evals.contracts:match"
GIG = "ledger-gig"
MANIFEST_DIGEST = "sha256:" + "ab" * 32


@pytest.fixture
def ledger_db(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    """A writable copy of the 0.3.2 fixture."""

    copy = tmp_path / "ledger.sqlite"
    shutil.copy(FIXTURE, copy)
    connection = sqlite3.connect(copy)
    try:
        yield connection
    finally:
        connection.close()


@pytest.fixture
def fresh_db(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    """An empty ledger at this gigai's schema, opened as the gig layer opens it."""

    connection = records.open_evals_db(GIG, tmp_path / "home")
    try:
        yield connection
    finally:
        connection.close()


def _one(connection: sqlite3.Connection, query: str, *params: object) -> object:
    return connection.execute(query, params).fetchone()[0]


def _milliseconds(moment: datetime) -> datetime:
    return moment.replace(microsecond=moment.microsecond // 1000 * 1000)


# --- read: the 0.3.2 fixture -------------------------------------------------------------------------------------


@pytest.mark.parametrize("run_id", [ANSWER_CI, *ABLATION, DIRECT])
def test_every_fixture_run_reads_as_one_sample_per_item_and_repeat(ledger_db: sqlite3.Connection, run_id: str) -> None:
    result = ledger.read(ledger_db, run_id)
    step = _one(ledger_db, "SELECT coalesce(step_id, 'note') FROM runs WHERE run_id = ?", run_id)
    trials = _one(ledger_db, "SELECT count(DISTINCT item_id || '/' || repeat_index) FROM traces WHERE run_id = ? AND step_id = ?", run_id, step)
    assert result.record.run_id == run_id
    assert len(result.samples) == trials
    assert set(result.items) == {sample.item_id for sample in result.samples}
    for sample in result.samples:
        assert isinstance(sample.spans[0], TrialSpan) and sample.spans[0].span_id == sample.trace_id
        assert sample.input == (Turn(role="user", content=result.items[sample.item_id].prompt),)
    assert result.record.dataset.sha256 == digest_hex(_one(ledger_db, "SELECT dataset_sha256 FROM runs WHERE run_id = ?", run_id))
    assert "sha256:" not in result.record.dataset.sha256


def test_values_agree_with_the_sql_average_of_the_stored_scores(ledger_db: sqlite3.Connection) -> None:
    result = ledger.read(ledger_db, ABLATION[0])
    values = result.values(MATCH)
    assert len(values) == 12
    for item, value in values.items():
        stored = _one(
            ledger_db,
            "SELECT avg(value) FROM scores JOIN traces USING (trace_id) WHERE traces.run_id = ? AND item_id = ? AND scorer_id = ?",
            ABLATION[0],
            item,
            MATCH,
        )
        assert value == pytest.approx(stored)
    assert result.record.calls_made == 12
    assert result.record.completed_at is not None
    assert result.record.repeats == 1
    assert result.record.tag == "ablate:solve-sampling-two:ofat:0"
    assert result.record.settings.model == "fixture-a" and result.record.settings.temperature == 0.0
    assert result.record.provider.adapter == "gigai.adapters.deterministic.DeterministicAdapter:1"
    assert result.record.spent_usd == 0.0, "the deterministic adapter reported no cost"


def test_a_model_trace_row_reads_as_trial_and_model_spans(ledger_db: sqlite3.Connection) -> None:
    sample = ledger.read(ledger_db, ABLATION[1]).samples[0]
    trial, model = sample.spans
    assert isinstance(trial, TrialSpan) and isinstance(model, ModelSpan)
    assert model.parent_id == trial.span_id == sample.trace_id
    assert model.span_id == f"{sample.trace_id}/model"
    assert model.text == sample.output_text and model.last_turn.content == sample.input[0].content
    assert model.request_sha256 == digest_hex(_one(ledger_db, "SELECT input_sha256 FROM traces WHERE trace_id = ?", sample.trace_id))
    assert model.call.settings.temperature == 1.0
    assert model.call.resolved_model == "fixture-a" and model.call.target == "deterministic-a"
    assert model.call.cost_status == "provider_reported" and model.call.cost_usd == 0.0
    answer = ledger.read(ledger_db, ANSWER_CI).samples[0].model_spans[0]
    assert answer.call.cost_status == "unavailable" and answer.call.cost_usd is None
    assert model.call.usage.raw == {"echo": {"temperature": 1.0}}
    assert trial.completed_at == sample.recorded_at and model.started_at.tzinfo is not None


def test_judge_trace_rows_fold_into_the_subject_sample(ledger_db: sqlite3.Connection) -> None:
    result = ledger.read(ledger_db, ANSWER_CI)
    assert len(result.samples) == 6
    for sample in result.samples:
        trial, model, judge = sample.spans
        judge_id = _one(
            ledger_db, "SELECT judge_invocation_id FROM scores WHERE trace_id = ? AND scorer_id = 'step:judge'", sample.trace_id
        )
        assert isinstance(judge, ModelSpan) and judge.span_id == judge_id and judge.parent_id == sample.trace_id
        assert judge.call.settings.model == "fixture-b"
        assert judge.text.startswith("The submission") and judge.text.rpartition("GRADE: ")[2] in {"C", "I"}
        kinds = {score.grader_id: (score.kind, score.judge_span_ids) for score in result.scores if score.trace_id == sample.trace_id}
        assert kinds == {"gig_eval_fixture.scorers:exact_match": ("code", ()), "step:judge": ("model", (judge_id,))}
    judge_score = next(score for score in result.scores if score.grader_id == "step:judge")
    assert judge_score.judge_model == "deterministic-b" and judge_score.position_swapped is False
    assert judge_score.judge_prompt_sha256 == "c9065f1bc187dabeb8c01fa634c9cf7825940938510fd311905ba165660dcf6c"
    assert judge_score.grader_version == "inspect_ai@9567b431"
    assert result.values("step:judge") == {"q1": 1.0, "q2": 1.0, "q3": 1.0, "q4": 1.0, "q5": 0.0, "q6": 0.0}


def test_the_read_run_saves_and_opens_through_core(ledger_db: sqlite3.Connection, tmp_path: Path) -> None:
    result = ledger.read(ledger_db, ANSWER_CI)
    save_run(result, tmp_path / "answer.run.jsonl", inputs_by_reference=False)
    assert open_run(tmp_path / "answer.run.jsonl") == result


def test_the_ablation_pair_compares_and_gates_in_core(ledger_db: sqlite3.Connection) -> None:
    a, b = (ledger.read(ledger_db, run_id) for run_id in ABLATION)
    assert a.record.dataset == b.record.dataset
    prereg = ledger.read(ledger_db, ANSWER_CI).record.prereg
    assert prereg is not None
    comparison = compare(a, b, [MATCH], prereg=prereg.model_copy(update={"primary_metric": "match"}))
    assert comparison.items == 12 and comparison.clusters == 10
    assert comparison.family == (MATCH,)
    (metric,) = comparison.metrics
    assert metric.metric == MATCH
    verdict = gate(b, a, [MinLowerBound(metric="match", floor=0.0)])
    assert verdict.status == "pass"


def test_the_gigai_prereg_shape_is_a_core_prereg(ledger_db: sqlite3.Connection) -> None:
    prereg = ledger.read(ledger_db, ANSWER_CI).record.prereg
    assert prereg == Prereg(
        primary_metric="exact_match",
        pass_rule="min_ci_lower",
        margin=0.5,
        n_planned=6,
        registered_at=datetime(2026, 11, 30, 18, 45, 35, 482000, tzinfo=UTC),
        guard_metric=None,
        hypothesis=None,
    )
    assert ledger.raw_prereg(ledger_db, ANSWER_CI) == {
        "primary_metric": "exact_match",
        "pass_rule": "min_ci_lower",
        "margin": 0.5,
        "n_planned": 6,
        "registered_at": "2026-11-30T18:45:35.482Z",
        "guard_metric": None,
    }


def test_an_ablation_prereg_is_only_available_raw(ledger_db: sqlite3.Connection) -> None:
    result = ledger.read(ledger_db, ABLATION[0])
    assert result.record.prereg is None
    raw = ledger.raw_prereg(ledger_db, ABLATION[0])
    assert raw is not None
    assert raw["ablation"] == "solve-sampling-two" and raw["cell"] == {"temperature": 0.0}
    assert raw["registered_at"] == "2026-11-10", "date-only, as the ablation plan wrote it"


def test_a_prereg_this_gigai_cannot_map_never_stops_the_read(ledger_db: sqlite3.Connection) -> None:
    ledger_db.execute("UPDATE runs SET prereg = ? WHERE run_id = ?", ('{"primary_metric": "x", "pass_rule": "r", "margin": "wide", "n_planned": 1, "registered_at": "soon", "guard_metric": null}', ANSWER_CI))
    ledger_db.execute("UPDATE runs SET prereg = 'not json' WHERE run_id = ?", (DIRECT,))
    ledger_db.commit()
    assert ledger.read(ledger_db, ANSWER_CI).record.prereg is None
    assert ledger.raw_prereg(ledger_db, ANSWER_CI) == {"primary_metric": "x", "pass_rule": "r", "margin": "wide", "n_planned": 1, "registered_at": "soon", "guard_metric": None}
    assert ledger.read(ledger_db, DIRECT).record.prereg is None
    assert ledger.raw_prereg(ledger_db, DIRECT) is None


def test_slice_recipes_map_field_by_field_or_keep_their_json(ledger_db: sqlite3.Connection) -> None:
    assert ledger.read(ledger_db, ANSWER_CI).record.dataset.slice_recipe == SliceRecipe(recipe='{"count":6,"recipe":null}', count=6)
    assert ledger.read(ledger_db, DIRECT).record.dataset.slice_recipe == SliceRecipe(recipe='{"source":"ctx.trace"}', count=0)
    ledger_db.execute("UPDATE runs SET dataset_slice_recipe = ? WHERE run_id = ?", ('{"recipe": "easy", "count": 3, "filter": "slice == easy"}', ANSWER_CI))
    ledger_db.execute("UPDATE runs SET dataset_slice_recipe = '{}' WHERE run_id = ?", (DIRECT,))
    ledger_db.commit()
    assert ledger.read(ledger_db, ANSWER_CI).record.dataset.slice_recipe == SliceRecipe(recipe="easy", count=3, filter="slice == easy")
    assert ledger.read(ledger_db, DIRECT).record.dataset.slice_recipe is None


def test_the_highest_attempt_is_the_trial_unless_one_is_asked_for(ledger_db: sqlite3.Connection) -> None:
    result = ledger.read(ledger_db, DIRECT)
    assert [(sample.item_id, sample.outcome) for sample in result.samples] == [("n1", "succeeded"), ("n2", "succeeded")]
    n1 = result.samples[0]
    assert n1.output_parsed == {"ok": True} and n1.parse_status == "ok" and n1.error is None
    assert n1.spans == (TrialSpan(span_id=n1.trace_id, turn=0, started_at=n1.recorded_at, completed_at=n1.recorded_at, item_id="n1", repeat_index=0, outcome="succeeded"),)
    assert n1.cluster_id == "notes"
    ledger_db.execute("UPDATE traces SET cluster_id = NULL WHERE run_id = ?", (DIRECT,))
    ledger_db.commit()
    bare = ledger.read(ledger_db, DIRECT)
    assert [sample.cluster_id for sample in bare.samples] == ["n1", "n2"], "a trace with no cluster clusters on its item"
    assert bare.items["n2"].cluster_id == "n2"
    assert result.record.calls_made == 0 and result.record.completed_at is None, "the run never finished"
    assert result.record.settings == CallSettings(model="") and result.record.provider == ProviderIdentity(provider="", endpoint="", adapter="")

    first = ledger.read(ledger_db, DIRECT, attempt=0)
    assert [(sample.item_id, sample.outcome) for sample in first.samples] == [("n1", "failed"), ("n2", "succeeded")]
    assert first.samples[0].error is not None and first.samples[0].error.code == "boom"
    assert first.samples[0].spans[0].error == first.samples[0].error
    second = ledger.read(ledger_db, DIRECT, attempt=1)
    assert [sample.item_id for sample in second.samples] == ["n1"]


def test_two_rows_at_the_same_attempt_are_refused(ledger_db: sqlite3.Connection) -> None:
    ledger_db.execute("CREATE TEMP TABLE copy AS SELECT * FROM traces WHERE run_id = ? AND item_id = 'n2'", (DIRECT,))
    ledger_db.execute("UPDATE copy SET trace_id = 'trace_twin'")
    ledger_db.execute("INSERT INTO traces SELECT * FROM copy")
    ledger_db.commit()
    with pytest.raises(LedgerError, match="item n2 repeat 0 has two traces at attempt 0"):
        ledger.read(ledger_db, DIRECT)


def test_digests_are_read_in_either_spelling_and_given_back_bare(ledger_db: sqlite3.Connection) -> None:
    bare = "c9065f1bc187dabeb8c01fa634c9cf7825940938510fd311905ba165660dcf6c"
    assert digest_hex("sha256:" + bare) == bare
    assert digest_hex(bare) == bare
    assert digest_prefixed(bare) == digest_prefixed("sha256:" + bare) == "sha256:" + bare
    for bad in ("", "sha256:", "sha256:xyz", "md5:" + bare, bare[:-1], bare.upper()):
        with pytest.raises(LedgerError, match="not a SHA-256 digest"):
            digest_hex(bad)
    ledger_db.execute("UPDATE runs SET dataset_sha256 = substr(dataset_sha256, 8) WHERE run_id = ?", (ANSWER_CI,))
    ledger_db.execute("UPDATE traces SET input_sha256 = substr(input_sha256, 8) WHERE run_id = ?", (ANSWER_CI,))
    ledger_db.execute("UPDATE scores SET judge_prompt_sha256 = substr(judge_prompt_sha256, 8) WHERE judge_prompt_sha256 IS NOT NULL")
    ledger_db.commit()
    result = ledger.read(ledger_db, ANSWER_CI)
    assert result.record.dataset.sha256 == "1900380cb28eab5800ad3d25fa3d08fe6e8284a6f7d67536c0fbb094d66cc655"
    assert all(span.request_sha256.startswith("sha256:") is False for sample in result.samples for span in sample.model_spans)
    assert {score.judge_prompt_sha256 for score in result.scores if score.kind == "model"} == {bare}


def test_the_step_is_the_runs_or_the_one_its_traces_share(ledger_db: sqlite3.Connection) -> None:
    ledger_db.execute("UPDATE runs SET step_id = NULL WHERE run_id = ?", (ANSWER_CI,))
    ledger_db.commit()
    with pytest.raises(LedgerError, match="traces of steps answer, judge; pass step_id"):
        ledger.read(ledger_db, ANSWER_CI)
    assert len(ledger.read(ledger_db, ANSWER_CI, step_id="judge").samples) == 6
    assert ledger.read(ledger_db, ANSWER_CI, step_id="answer").scores
    ledger_db.execute("DELETE FROM scores WHERE trace_id IN (SELECT trace_id FROM traces WHERE step_id = 'judge')")
    ledger_db.execute("DELETE FROM traces WHERE step_id = 'judge'")
    ledger_db.commit()
    assert len(ledger.read(ledger_db, ANSWER_CI).samples) == 6, "one step left: no step_id needed"
    ledger_db.execute("DELETE FROM scores")
    ledger_db.execute("DELETE FROM traces")
    ledger_db.commit()
    empty = ledger.read(ledger_db, ANSWER_CI)
    assert empty.samples == () and empty.scores == () and empty.items == {}


def test_info_and_an_unknown_run(ledger_db: sqlite3.Connection) -> None:
    assert ledger.info(ledger_db, ANSWER_CI) == GigRunInfo(ANSWER_CI, "eval-fixture", "sha256:b806df7b1db8ce58c0ad65575ab820243a0c2edd67b270290f425d4c0608a368", "answer", "ci")
    assert ledger.info(ledger_db, DIRECT) == GigRunInfo(DIRECT, "eval-fixture", "sha256:" + "ab" * 32, "note", None)
    for call in (ledger.read, ledger.info, ledger.raw_prereg):
        with pytest.raises(LedgerError, match="run_nope is not in the ledger"):
            call(ledger_db, "run_nope")


def test_grader_and_scorer_ids_are_the_same_text() -> None:
    for name in (MATCH, "step:judge", "gig_eval_fixture.scorers:exact_match"):
        assert ledger.grader_id_of(name) == name
        assert ledger.scorer_id_of(name) == name


# --- write: a core run into a fresh ledger -----------------------------------------------------------------------


class _Scripted:
    """A core provider answering from a prompt-to-text table, with a fixed identity and usage."""

    identity = ProviderIdentity(provider="scripted", endpoint="memory", adapter="tests.ledger:1", argv=("--fake",))
    capabilities = frozenset({"text", "temperature", "seed"})

    def __init__(self, answers: dict[str, str], *, unsupported: tuple[str, ...] = ()) -> None:
        self.answers = answers
        self.unsupported = unsupported

    def invoke(self, request: ModelRequest, *, cancel: object = None) -> ModelResult:
        now = datetime.now(UTC)
        return ModelResult(
            text=self.answers[request.turns[-1].content],
            finish_reason="stop",
            resolved_model="scripted-1",
            usage=TokenUsage(input_tokens=5, output_tokens=1, total_tokens=6, raw={"billed": 6}),
            cost_status="provider_reported",
            cost_usd=0.001,
            latency_ms=3,
            started_at=now,
            completed_at=now,
            unsupported=self.unsupported,
        )

    def close(self) -> None:
        pass


def _dataset() -> Dataset:
    items = [DatasetItem(id=f"item-{n}", cluster_id=f"cluster-{n % 5}", prompt=f"question {n}", expected="yes", version="2") for n in range(10)]
    return Dataset.of("ten", items, version="3")


def _core_run(tmp_path: Path, *, repeats: int = 1) -> Run:
    answers = {f"question {n}": "yes" if n % 3 else "no" for n in range(10)}
    prereg = Prereg(primary_metric="match", pass_rule="min_ci_lower", margin=0.5, n_planned=10, registered_at=datetime(2026, 12, 1, 9, 30, 0, 250000, tzinfo=UTC), hypothesis="the script says yes")
    return run(
        _dataset(),
        _Scripted(answers),
        [includes(), match()],
        settings=CallSettings(model="scripted", temperature=0.5, seed=7),
        budget=CallBudget(),
        repeats=repeats,
        trace_dir=tmp_path / "traces",
        prereg=prereg,
        tag="written",
    )


def _info(core_run: Run) -> GigRunInfo:
    return GigRunInfo(core_run.record.run_id, GIG, MANIFEST_DIGEST, "solve", "ci")


def test_a_core_run_written_to_the_ledger_reads_back(fresh_db: sqlite3.Connection, tmp_path: Path) -> None:
    core_run = _core_run(tmp_path, repeats=2)
    ledger.write(fresh_db, core_run, _info(core_run))
    again = ledger.read(fresh_db, core_run.record.run_id)

    assert again.record.dataset == core_run.record.dataset
    assert again.record.dataset.sha256 == core_run.record.dataset.sha256 and "sha256:" not in again.record.dataset.sha256
    assert _one(fresh_db, "SELECT dataset_sha256 FROM runs") == "sha256:" + core_run.record.dataset.sha256
    assert again.record.settings == core_run.record.settings and again.record.provider == core_run.record.provider
    assert again.record.prereg == core_run.record.prereg.model_copy(update={"hypothesis": None})
    assert again.record.created_at == _milliseconds(core_run.record.created_at), "the ledger keeps milliseconds"
    assert again.record.calls_made == core_run.record.calls_made == 20
    assert again.record.completed_at is not None
    assert again.record.repeats == 2 and again.record.tag == "written"
    assert again.record.spent_usd == pytest.approx(0.02)
    assert ledger.info(fresh_db, core_run.record.run_id) == _info(core_run)

    assert [sample.trace_id for sample in again.samples] == [sample.trace_id for sample in core_run.samples]
    for before, after in zip(core_run.samples, again.samples, strict=True):
        assert (after.item_id, after.item_version, after.cluster_id, after.repeat_index) == (before.item_id, "2", before.cluster_id, before.repeat_index)
        assert after.input == before.input and after.output_text == before.output_text
        assert (after.output_parsed, after.parse_status, after.outcome, after.error) == (before.output_parsed, before.parse_status, before.outcome, before.error)
        (model_before,) = before.model_spans
        (model_after,) = after.model_spans
        assert model_after.call.settings == model_before.call.settings
        assert model_after.call.identity == model_before.call.identity
        assert model_after.call.usage == model_before.call.usage
        assert (model_after.call.cost_usd, model_after.call.cost_status, model_after.call.latency_ms) == (0.001, "provider_reported", 3)
        assert model_after.call.resolved_model == "scripted-1" and model_after.call.target is None
        assert model_after.request_sha256 == digest_hex(_one(fresh_db, "SELECT input_sha256 FROM traces WHERE trace_id = ?", after.trace_id))
        assert model_after.request_sha256 != model_before.request_sha256, "the ledger digests the input text, core the whole request"
    assert again.values("match") == core_run.values("match") and again.values("includes") == core_run.values("includes")
    assert {(score.score_id, score.grader_id, score.grader_version, score.kind, score.value) for score in again.scores} == {
        (score.score_id, score.grader_id, score.grader_version, score.kind, score.value) for score in core_run.scores
    }
    assert _one(fresh_db, "SELECT count(*) FROM scores WHERE judge_invocation_id IS NOT NULL") == 0
    assert _one(fresh_db, "SELECT count(*) FROM traces WHERE attempt_index != 0 OR prompt_id IS NOT NULL OR adapter_version IS NOT NULL") == 0


def test_writing_a_run_that_is_already_there_changes_nothing(fresh_db: sqlite3.Connection, tmp_path: Path) -> None:
    core_run = _core_run(tmp_path)
    ledger.write(fresh_db, core_run, _info(core_run))
    before = fresh_db.execute("SELECT count(*), (SELECT count(*) FROM scores) FROM traces").fetchone()
    with pytest.raises(LedgerError, match="is already in the ledger"):
        ledger.write(fresh_db, core_run, _info(core_run))
    assert fresh_db.execute("SELECT count(*), (SELECT count(*) FROM scores) FROM traces").fetchone() == before
    assert not fresh_db.in_transaction


def test_a_sample_the_ledger_cannot_store_is_refused_before_any_row(fresh_db: sqlite3.Connection, tmp_path: Path) -> None:
    core_run = _core_run(tmp_path)
    twin = core_run.samples[3].model_copy(update={"input": (Turn(role="user", content="a"), Turn(role="assistant", content="b"), Turn(role="user", content="c"))})
    many = core_run.model_copy(update={"samples": (*core_run.samples[:3], twin, *core_run.samples[4:])})
    with pytest.raises(LedgerError, match=f"sample {twin.trace_id} \\(item item-3\\) has 2 user turns"):
        ledger.write(fresh_db, many, _info(core_run))
    assert _one(fresh_db, "SELECT count(*) FROM runs") == 0
    with pytest.raises(LedgerError, match="names run run_other"):
        ledger.write(fresh_db, core_run, GigRunInfo("run_other", GIG, MANIFEST_DIGEST, "solve"))
    with pytest.raises(LedgerError, match="needs a step_id"):
        ledger.write(fresh_db, core_run, GigRunInfo(core_run.record.run_id, GIG, MANIFEST_DIGEST))
    assert _one(fresh_db, "SELECT count(*) FROM runs") == 0


def test_a_system_turn_and_the_hypothesis_are_dropped_on_write(fresh_db: sqlite3.Connection, tmp_path: Path) -> None:
    core_run = run(
        _dataset(),
        _Scripted({f"question {n}": "yes" for n in range(10)}),
        [includes()],
        settings=CallSettings(model="scripted"),
        budget=CallBudget(),
        system="answer briefly",
        trace_dir=tmp_path / "traces",
    )
    assert core_run.samples[0].input[0].role == "system"
    ledger.write(fresh_db, core_run, GigRunInfo(core_run.record.run_id, GIG, "ab" * 32, "solve"))
    again = ledger.read(fresh_db, core_run.record.run_id)
    assert again.samples[0].input == (Turn(role="user", content="question 0"),)
    assert again.record.prereg is None and again.record.dataset.slice_recipe is None
    assert ledger.info(fresh_db, core_run.record.run_id).manifest_digest == MANIFEST_DIGEST, "stored prefixed"
    assert again.record.dataset == DatasetRef(id="ten", version="3", sha256=core_run.record.dataset.sha256)


# --- the lossy set, exactly ----------------------------------------------------------------------------------------

LOSSY: dict[type[CoreModel], frozenset[str]] = {
    DatasetItem: frozenset({"expected", "turns", "system", "source_ids", "tags", "slice_name", "licence"}),
    CallSettings: frozenset({"max_output_tokens", "json_schema", "tool_choice", "timeout_seconds", "logprobs", "top_logprobs"}),
    Prereg: frozenset({"hypothesis"}),
    RunRecord: frozenset({"trace_path", "prices", "completed_at"}),
    Sample: frozenset({"spans", "final_state"}),
    ModelCall: frozenset({"retry_count", "last_error_class"}),
    ModelSpan: frozenset({"span_id", "parent_id", "request_sha256", "request_turns", "finish_reason", "tool_calls", "turn"}),
    TrialSpan: frozenset({"span_id", "started_at", "completed_at", "turn"}),
    ScoreRecord: frozenset({"judge_span_ids"}),
    Turn: frozenset({"tool_calls", "tool_call_id"}),
}
"""Every core field ``write`` then ``read`` does not give back (the module docstring's core → ledger list)."""

FIXED: dict[type[CoreModel], frozenset[str]] = {
    TrialSpan: frozenset({"schema_id", "kind", "parent_id"}),
    ModelSpan: frozenset({"schema_id", "kind"}),
}
"""Fields that round-trip but only ever hold one value, so they cannot be exercised with a non-default."""


def _preserved(before: CoreModel, after: CoreModel, seen: dict[type[CoreModel], list[CoreModel]]) -> None:
    """Every field outside ``LOSSY`` is equal before and after, nested models included."""

    cls = type(before)
    assert type(after) is cls
    seen.setdefault(cls, []).append(before)
    for name in set(cls.model_fields) - LOSSY.get(cls, frozenset()):
        value, back = getattr(before, name), getattr(after, name)
        if isinstance(value, CoreModel) and back is not None:
            _preserved(value, back, seen)
        else:
            assert value == back, f"{cls.__name__}.{name} does not round-trip and is not listed as lossy"


def _exercised(seen: dict[type[CoreModel], list[CoreModel]]) -> None:
    """Every compared field with a default was seen holding something else; a field that was never set proves nothing."""

    for cls, objects in seen.items():
        for name in set(cls.model_fields) - LOSSY.get(cls, frozenset()) - FIXED.get(cls, frozenset()):
            field = cls.model_fields[name]
            assert field.is_required() or any(getattr(o, name) != field.default for o in objects), (
                f"{cls.__name__}.{name} only ever held its default: list it as lossy or give it a value"
            )


def _trial(sample: Sample) -> TrialSpan:
    (trial,) = (span for span in sample.spans if isinstance(span, TrialSpan))
    return trial


def _full_run(tmp_path: Path, *, replay_of: str) -> Run:
    """A core run with a non-default value in every field the ledger keeps."""

    answers = {f"question {n}": '{"answer": "yes"}' for n in range(10)}
    prereg = Prereg(primary_metric="match", pass_rule="min_ci_lower", margin=0.5, n_planned=10, registered_at=datetime(2026, 12, 1, 9, 30, 0, 250000, tzinfo=UTC), guard_metric="includes", hypothesis="the script says yes")
    core_run = run(
        _dataset(),
        _Scripted(answers, unsupported=("logprobs",)),
        [includes(), match()],
        settings=CallSettings(model="scripted", temperature=0.5, top_p=0.9, seed=7, output_mode="json", retry=RetryPolicy(attempts=2, backoff_seconds=0.5)),
        budget=CallBudget(),
        repeats=2,
        trace_dir=tmp_path / "traces",
        prereg=prereg,
        tag="full",
    )
    failure = CallError(code="timeout", message="the script hung", retryable=True)
    samples = []
    for index, sample in enumerate(core_run.samples):
        trial, model = _trial(sample), sample.model_spans[0]
        failed = index == 0
        trial = trial.model_copy(update={"outcome": "failed" if failed else trial.outcome, "error": failure if failed else None})
        model = model.model_copy(
            update={
                "started_at": _milliseconds(model.started_at),
                "completed_at": _milliseconds(model.completed_at),
                "error": failure if failed else None,
                "call": model.call.model_copy(update={"target": "scripted"}),
            }
        )
        samples.append(sample.model_copy(update={
            "recorded_at": _milliseconds(sample.recorded_at),
            "outcome": trial.outcome,
            "error": trial.error,
            "spans": (trial, model),
        }))
    scores = [
        score.model_copy(update={
            "recorded_at": _milliseconds(score.recorded_at),
            "explanation": "because",
            "judge_model": "judge-1" if score.grader_id == "includes" else None,
            "judge_prompt_sha256": "cd" * 32 if score.grader_id == "includes" else None,
            "position_swapped": False if score.grader_id == "includes" else None,
            "kind": "model" if score.grader_id == "includes" else "code",
        })
        for score in core_run.scores
    ]
    record = core_run.record.model_copy(update={
        "created_at": _milliseconds(core_run.record.created_at),
        "replay_of": replay_of,
        "dataset": core_run.record.dataset.model_copy(update={"slice_recipe": SliceRecipe(recipe="easy", count=10, filter="cluster != 4", stratification={"cluster": 2}), "seed": 11}),
    })
    return core_run.model_copy(update={"record": record, "samples": tuple(samples), "scores": tuple(scores)})


def test_the_lossy_set_is_exactly_the_documented_one(fresh_db: sqlite3.Connection, tmp_path: Path) -> None:
    earlier = _core_run(tmp_path / "earlier")
    ledger.write(fresh_db, earlier, _info(earlier))
    core_run = _full_run(tmp_path, replay_of=earlier.record.run_id)
    ledger.write(fresh_db, core_run, _info(core_run))
    again = ledger.read(fresh_db, core_run.record.run_id)

    seen: dict[type[CoreModel], list[CoreModel]] = {}
    _preserved(core_run.record, again.record, seen)
    for item in _dataset().items:
        _preserved(item, item, seen)
    for before, after in zip(core_run.samples, again.samples, strict=True):
        _preserved(before, after, seen)
        _preserved(_trial(before), _trial(after), seen)
        (model_before,) = before.model_spans
        (model_after,) = after.model_spans
        _preserved(model_before, model_after, seen)
    for before, after in zip(sorted(core_run.scores, key=lambda s: s.score_id), sorted(again.scores, key=lambda s: s.score_id), strict=True):
        _preserved(before, after, seen)
    _exercised(seen)
    assert set(seen) >= {RunRecord, DatasetRef, SliceRecipe, CallSettings, RetryPolicy, ProviderIdentity, Prereg, DatasetItem, Sample, TrialSpan, ModelSpan, ModelCall, TokenUsage, CallError, ScoreRecord}


# --- malformed rows ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("column", "value"),
    [("error", '{"message": "x", "retryable": false}'), ("error", "[1]"), ("error", '"timeout"'), ("usage", "[]"), ("usage", '"6"')],
)
def test_malformed_error_and_usage_json_are_ledger_errors(ledger_db: sqlite3.Connection, column: str, value: str) -> None:
    trace_id = _one(ledger_db, "SELECT trace_id FROM traces WHERE run_id = ? ORDER BY trace_id LIMIT 1", ANSWER_CI)
    ledger_db.execute(f"UPDATE traces SET {column} = ? WHERE trace_id = ?", (value, trace_id))
    ledger_db.commit()
    with pytest.raises(LedgerError, match=str(trace_id)):
        ledger.read(ledger_db, ANSWER_CI)


@pytest.mark.parametrize("value", ['{"recipe": "easy", "count": "3"}', '{"recipe": "easy", "count": true}', '{"recipe": "easy", "count": 3, "filter": 7}'])
def test_a_recipe_that_does_not_fit_slice_recipe_is_a_ledger_error(ledger_db: sqlite3.Connection, value: str) -> None:
    ledger_db.execute("UPDATE runs SET dataset_slice_recipe = ? WHERE run_id = ?", (value, ANSWER_CI))
    ledger_db.commit()
    with pytest.raises(LedgerError, match="SliceRecipe"):
        ledger.read(ledger_db, ANSWER_CI)


def test_the_fixture_is_at_this_gigais_schema_version() -> None:
    connection = sqlite3.connect(f"file:{FIXTURE}?mode=ro", uri=True)
    try:
        assert _one(connection, "PRAGMA user_version") == records.SCHEMA_VERSION == 1
    finally:
        connection.close()


def test_ledger_error_is_a_value_error() -> None:
    assert issubclass(LedgerError, ValueError)
