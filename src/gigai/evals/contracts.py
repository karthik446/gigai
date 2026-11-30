"""What gig code writes against for ``gigai <gig> eval run``: ``postprocess``, scorers and ``Score``.

- ``Postprocess``: ``(raw output text) -> (parsed value, parse status)``, one of ``records.PARSE_STATUSES``. It must
  be pure: ``eval run --from-traces`` and ``eval rescore`` run it again on stored outputs and expect the same answer.
- ``Scorer``: ``(trace, reference) -> Score``. ``trace`` is a ``ScoredTrace`` (the stored input, raw output and
  parsed output of one call); ``reference`` is the dataset row's ``expected`` value. A scorer is pure too.
- ``Score``: inspect_ai's shape (``value, answer, explanation, reason, metadata``), gigai's own class. ``value`` is
  ``CORRECT``/``INCORRECT``/``PARTIAL``/``NOANSWER``, a number, or a yes/no/true/false string; ``score_value``
  turns it into the number the ``scores`` row stores.

``match``, ``includes`` and ``pattern`` are inspect_ai's text scorers as gigai scorers, run by ``gigai_core``'s
lifted graders; a manifest names them ``gigai.evals.contracts:match`` and so on. ``match`` compares numbers when
every target is a number (``match(numeric=True)``) and text otherwise. ``judge_prompt``/``judge_score`` are
inspect_ai's ``model_graded_qa`` template and grade pattern (core's ``model_graded_qa`` judge, rendered and read
here without a model: gigai asks its own judge step), which a ``step:<id>`` judge scorer sends and reads.

Every value, answer, explanation, version and digest these produce is what gigai 0.3.6 produced
(``tests/behaviors/evals/test_g4b_identity.py`` holds the goldens). ``gig_scorer`` and ``core_grader`` bridge the
two shapes: a core ``Grader`` as a gigai ``Scorer`` and a gigai ``Scorer`` as a core ``Grader``.
"""

from __future__ import annotations

import math
import re
import threading
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from gigai_core import graders
from gigai_core.graders import CannotGrade, Grader
from gigai_core.graders.judge import conversation
from gigai_core.graders.protocol import GraderKind
from gigai_core.providers import CallSettings, Capability, ModelRequest, ModelResult, ProviderIdentity, Turn
from gigai_core.sample import Sample
from gigai_core.score import Score as CoreScore
from gigai_core.values import JsonValue

from .records import EvalsError, Postprocess

CORRECT = "C"
"""Value to assign for correct answers."""

INCORRECT = "I"
"""Value to assign for incorrect answers."""

PARTIAL = "P"
"""Value to assign for partial credit."""

NOANSWER = "N"
"""Value to assign for no answer or refusal to answer."""

Value = str | int | float | bool | Sequence[str | int | float | bool] | dict[str, str | int | float | bool | None]
"""Value provided by a score (inspect_ai's ``Value``)."""

#: The ``scorer_version`` of the lifted scorers and judge template: the inspect_ai commit core lifted them from.
LIFTED_VERSION = graders.LIFTED_VERSION
_WORDS = {"yes": 1.0, "true": 1.0, "no": 0.0, "false": 0.0}
_LETTERS = {CORRECT: 1.0, PARTIAL: 0.5, INCORRECT: 0.0, NOANSWER: 0.0}
_LIFTED = {1.0: CORRECT, 0.0: INCORRECT}
_KINDS: tuple[GraderKind, ...] = ("code", "model", "human")
#: ``recorded_at`` of a sample built from a ``ScoredTrace``, which does not carry the time: the epoch.
_UNKNOWN_TIME = datetime(1970, 1, 1, tzinfo=timezone.utc)


@dataclass
class Score:
    """A scorer's verdict in inspect_ai's shape (``_metric.Score`` of the pinned commit, without its reducer helpers).

    ``reason`` is the lifted bodies' ``ScoreReason`` (``"no_response"`` on an empty output,
    ``"invalid_response_format"`` when ``pattern`` finds nothing); ``metadata`` is the scorer's to fill.
    """

    value: Value
    answer: str | None = None
    explanation: str | None = None
    reason: str | None = None
    metadata: dict[str, Any] | None = None


@dataclass(frozen=True)
class ScoredTrace:
    """One stored call as a scorer sees it."""

    trace_id: str
    step_id: str
    item_id: str
    repeat_index: int
    #: The prompt sent, as stored.
    input: str
    #: The model's raw output text.
    output: str
    #: What the step's ``postprocess`` made of ``output`` (``None`` when the step has none).
    parsed: Any
    #: The ``postprocess`` status of ``output``, one of ``records.PARSE_STATUSES``.
    parse_status: str


Scorer = Callable[[ScoredTrace, Any], Score]


class _Unasked:
    """The ``ModelProvider`` behind the judge template: never invoked, because gigai asks its judge step itself."""

    identity = ProviderIdentity(provider="gigai", endpoint="judge-step", adapter="none")
    capabilities: frozenset[Capability] = frozenset({"text"})

    def invoke(self, request: ModelRequest, *, cancel: threading.Event | None = None) -> ModelResult:
        raise EvalsError("the judge template is rendered and read here; the judge step makes the call")

    def close(self) -> None:
        pass


_JUDGE = graders.model_graded_qa(_Unasked(), settings=CallSettings(model="judge-step"))
#: The judge prompt's identity in ``scores`` and ``judge_validations``: the template and its instructions.
JUDGE_PROMPT_SHA256 = f"sha256:{_JUDGE.prompt_sha256}"


def score_value(score: object) -> float:
    """The number a ``scores`` row stores for ``score``; a scorer that returned something else is an ``EvalsError``.

    Non-finite numbers are refused: the lifted metrics give wrong intervals on them (core's ``_vendor/inspect_ai/DIFF.md``).
    """

    if not isinstance(score, Score):
        raise EvalsError(f"a scorer returns a Score, not {type(score).__name__}")
    value = score.value
    if isinstance(value, str) and value in _LETTERS:
        number = _LETTERS[value]
    elif isinstance(value, int | float):  # bool included
        number = float(value)
    elif isinstance(value, str) and value.lower() in _WORDS:
        number = _WORDS[value.lower()]
    elif isinstance(value, str) and _is_finite_number(value):
        number = float(value)
    else:
        raise EvalsError(f"score value {value!r} is not C/I/P/N, a number or yes/no/true/false")
    if not math.isfinite(number):
        raise EvalsError(f"score value {value!r} is not finite")
    return number


def lifted(body: Callable[[Any, Any], Awaitable[Any]]) -> Scorer:
    """A gigai scorer that runs an inspect_ai scorer body (``(TaskState, Target) -> Score``) on the trace's raw output.

    The body's ``TaskState``/``Target`` are core's vendored shim types (``gigai_core._vendor.inspect_ai.scorers``),
    core-private and pinned by ``gigai-core>=0.1,<0.2``; this module names them only inside the scorer, when
    ``lifted`` is called.
    """

    def score(trace: ScoredTrace, reference: Any) -> Score:
        from gigai_core._vendor.inspect_ai.scorers._shim import ModelOutput, TaskState
        from gigai_core._vendor.inspect_ai.scorers._target import Target

        verdict = _complete(body(TaskState(ModelOutput(trace.output)), Target(_targets(reference))))
        return Score(verdict.value, answer=verdict.answer, explanation=verdict.explanation, reason=verdict.reason, metadata=verdict.metadata)

    return score


def match(trace: ScoredTrace, reference: Any) -> Score:
    """inspect_ai ``match()`` at the end of the output: ``numeric=True`` when every target is a number."""

    return _lifted_score(_MATCH.grade(_sample(trace), reference), trace.output)


def includes(trace: ScoredTrace, reference: Any) -> Score:
    """inspect_ai ``includes()``: the target appears in the output (case ignored)."""

    return _lifted_score(_INCLUDES.grade(_sample(trace), reference), trace.output)


def pattern(regex: str, ignore_case: bool = True, match_all: bool = False) -> Scorer:
    """inspect_ai ``pattern(regex)``: the first group must equal the target as text (``"1,234"`` is not ``"1234"``)."""

    grader = graders.pattern(regex, ignore_case=ignore_case, match_all=match_all)
    flags = re.IGNORECASE if ignore_case else 0

    def score(trace: ScoredTrace, reference: Any) -> Score:
        verdict = _lifted_score(grader.grade(_sample(trace), reference), trace.output)
        if re.search(regex, trace.output, flags) is None:
            verdict.explanation = f"Scoring pattern not matched in output: {trace.output}"
        return verdict

    return score


_MATCH = graders.match()
_INCLUDES = graders.includes()
#: The scorers ``eval rescore --scorer <name>`` takes by name.
LIFTED_SCORERS: dict[str, Scorer] = {"match": match, "includes": includes}


def judge_prompt(input: str, output: str, reference: Any) -> str:
    """The ``model_graded_qa`` prompt grading ``output`` (the answer to ``input``) against ``reference``.

    The field markers' nonce is the first 8 hex digits of the SHA-256 of input and output (upstream draws it at
    random), so the same trace always gets the same prompt.
    """

    return _JUDGE.render(_sample(ScoredTrace("", "", "", 0, input, output, None, "ok")), reference)


def judge_score(reply: str) -> Score:
    """The judge's final verdict, read as upstream reads it under its default C/I instructions.

    Upstream's permissive pattern binds the last ``GRADE: <word>`` in the reply; the word must name a grade the
    instructions offered (C or I, or ``Correct``/``Incorrect``), and a later verdict line in a form the pattern does
    not read must agree. Anything else (no verdict, ``GRADE: X``, ``GRADE: CI``, ``GRADE: P``) is ``NOANSWER``: an
    off-menu final verdict never falls back to an earlier mention (inspect_ai ``_model.py`` lines 270-359).
    """

    try:
        verdict = _JUDGE.read(reply)
    except CannotGrade as exc:
        return Score(NOANSWER, explanation=str(exc))
    assert verdict.answer is not None
    return Score(verdict.answer, answer=verdict.answer, explanation=verdict.explanation)


def gig_scorer(grader: Grader) -> Scorer:
    """A core ``Grader`` as a gigai ``Scorer``: the trace becomes a ``Sample``, the core ``Score`` a gigai ``Score``.

    ``value`` is core's number as it is, so ``score_value`` stores it unchanged; ``CannotGrade`` is ``NOANSWER``
    with the message as the explanation, as ``judge_score`` reads a verdict-less reply.
    """

    def score(trace: ScoredTrace, reference: Any) -> Score:
        try:
            verdict = grader.grade(_sample(trace), reference)
        except CannotGrade as exc:
            return Score(NOANSWER, explanation=str(exc))
        return Score(verdict.value, answer=verdict.answer, explanation=verdict.explanation)

    return score


def core_grader(scorer: Scorer, *, id: str, version: str, kind: GraderKind = "code") -> Grader:
    """A gigai ``Scorer`` as a core ``Grader`` with the given ``id``/``version``/``kind``.

    The sample becomes a ``ScoredTrace`` (its conversation as the input; ``step_id`` is not a sample's to know and
    is empty); the score's ``value`` is ``score_value``'s number, so gigai's refusal (an ``EvalsError`` from the
    scorer or from ``score_value``) is ``CannotGrade``.
    """

    if kind not in _KINDS:
        raise EvalsError(f"grader kind {kind!r} is not one of {', '.join(_KINDS)}")
    return _Bridged(scorer, id, version, kind)


class _Bridged:
    def __init__(self, scorer: Scorer, id: str, version: str, kind: GraderKind) -> None:
        self._scorer = scorer
        self._id = id
        self._version = version
        self._kind = kind

    @property
    def id(self) -> str:
        return self._id

    @property
    def version(self) -> str:
        return self._version

    @property
    def kind(self) -> GraderKind:
        return self._kind

    def grade(self, sample: Sample, expected: JsonValue) -> CoreScore:
        trace = ScoredTrace(
            sample.trace_id, "", sample.item_id, sample.repeat_index, conversation(sample), sample.output_text, sample.output_parsed, sample.parse_status
        )
        try:
            score = self._scorer(trace, expected)
            value = score_value(score)
        except EvalsError as exc:
            raise CannotGrade(str(exc)) from exc
        return CoreScore(value=value, explanation=score.explanation, answer=score.answer)


def _sample(trace: ScoredTrace) -> Sample:
    """The core ``Sample`` of a ``ScoredTrace``: a lone user turn; the run, item version and time are not a trace's to know."""

    return Sample(
        trace_id=trace.trace_id,
        run_id="",
        item_id=trace.item_id,
        item_version="",
        cluster_id=trace.item_id,
        repeat_index=trace.repeat_index,
        input=(Turn(role="user", content=trace.input),),
        output_text=trace.output,
        output_parsed=trace.parsed,
        parse_status=trace.parse_status,
        outcome="succeeded",
        error=None,
        recorded_at=_UNKNOWN_TIME,
    )


def _lifted_score(verdict: CoreScore, output: str) -> Score:
    """gigai 0.3.6's ``Score`` of a lifted body's verdict: core keeps the body's reason where gigai kept the output text."""

    return Score(_LIFTED[verdict.value], answer=verdict.answer, explanation=output, reason=verdict.explanation)


def _is_finite_number(text: str) -> bool:
    """Does ``text`` parse as a finite float? (inspect_ai ``_util/text.py``)."""

    try:
        return math.isfinite(float(text))
    except ValueError:
        return False


def _targets(reference: Any) -> list[str]:
    if isinstance(reference, Sequence) and not isinstance(reference, str | bytes):
        return [str(item) for item in reference]
    return [str(reference)]


def _complete(coroutine: Awaitable[Any]) -> Any:
    """Drive a scorer coroutine that never awaits (the lifted bodies do no I/O) to its result, without an event loop."""

    try:
        coroutine.send(None)  # type: ignore[attr-defined]
    except StopIteration as done:
        return done.value
    coroutine.close()  # type: ignore[attr-defined]
    raise EvalsError("a lifted scorer awaited something; only synchronous scorer bodies are supported")


__all__ = [
    "CORRECT",
    "INCORRECT",
    "JUDGE_PROMPT_SHA256",
    "LIFTED_SCORERS",
    "LIFTED_VERSION",
    "NOANSWER",
    "PARTIAL",
    "Postprocess",
    "Score",
    "ScoredTrace",
    "Scorer",
    "core_grader",
    "gig_scorer",
    "includes",
    "judge_prompt",
    "judge_score",
    "lifted",
    "match",
    "pattern",
    "score_value",
]
