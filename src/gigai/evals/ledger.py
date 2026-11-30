"""The per-gig 0.3.x ledger (``evals.sqlite``) read as, and written from, a gigai-core ``Run``.

Core never sees the ledger: ``read`` lifts one run's rows into ``gigai_core.run.Run`` (so ``compare``, ``gate`` and
``save_run`` take it), ``write`` stores a core run as 0.3.x rows, and ``recover`` rebuilds the trace rows of a run
whose process died from core's span file. Every digest the ledger stores is ``sha256:``-prefixed; core keeps bare hex.
``digest_hex`` and ``digest_prefixed`` accept either spelling.

What the two shapes cannot carry for each other (lossy, by design; ``tests/behaviors/evals/test_ledger.py`` asserts
this set exactly against the core models' fields):

* ledger → core: ``prompt_id``/``prompt_version``/``prompt_sha256``, ``schema_sha256``, ``adapter_version``, the
  ``estimate_usd`` of a priced call, a score's ``"human"`` kind, and an ablation prereg (its extra keys and date-only
  ``registered_at`` do not fit ``Prereg``; ``raw_prereg`` gives the stored mapping). A trace with no ``cluster_id``
  clusters on its item id. Other attempts than the one chosen and their scores are not read. ``RunRecord.settings``
  and ``provider`` are those of the step's first model-bearing trace; ``completed_at`` is the last recorded row.
* core → ledger: ``DatasetItem.expected``/``turns``/``system``/``source_ids``/``tags``/``slice_name``/``licence``
  (the ledger keeps an item's id, cluster, version and prompt); ``CallSettings.max_output_tokens``/``json_schema``/
  ``tool_choice``/``timeout_seconds``/``logprobs``/``top_logprobs``; ``Prereg.hypothesis``;
  ``RunRecord.trace_path``/``prices``/``completed_at`` (the ledger has no column; ``spent_usd`` round-trips only
  when the subject spans carry the run's whole spend); every system and assistant turn of ``Sample.input``;
  ``Sample.final_state``; ``ModelCall.retry_count``/``last_error_class``; ``ModelSpan.finish_reason``/``turn``/
  ``request_turns``/``tool_calls`` and the tool fields of its ``last_turn``; span ids (a read sample's spans are
  named after its trace id); ``request_sha256`` (the ledger digests the input text; a read span carries that digest);
  the ``TrialSpan``'s own ``started_at``/``completed_at`` (read back as the model call's start and the row's
  ``recorded_at``); every span but the subject model call, including judge calls (``judge_span_ids``;
  ``judge_invocation_id`` stays NULL); and timestamps below the millisecond.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from gigai_core.dataset import Dataset, DatasetItem, DatasetRef, SliceRecipe
from gigai_core.providers import CallSettings, ProviderIdentity, RetryPolicy, TokenUsage, Turn
from gigai_core.records import Prereg, RunRecord
from gigai_core.run import Run
from gigai_core.sample import Sample
from gigai_core.score import ScoreRecord
from gigai_core.trace import CallError, ModelCall, ModelSpan, Span, TraceSchemaError, TrialSpan, read_spans

from . import records

_PREFIX = "sha256:"
_HEX = frozenset("0123456789abcdef")
#: The gigai prereg shape (``evals.run._prereg``); an ablation prereg has more keys and is not a core ``Prereg``.
_PREREG_KEYS = frozenset({"primary_metric", "pass_rule", "margin", "n_planned", "registered_at", "guard_metric"})
_TRACE_COLUMNS = (
    "rowid",
    "trace_id",
    "item_id",
    "item_version",
    "cluster_id",
    "repeat_index",
    "attempt_index",
    "input",
    "input_sha256",
    "output_raw_text",
    "output_parsed",
    "parse_status",
    "model_id",
    "model_provider",
    "model_endpoint",
    "model_adapter",
    "model_name",
    "resolved_model",
    "argv",
    "temperature",
    "top_p",
    "seed",
    "output_mode",
    "retry_policy",
    "settings_unsupported",
    "usage",
    "latency_ms",
    "started_at",
    "completed_at",
    "cost_usd",
    "outcome",
    "error",
    "recorded_at",
)
_SCORE_COLUMNS = (
    "score_id",
    "trace_id",
    "scorer_id",
    "scorer_version",
    "value",
    "explanation",
    "judge_model",
    "judge_prompt_sha256",
    "position_swapped",
    "judge_invocation_id",
    "recorded_at",
)


class LedgerError(ValueError):
    """A ledger row or a core run that cannot be carried across: the message names the run, trace or sample."""


@dataclass(frozen=True)
class GigRunInfo:
    """What the ledger keeps about a run and core does not: the gig, its manifest digest, the step and the suite."""

    run_id: str
    gig: str
    manifest_digest: str
    step_id: str | None = None
    suite: str | None = None


@dataclass(frozen=True)
class RecoveredRun:
    """What ``recover`` did: trace rows written, trials it found already recorded, and whether the file was torn."""

    run_id: str
    traces: int
    skipped: int
    torn: bool


# --- digests and ids -------------------------------------------------------------------------------------------


def digest_hex(value: str) -> str:
    """The bare hex of a SHA-256 digest written either way (``sha256:<hex>`` or ``<hex>``)."""

    hex_part = value[len(_PREFIX) :] if value.startswith(_PREFIX) else value
    if len(hex_part) != 64 or not set(hex_part) <= _HEX:
        raise LedgerError(f"not a SHA-256 digest: {value!r}")
    return hex_part


def digest_prefixed(value: str) -> str:
    """The ``sha256:<hex>`` spelling of a digest written either way."""

    return _PREFIX + digest_hex(value)


def grader_id_of(scorer_id: str) -> str:
    """The core grader id of a ledger ``scorer_id``: the same text (``module:function`` or ``step:<judge>``)."""

    return scorer_id


def scorer_id_of(grader_id: str) -> str:
    """The ledger ``scorer_id`` of a core grader id: the same text. The pair keeps a future rename in one place."""

    return grader_id


# --- read --------------------------------------------------------------------------------------------------------


def info(connection: sqlite3.Connection, run_id: str) -> GigRunInfo:
    """The gig-side facts of run ``run_id``; ``LedgerError`` when the run is not recorded."""

    row = connection.execute(
        "SELECT gig, manifest_digest, step_id, suite FROM runs WHERE run_id = ?", (run_id,)
    ).fetchone()
    if row is None:
        raise LedgerError(f"run {run_id} is not in the ledger")
    return GigRunInfo(run_id, row[0], row[1], row[2], row[3])


def raw_prereg(connection: sqlite3.Connection, run_id: str) -> Mapping[str, Any] | None:
    """The prereg of run ``run_id`` exactly as stored (any shape), or ``None``; ``LedgerError`` for an unknown run."""

    row = connection.execute("SELECT prereg FROM runs WHERE run_id = ?", (run_id,)).fetchone()
    if row is None:
        raise LedgerError(f"run {run_id} is not in the ledger")
    if row[0] is None:
        return None
    try:
        parsed = json.loads(row[0])
    except ValueError:
        return None
    return parsed if isinstance(parsed, Mapping) else None


def read(connection: sqlite3.Connection, run_id: str, *, step_id: str | None = None, attempt: int | None = None) -> Run:
    """Run ``run_id`` as a core ``Run``.

    The samples are the traces of one step: ``step_id``, else the run's ``step_id``, else the one step its traces
    share (``LedgerError`` when they span several). Per item and repeat the highest ``attempt_index`` is the trial
    (``attempt`` picks a given one instead); two rows at that attempt are a ``LedgerError``. Each sample carries a
    ``TrialSpan`` and, when the row recorded a model call, a ``ModelSpan``; a judge scorer's own trace row
    (``scores.judge_invocation_id``) is folded in as a further ``ModelSpan`` under the sample and named by the score's
    ``judge_span_ids``. Scores of the chosen rows only.
    """

    row = connection.execute(
        "SELECT dataset_id, dataset_version, dataset_sha256, dataset_slice_recipe, dataset_seed, prereg, step_id,"
        " tag, k, replay_of, calls_made, created_at FROM runs WHERE run_id = ?",
        (run_id,),
    ).fetchone()
    if row is None:
        raise LedgerError(f"run {run_id} is not in the ledger")
    step = step_id or row[6] or _only_step(connection, run_id)
    traces = _chosen(connection, run_id, step, attempt)
    scores, judge_spans = _scores(connection, run_id, [trace["trace_id"] for trace in traces])
    try:
        samples = tuple(_sample(trace, run_id, judge_spans.get(trace["trace_id"], ())) for trace in traces)
        items = _items(traces)
        first_call = next((trace for trace in traces if trace["model_name"] is not None), None)
        record = RunRecord(
            run_id=run_id,
            dataset=DatasetRef(
                id=row[0],
                version=row[1],
                sha256=digest_hex(row[2]),
                slice_recipe=_slice_recipe(row[3]),
                seed=row[4],
            ),
            settings=_settings(first_call) if first_call is not None else CallSettings(model=""),
            provider=_identity(first_call) if first_call is not None else ProviderIdentity(provider="", endpoint="", adapter=""),
            created_at=_when(row[11]),
            completed_at=_completed_at(connection, run_id) if row[10] is not None else None,
            prereg=_core_prereg(raw_prereg(connection, run_id)),
            spent_usd=float(
                connection.execute("SELECT coalesce(sum(cost_usd), 0.0) FROM traces WHERE run_id = ?", (run_id,)).fetchone()[0]
            ),
            calls_made=row[10] or 0,
            repeats=row[8] or 1,
            tag=row[7],
            replay_of=row[9],
        )
    except ValueError as exc:
        raise LedgerError(f"run {run_id}: {exc}") from exc
    return Run(record=record, items=items, samples=samples, scores=scores)


def _only_step(connection: sqlite3.Connection, run_id: str) -> str | None:
    steps = [row[0] for row in connection.execute("SELECT DISTINCT step_id FROM traces WHERE run_id = ?", (run_id,))]
    if len(steps) > 1:
        raise LedgerError(f"run {run_id} has traces of steps {', '.join(sorted(steps))}; pass step_id")
    return steps[0] if steps else None


def _chosen(connection: sqlite3.Connection, run_id: str, step: str | None, attempt: int | None) -> list[dict[str, Any]]:
    """The trace rows that are the run's trials, in rowid order: one per item and repeat."""

    if step is None:
        return []
    chosen: dict[tuple[str, int], dict[str, Any]] = {}
    query = f"SELECT {', '.join(_TRACE_COLUMNS)} FROM traces WHERE run_id = ? AND step_id = ? ORDER BY rowid"
    for values in connection.execute(query, (run_id, step)):
        trace = dict(zip(_TRACE_COLUMNS, values, strict=True))
        if attempt is not None and trace["attempt_index"] != attempt:
            continue
        key = (trace["item_id"], trace["repeat_index"])
        current = chosen.get(key)
        if current is None or trace["attempt_index"] > current["attempt_index"]:
            chosen[key] = trace
        elif trace["attempt_index"] == current["attempt_index"]:
            raise LedgerError(
                f"run {run_id} step {step} item {key[0]} repeat {key[1]} has two traces at attempt"
                f" {trace['attempt_index']}: {current['trace_id']} and {trace['trace_id']}"
            )
    return sorted(chosen.values(), key=lambda trace: trace["rowid"])


def _scores(
    connection: sqlite3.Connection, run_id: str, trace_ids: Sequence[str]
) -> tuple[tuple[ScoreRecord, ...], dict[str, tuple[ModelSpan, ...]]]:
    """The scores of ``trace_ids`` and, per trace, the judge trace rows they point at as ``ModelSpan``."""

    scores: list[ScoreRecord] = []
    judge_spans: dict[str, dict[str, ModelSpan]] = {}
    query = f"SELECT {', '.join(_SCORE_COLUMNS)} FROM scores WHERE trace_id = ? ORDER BY rowid"
    for trace_id in trace_ids:
        for values in connection.execute(query, (trace_id,)):
            score = dict(zip(_SCORE_COLUMNS, values, strict=True))
            judge_id = score["judge_invocation_id"]
            span_ids: tuple[str, ...] = ()
            if judge_id is not None:
                spans = judge_spans.setdefault(trace_id, {})
                if judge_id not in spans:
                    judge = _judge_row(connection, run_id, judge_id)
                    if judge is not None:
                        spans[judge_id] = _model_span(judge, span_id=judge_id, parent_id=trace_id)
                if judge_id in spans:
                    span_ids = (judge_id,)
            try:
                scores.append(
                    ScoreRecord(
                        score_id=score["score_id"],
                        trace_id=trace_id,
                        grader_id=grader_id_of(score["scorer_id"]),
                        grader_version=score["scorer_version"],
                        kind="model" if score["judge_model"] is not None else "code",
                        value=float(score["value"]),
                        explanation=score["explanation"],
                        judge_model=score["judge_model"],
                        judge_prompt_sha256=None if score["judge_prompt_sha256"] is None else digest_hex(score["judge_prompt_sha256"]),
                        position_swapped=None if score["position_swapped"] is None else bool(score["position_swapped"]),
                        judge_span_ids=span_ids,
                        recorded_at=_when(score["recorded_at"]),
                    )
                )
            except ValueError as exc:
                raise LedgerError(f"score {score['score_id']} of trace {trace_id}: {exc}") from exc
    return tuple(scores), {trace_id: tuple(spans.values()) for trace_id, spans in judge_spans.items()}


def _judge_row(connection: sqlite3.Connection, run_id: str, trace_id: str) -> dict[str, Any] | None:
    query = f"SELECT {', '.join(_TRACE_COLUMNS)} FROM traces WHERE run_id = ? AND trace_id = ?"
    values = connection.execute(query, (run_id, trace_id)).fetchone()
    return None if values is None else dict(zip(_TRACE_COLUMNS, values, strict=True))


def _items(traces: Sequence[Mapping[str, Any]]) -> dict[str, DatasetItem]:
    items: dict[str, DatasetItem] = {}
    for trace in traces:
        if trace["item_id"] not in items:
            items[trace["item_id"]] = DatasetItem(
                id=trace["item_id"],
                cluster_id=trace["cluster_id"] or trace["item_id"],
                expected=None,
                prompt=trace["input"],
                version=trace["item_version"],
            )
    return items


def _sample(trace: Mapping[str, Any], run_id: str, judge_spans: tuple[ModelSpan, ...]) -> Sample:
    try:
        recorded_at = _when(trace["recorded_at"])
        error = _call_error(trace["error"], trace["trace_id"])
        spans: list[Span] = [
            TrialSpan(
                span_id=trace["trace_id"],
                turn=0,
                started_at=_when(trace["started_at"]) if trace["started_at"] else recorded_at,
                completed_at=recorded_at,
                item_id=trace["item_id"],
                repeat_index=trace["repeat_index"],
                outcome=trace["outcome"],
                error=error,
            )
        ]
        if trace["model_name"] is not None:
            spans.append(_model_span(trace, span_id=f"{trace['trace_id']}/model", parent_id=trace["trace_id"]))
        spans.extend(judge_spans)
        return Sample(
            trace_id=trace["trace_id"],
            run_id=run_id,
            item_id=trace["item_id"],
            item_version=trace["item_version"],
            cluster_id=trace["cluster_id"] or trace["item_id"],
            repeat_index=trace["repeat_index"],
            input=(Turn(role="user", content=trace["input"]),),
            output_text=trace["output_raw_text"],
            output_parsed=None if trace["output_parsed"] is None else json.loads(trace["output_parsed"]),
            parse_status=trace["parse_status"],
            outcome=trace["outcome"],
            error=error,
            spans=tuple(spans),
            recorded_at=recorded_at,
        )
    except ValueError as exc:
        raise LedgerError(f"trace {trace['trace_id']}: {exc}") from exc


def _model_span(trace: Mapping[str, Any], *, span_id: str, parent_id: str) -> ModelSpan:
    try:
        return _model_span_of(trace, span_id=span_id, parent_id=parent_id)
    except ValueError as exc:
        raise LedgerError(f"trace {trace['trace_id']}: {exc}") from exc


def _model_span_of(trace: Mapping[str, Any], *, span_id: str, parent_id: str) -> ModelSpan:
    recorded_at = _when(trace["recorded_at"])
    usage = _object(trace["usage"], "usage", trace["trace_id"])
    cost_status = usage.get("cost_status") or ("provider_reported" if trace["cost_usd"] is not None else "unavailable")
    call = ModelCall(
        identity=_identity(trace),
        target=trace["model_id"],
        settings=_settings(trace),
        resolved_model=trace["resolved_model"] or trace["model_name"] or "",
        usage=TokenUsage(
            input_tokens=usage.get("input_tokens"),
            output_tokens=usage.get("output_tokens"),
            total_tokens=usage.get("total_tokens"),
            raw=usage.get("raw") or {},
        ),
        cost_usd=trace["cost_usd"],
        cost_status=cost_status,
        latency_ms=trace["latency_ms"] or 0,
        unsupported=tuple(json.loads(trace["settings_unsupported"])),
    )
    return ModelSpan(
        span_id=span_id,
        parent_id=parent_id,
        turn=0,
        started_at=_when(trace["started_at"]) if trace["started_at"] else recorded_at,
        completed_at=_when(trace["completed_at"]) if trace["completed_at"] else recorded_at,
        call=call,
        request_sha256=digest_hex(trace["input_sha256"]),
        last_turn=Turn(role="user", content=trace["input"]),
        text=trace["output_raw_text"],
        finish_reason="unknown",
        error=_call_error(trace["error"], trace["trace_id"]),
    )


def _identity(trace: Mapping[str, Any]) -> ProviderIdentity:
    return ProviderIdentity(
        provider=trace["model_provider"] or "",
        endpoint=trace["model_endpoint"] or "",
        adapter=trace["model_adapter"] or "",
        argv=tuple(json.loads(trace["argv"])),
    )


def _settings(trace: Mapping[str, Any]) -> CallSettings:
    retry = None if trace["retry_policy"] is None else json.loads(trace["retry_policy"])
    return CallSettings(
        model=trace["model_name"] or "",
        temperature=trace["temperature"],
        top_p=trace["top_p"],
        seed=trace["seed"],
        output_mode=trace["output_mode"] or "text",
        retry=RetryPolicy() if retry is None else RetryPolicy(attempts=retry["attempts"], backoff_seconds=float(retry["backoff_seconds"])),
    )


def _call_error(text: str | None, trace_id: str) -> CallError | None:
    if text is None:
        return None
    try:
        return CallError.model_validate(_object(text, "error", trace_id))
    except ValueError as exc:
        raise LedgerError(f"trace {trace_id}: error {text!r} is not a call error: {exc}") from exc


def _object(text: str, column: str, trace_id: str) -> dict[str, Any]:
    """A JSON column that must hold an object."""

    try:
        value = json.loads(text)
    except ValueError as exc:
        raise LedgerError(f"trace {trace_id}: {column} is not JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise LedgerError(f"trace {trace_id}: {column} is not a JSON object: {text!r}")
    return value


def _completed_at(connection: sqlite3.Connection, run_id: str) -> datetime | None:
    """The last ``recorded_at`` of the run's traces and scores."""

    latest = connection.execute(
        "SELECT max(latest) FROM (SELECT max(recorded_at) AS latest FROM traces WHERE run_id = ?"
        " UNION ALL SELECT max(scores.recorded_at) FROM scores JOIN traces USING (trace_id) WHERE traces.run_id = ?)",
        (run_id, run_id),
    ).fetchone()[0]
    return None if latest is None else _when(latest)


def _core_prereg(raw: Mapping[str, Any] | None) -> Prereg | None:
    """The gigai-shape prereg as a core ``Prereg``; any other shape (an ablation's, a hand-edited one) is ``None``."""

    if raw is None or set(raw) != _PREREG_KEYS:
        return None
    try:
        return Prereg(
            primary_metric=raw["primary_metric"],
            pass_rule=raw["pass_rule"],
            margin=float(raw["margin"]),
            n_planned=raw["n_planned"],
            registered_at=_when(raw["registered_at"]),
            guard_metric=raw["guard_metric"],
        )
    except (TypeError, ValueError):
        return None


def _slice_recipe(text: str) -> SliceRecipe | None:
    """The stored slice recipe: ``{}`` is none; an object with a ``recipe`` string is a gig's recipe and must fit
    ``SliceRecipe`` field by field (``LedgerError`` otherwise); any other object (no ``recipe``, or ``null``) keeps
    its canonical JSON text under ``recipe`` with its integer ``count`` (or ``items``, else 0)."""

    raw = json.loads(text)
    if not isinstance(raw, Mapping) or not raw:
        return None
    if isinstance(raw.get("recipe"), str):
        try:
            return SliceRecipe.model_validate(dict(raw))
        except ValueError as exc:
            raise LedgerError(f"slice recipe {text!r} does not fit SliceRecipe: {exc}") from exc
    count = next((raw[key] for key in ("count", "items") if type(raw.get(key)) is int), 0)
    return SliceRecipe(recipe=records._json(raw), count=count)


def _when(text: str) -> datetime:
    """A ledger timestamp (``2026-11-30T18:43:30.847Z``) as an aware datetime; a naive one is read as UTC."""

    moment = datetime.fromisoformat(text)
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


# --- write -------------------------------------------------------------------------------------------------------


def write(connection: sqlite3.Connection, run: Run, run_info: GigRunInfo) -> None:
    """Store a core ``run`` as 0.3.x rows: one ``runs`` row with ``calls_made`` set, one trace per sample (always
    ``attempt_index`` 0, under ``run_info.step_id``) and its scores, in one transaction. Refuses (``LedgerError``,
    nothing written) a run id already in the ledger, a ``run_info`` for another run or without a step, and a sample
    whose input is not exactly one user turn.
    """

    record = run.record
    if run_info.run_id != record.run_id:
        raise LedgerError(f"run_info names run {run_info.run_id}, not {record.run_id}")
    if run_info.step_id is None:
        raise LedgerError(f"run {record.run_id}: a ledger run needs a step_id")
    judge_span_ids = {span_id for score in run.scores for span_id in score.judge_span_ids}
    traces = [_trace_record(sample, run_info.step_id, judge_span_ids) for sample in run.samples]
    trace_ids = {trace.trace_id for trace in traces}
    with records._transaction(connection):
        if connection.execute("SELECT 1 FROM runs WHERE run_id = ?", (record.run_id,)).fetchone() is not None:
            raise LedgerError(f"run {record.run_id} is already in the ledger")
        records._put_run(connection, _run_record(record, run_info))
        for trace in traces:
            records._put_trace(connection, trace)
        for score in run.scores:
            if score.trace_id in trace_ids:
                _put_score(connection, score)
        connection.execute("UPDATE runs SET calls_made = ? WHERE run_id = ?", (record.calls_made, record.run_id))


def _run_record(record: RunRecord, run_info: GigRunInfo) -> records.RunRecord:
    prereg = record.prereg
    return records.RunRecord(
        run_id=record.run_id,
        gig=run_info.gig,
        manifest_digest=digest_prefixed(run_info.manifest_digest),
        dataset=_dataset(record.dataset),
        prereg=None
        if prereg is None
        else records.Prereg(
            primary_metric=prereg.primary_metric,
            pass_rule=prereg.pass_rule,
            margin=prereg.margin,
            n_planned=prereg.n_planned,
            registered_at=_stamp(prereg.registered_at),
            guard_metric=prereg.guard_metric,
        ),
        step_id=run_info.step_id,
        suite=run_info.suite,
        tag=record.tag,
        k=record.repeats,
        replay_of=record.replay_of,
        created_at=_stamp(record.created_at),
    )


def _dataset(ref: DatasetRef) -> records.Dataset:
    recipe = ref.slice_recipe
    return records.Dataset(
        id=ref.id,
        version=ref.version,
        sha256=digest_prefixed(ref.sha256),
        slice_recipe={} if recipe is None else recipe.model_dump(exclude_none=True),
        seed=ref.seed,
    )


def _trace_record(sample: Sample, step_id: str, judge_span_ids: set[str]) -> records.TraceRecord:
    user_turns = [turn for turn in sample.input if turn.role == "user"]
    if len(user_turns) != 1:
        raise LedgerError(
            f"sample {sample.trace_id} (item {sample.item_id}) has {len(user_turns)} user turns; the ledger stores one input"
        )
    subject = next(
        (span for span in reversed(sample.spans) if isinstance(span, ModelSpan) and span.span_id not in judge_span_ids),
        None,
    )
    return records.TraceRecord(
        trace_id=sample.trace_id,
        run_id=sample.run_id,
        step_id=step_id,
        item=records.ItemRef(sample.item_id, sample.item_version, sample.cluster_id),
        input=user_turns[0].content,
        output_raw_text=sample.output_text,
        repeat_index=sample.repeat_index,
        output_parsed=sample.output_parsed,
        parse_status=sample.parse_status,
        model=None if subject is None else _model_call(subject),
        outcome=sample.outcome,
        error=None if sample.error is None else sample.error.model_dump(),
        recorded_at=_stamp(sample.recorded_at),
    )


def _model_call(span: ModelSpan) -> records.ModelCall:
    call, settings = span.call, span.call.settings
    usage = {
        "input_tokens": call.usage.input_tokens,
        "output_tokens": call.usage.output_tokens,
        "total_tokens": call.usage.total_tokens,
        "raw": dict(call.usage.raw),
        "cost_status": call.cost_status,
    }
    return records.ModelCall(
        model_id=call.target,
        model_provider=call.identity.provider,
        model_endpoint=call.identity.endpoint,
        model_adapter=call.identity.adapter,
        model_name=settings.model,
        resolved_model=call.resolved_model,
        adapter_version=None,
        argv=call.identity.argv,
        settings=records.Settings(
            temperature=settings.temperature,
            top_p=settings.top_p,
            seed=settings.seed,
            output_mode=settings.output_mode,
            retry_policy={"attempts": settings.retry.attempts, "backoff_seconds": settings.retry.backoff_seconds},
            unsupported=call.unsupported,
        ),
        usage=usage,
        latency_ms=call.latency_ms,
        started_at=_stamp(span.started_at),
        completed_at=None if span.completed_at is None else _stamp(span.completed_at),
        cost_usd=call.cost_usd,
    )


def _put_score(connection: sqlite3.Connection, score: ScoreRecord) -> None:
    connection.execute(
        f"INSERT INTO scores ({', '.join(_SCORE_COLUMNS)}) VALUES ({', '.join('?' * len(_SCORE_COLUMNS))})",
        (
            score.score_id,
            score.trace_id,
            scorer_id_of(score.grader_id),
            score.grader_version,
            score.value,
            score.explanation,
            score.judge_model,
            None if score.judge_prompt_sha256 is None else digest_prefixed(score.judge_prompt_sha256),
            None if score.position_swapped is None else int(score.position_swapped),
            None,
            _stamp(score.recorded_at),
        ),
    )


def _stamp(moment: datetime) -> str:
    """A ledger timestamp: UTC, milliseconds, ``Z``."""

    return moment.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


# --- recover -----------------------------------------------------------------------------------------------------


def recover(
    connection: sqlite3.Connection, trace_path: Path, run_info: GigRunInfo, *, dataset: Dataset | None = None
) -> RecoveredRun:
    """Rebuild the trace rows of run ``run_info.run_id`` from core's span file after its process died.

    Every finished ``TrialSpan`` becomes one trace row (attempt 0, no scores) built from its first ``ModelSpan``
    child; its ``trace_id`` is the trial's span id under the ``trace_`` prefix, so a trial already recorded is skipped
    and recovering twice adds nothing. A last line cut mid-write is skipped and reported as ``torn``; any other
    unreadable line raises ``TraceSchemaError``. When the ledger has no ``runs`` row yet one is written from ``dataset``
    (``LedgerError`` without one) with ``calls_made`` left unset: the run never finished. An existing row is left as
    it is. The span file carries no dataset digest, so ``dataset`` is taken on trust: its items supply versions,
    clusters and prompts, and its ref the ``runs`` row.
    """

    spans, torn = _spans(trace_path)
    trials = [span for span in spans if isinstance(span, TrialSpan) and span.completed_at is not None]
    calls: dict[str, ModelSpan] = {}
    for span in spans:
        if isinstance(span, ModelSpan) and span.parent_id not in calls:
            calls[span.parent_id] = span
    items = {} if dataset is None else {item.id: item for item in dataset.items}
    written = skipped = 0
    with records._transaction(connection):
        if connection.execute("SELECT 1 FROM runs WHERE run_id = ?", (run_info.run_id,)).fetchone() is None:
            if dataset is None:
                raise LedgerError(f"run {run_info.run_id} is not in the ledger and no dataset was given to record it")
            if run_info.step_id is None:
                raise LedgerError(f"run {run_info.run_id}: a ledger run needs a step_id")
            started = min((span.started_at for span in spans), default=datetime.now(UTC))
            records._put_run(
                connection,
                records.RunRecord(
                    run_id=run_info.run_id,
                    gig=run_info.gig,
                    manifest_digest=digest_prefixed(run_info.manifest_digest),
                    dataset=_dataset(dataset.ref),
                    step_id=run_info.step_id,
                    suite=run_info.suite,
                    created_at=_stamp(started),
                ),
            )
        step = run_info.step_id or info(connection, run_info.run_id).step_id
        if step is None:
            raise LedgerError(f"run {run_info.run_id}: a ledger run needs a step_id")
        for trial in trials:
            trace_id = "trace_" + trial.span_id.removeprefix("span_")
            if connection.execute("SELECT 1 FROM traces WHERE trace_id = ?", (trace_id,)).fetchone() is not None:
                skipped += 1
                continue
            records._put_trace(connection, _recovered_trace(trial, calls.get(trial.span_id), items.get(trial.item_id), trace_id, run_info.run_id, step))
            written += 1
    return RecoveredRun(run_id=run_info.run_id, traces=written, skipped=skipped, torn=torn)


def _spans(trace_path: Path) -> tuple[list[Span], bool]:
    """Every readable span of the file and whether its last line was cut mid-write.

    Cut means: the last line, with no newline after it, is not JSON. A newline-terminated line that fails the schema
    is a broken file, not a torn one, and raises ``TraceSchemaError``.
    """

    spans: list[Span] = []
    try:
        spans.extend(read_spans(trace_path))
    except TraceSchemaError as exc:
        with trace_path.open("rb") as file:
            lines = file.read().split(b"\n")
        tail = lines.pop() if lines else b""
        if exc.line != len(lines) + 1 or not tail:
            raise
        try:
            json.loads(tail)
        except ValueError:
            return spans, True
        raise
    return spans, False


def _recovered_trace(
    trial: TrialSpan, call: ModelSpan | None, item: DatasetItem | None, trace_id: str, run_id: str, step: str
) -> records.TraceRecord:
    error = trial.error if trial.error is not None else (call.error if call is not None else None)
    outcome = trial.outcome or ("failed" if error is not None else "succeeded")
    if outcome == "succeeded":
        error = None
    elif error is None:
        error = CallError(code="unknown", message="the trial failed and its trace names no error", retryable=False)
    if call is not None:
        input_text = call.last_turn.content
    else:
        input_text = item.prompt if item is not None else ""
    return records.TraceRecord(
        trace_id=trace_id,
        run_id=run_id,
        step_id=step,
        item=records.ItemRef(
            trial.item_id,
            item.version if item is not None else "1",
            item.cluster_id if item is not None else None,
        ),
        input=input_text,
        output_raw_text=call.text if call is not None else "",
        repeat_index=trial.repeat_index,
        model=None if call is None else _model_call(call),
        outcome=outcome,
        error=None if error is None else error.model_dump(),
        recorded_at=_stamp(trial.completed_at or trial.started_at),
    )


__all__ = [
    "GigRunInfo",
    "LedgerError",
    "RecoveredRun",
    "digest_hex",
    "digest_prefixed",
    "grader_id_of",
    "info",
    "raw_prereg",
    "read",
    "recover",
    "scorer_id_of",
    "write",
]
