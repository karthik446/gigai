"""``ledger.recover``: the trace file of a run that died lands in the ledger, once, as far as it got."""

from __future__ import annotations

import shutil
import sqlite3
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from gigai.evals import ledger, records
from gigai.evals.ledger import GigRunInfo, LedgerError
from gigai_core.budget import CallBudget
from gigai_core.dataset import Dataset, DatasetItem
from gigai_core.graders.lifted import includes
from gigai_core.providers import CallSettings, ModelRequest, ModelResult, ProviderIdentity, TokenUsage
from gigai_core.run import run
from gigai_core.trace import TraceSchemaError

GIG = "recover-gig"
ANSWERED = 3
INFO = GigRunInfo("run_placeholder", GIG, "sha256:" + "cd" * 32, "solve", "ci")


class _Stalling:
    """Answers ``answered`` calls, then never returns: the child process is killed while it waits."""

    identity = ProviderIdentity(provider="stalling", endpoint="memory", adapter="tests.ledger:1")
    capabilities = frozenset({"text", "temperature"})

    def __init__(self, answered: int | None) -> None:
        self.answered = answered
        self.calls = 0

    def invoke(self, request: ModelRequest, *, cancel: object = None) -> ModelResult:
        if self.answered is not None and self.calls >= self.answered:
            time.sleep(3600)
        self.calls += 1
        now = datetime.now(UTC)
        return ModelResult(
            text=f"yes to {request.turns[-1].content}",
            finish_reason="stop",
            resolved_model="stalling-1",
            usage=TokenUsage(input_tokens=4, output_tokens=2, total_tokens=6, raw={}),
            cost_status="provider_reported",
            cost_usd=0.002,
            latency_ms=1,
            started_at=now,
            completed_at=now,
        )

    def close(self) -> None:
        pass


def dataset() -> Dataset:
    items = [DatasetItem(id=f"item-{n}", cluster_id=f"c-{n}", prompt=f"q {n}", expected="yes", version="1") for n in range(6)]
    return Dataset.of("six", items, version="1")


def child_main(trace_dir: str) -> None:
    """The process under test: a core run that stalls on its fourth call."""

    run(dataset(), _Stalling(ANSWERED), [includes()], settings=CallSettings(model="stalling", temperature=0.0), budget=CallBudget(), trace_dir=Path(trace_dir))


@pytest.fixture
def fresh_db(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    connection = records.open_evals_db(GIG, tmp_path / "home")
    try:
        yield connection
    finally:
        connection.close()


def _count(connection: sqlite3.Connection, query: str, *params: object) -> int:
    return connection.execute(query, params).fetchone()[0]


def _killed_run(tmp_path: Path) -> Path:
    """Start the child, wait for ``ANSWERED`` finished trials in its trace file, SIGKILL it; returns the trace file."""

    trace_dir = tmp_path / "traces"
    trace_dir.mkdir()
    code = f"import sys; sys.path.insert(0, {str(Path(__file__).parent)!r}); import test_ledger_recover; test_ledger_recover.child_main({str(trace_dir)!r})"
    child = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            files = list(trace_dir.glob("*.jsonl"))
            if files and files[0].read_text().count('"kind":"trial"') >= ANSWERED:
                break
            if child.poll() is not None:
                raise AssertionError(f"the child exited on its own: {child.stderr.read()}")
            time.sleep(0.05)
        else:
            raise AssertionError("the child never wrote three finished trials")
    finally:
        child.kill()
        child.wait()
    (trace_path,) = trace_dir.glob("*.jsonl")
    assert '"kind":"model_call"' in trace_path.read_text()
    return trace_path


def test_a_killed_run_is_recovered_once_and_stays_unfinished(fresh_db: sqlite3.Connection, tmp_path: Path) -> None:
    trace_path = _killed_run(tmp_path)
    info = replace(INFO, run_id=trace_path.stem)
    assert _count(fresh_db, "SELECT count(*) FROM runs") == 0, "the dead run never reached the ledger"

    recovered = ledger.recover(fresh_db, trace_path, info, dataset=dataset())
    assert recovered == ledger.RecoveredRun(run_id=info.run_id, traces=ANSWERED, skipped=0, torn=False)
    assert _count(fresh_db, "SELECT count(*) FROM traces WHERE run_id = ?", info.run_id) == ANSWERED
    assert fresh_db.execute("SELECT calls_made, step_id, suite, dataset_id FROM runs WHERE run_id = ?", (info.run_id,)).fetchone() == (None, "solve", "ci", "six")
    assert not fresh_db.in_transaction

    result = ledger.read(fresh_db, info.run_id)
    assert result.record.completed_at is None and result.record.calls_made == 0
    assert [(sample.item_id, sample.outcome, sample.output_text) for sample in result.samples] == [(f"item-{n}", "succeeded", f"yes to q {n}") for n in range(ANSWERED)]
    assert result.scores == (), "scores are never recovered"
    for sample in result.samples:
        (model,) = sample.model_spans
        assert model.call.resolved_model == "stalling-1" and model.call.cost_usd == 0.002 and model.call.settings.temperature == 0.0
        assert sample.trace_id.startswith("trace_") and "span_" not in sample.trace_id
    assert result.record.dataset.sha256 == dataset().ref.sha256
    assert result.record.provider == _Stalling.identity and result.record.settings == CallSettings(model="stalling", temperature=0.0)

    again = ledger.recover(fresh_db, trace_path, info, dataset=dataset())
    assert again == ledger.RecoveredRun(run_id=info.run_id, traces=0, skipped=ANSWERED, torn=False)
    assert _count(fresh_db, "SELECT count(*) FROM traces WHERE run_id = ?", info.run_id) == ANSWERED
    assert ledger.recover(fresh_db, trace_path, info).traces == 0, "the runs row is there now: no dataset needed"


def test_a_torn_last_line_is_reported_and_the_whole_lines_land(fresh_db: sqlite3.Connection, tmp_path: Path) -> None:
    trace_path = _killed_run(tmp_path)
    info = replace(INFO, run_id=trace_path.stem)
    whole = trace_path.read_text()
    last = whole.rstrip("\n").rsplit("\n", 1)[1]
    torn = tmp_path / "torn" / trace_path.name
    torn.parent.mkdir()
    torn.write_text(whole + last[: len(last) // 2])

    recovered = ledger.recover(fresh_db, torn, info, dataset=dataset())
    assert recovered == ledger.RecoveredRun(run_id=info.run_id, traces=ANSWERED, skipped=0, torn=True)
    assert _count(fresh_db, "SELECT count(*) FROM traces WHERE run_id = ?", info.run_id) == ANSWERED

    broken = tmp_path / "broken" / trace_path.name
    broken.parent.mkdir()
    lines = whole.splitlines()
    lines[1] = lines[1][: len(lines[1]) // 2]
    broken.write_text("\n".join(lines) + "\n")
    with pytest.raises(TraceSchemaError):
        ledger.recover(fresh_db, broken, info, dataset=dataset())

    nonsense = '{"schema_id": "gigai-core-trace:1", "kind": "nonsense"}'
    for name, text in (("whole", whole + nonsense + "\n"), ("unterminated", whole + nonsense)):
        path = tmp_path / name / trace_path.name
        path.parent.mkdir()
        path.write_text(text)
        with pytest.raises(TraceSchemaError):
            ledger.recover(fresh_db, path, info, dataset=dataset())
    assert _count(fresh_db, "SELECT count(*) FROM traces WHERE run_id = ?", info.run_id) == ANSWERED, "a broken file writes nothing"


def test_a_trace_file_of_an_unknown_run_needs_its_dataset(fresh_db: sqlite3.Connection, tmp_path: Path) -> None:
    trace_path = _killed_run(tmp_path)
    info = replace(INFO, run_id=trace_path.stem)
    with pytest.raises(LedgerError, match="is not in the ledger and no dataset was given"):
        ledger.recover(fresh_db, trace_path, info)
    assert _count(fresh_db, "SELECT count(*) FROM runs") == 0
    assert ledger.recover(fresh_db, trace_path, replace(INFO, run_id="run_other"), dataset=dataset()).traces == ANSWERED, "the file name is not the run id"
    with pytest.raises(LedgerError, match="needs a step_id"):
        ledger.recover(fresh_db, trace_path, GigRunInfo(info.run_id, GIG, INFO.manifest_digest), dataset=dataset())


def test_recovering_a_finished_run_matches_writing_it_minus_the_scores(tmp_path: Path) -> None:
    core_run = run(dataset(), _Stalling(None), [includes()], settings=CallSettings(model="stalling", temperature=0.0), budget=CallBudget(), trace_dir=tmp_path / "traces", tag="whole")
    info = replace(INFO, run_id=core_run.record.run_id)
    written = records.open_evals_db(GIG, tmp_path / "written")
    recovered = records.open_evals_db(GIG, tmp_path / "recovered")
    try:
        ledger.write(written, core_run, info)
        assert ledger.recover(recovered, Path(core_run.record.trace_path), info, dataset=dataset()) == ledger.RecoveredRun(run_id=info.run_id, traces=6, skipped=0, torn=False)
        a = ledger.read(written, info.run_id)
        b = ledger.read(recovered, info.run_id)
    finally:
        written.close()
        recovered.close()

    assert [sample.trace_id for sample in a.samples] == [sample.trace_id for sample in core_run.samples]
    assert [sample.trace_id for sample in b.samples] == ["trace_" + sample.spans[0].span_id.removeprefix("span_") for sample in core_run.samples], "the trial span names a recovered trace"
    anonymous = {"trace_id": "", "recorded_at": None, "spans": ()}
    for one, other in zip(a.samples, b.samples, strict=True):
        assert one.model_copy(update=anonymous) == other.model_copy(update=anonymous)
        assert one.model_spans[0].call == other.model_spans[0].call
    assert a.scores and b.scores == ()
    assert a.record.calls_made == 6 and b.record.calls_made == 0
    assert a.record.completed_at is not None and b.record.completed_at is None
    assert a.record.created_at <= b.record.created_at <= a.samples[0].model_spans[0].started_at, "a recovered run starts at its first span"
    unknowable = {"calls_made": 0, "completed_at": None, "tag": None, "created_at": b.record.created_at}
    assert a.record.model_copy(update=unknowable) == b.record
    assert a.record.tag == "whole" and b.record.tag is None, "the tag lives on the core run, not in its trace file"


def test_recover_copes_with_a_trace_file_moved_elsewhere(fresh_db: sqlite3.Connection, tmp_path: Path) -> None:
    trace_path = _killed_run(tmp_path)
    moved = tmp_path / "elsewhere" / "any-name.jsonl"
    moved.parent.mkdir()
    shutil.move(trace_path, moved)
    info = replace(INFO, run_id=trace_path.stem)
    assert ledger.recover(fresh_db, moved, info, dataset=dataset()).traces == ANSWERED
