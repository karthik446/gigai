"""P5 (v0.1.9): one standalone ("quick") assessment -- no run, no graph.

``run_quick_assessment`` is what ``POST /api/assess`` and ``gigai scout
assess`` both call: resolve the job (P4 ``job_input.resolve_job``), the
resume (P4 ``resume_input``), the effective preferences (find-jobs.json
countries/visa + the profile's titles, request overrides winning), the model
adapter, then ``assessment_core.assess_once`` -- the exact prompt/parse/
retry path the graph's assess node uses (P1) -- and store the answer as
plain JSON under the GigAI home.

Seams kept exactly where the plan's constraints put them:

- C1: the adapter is resolved through
  ``proposal_execution.resolve_model_adapter`` looked up as a MODULE
  ATTRIBUTE at call time, never imported by value, so the production test
  transport (``bindings._patch_test_model_transport``) and the unit tests
  that patch that name intercept this path too.
- C11: the adapter kind comes from ``request.model_target`` or
  ``find-jobs.json``'s ``default_model_target`` and is mapped to a configured
  target by ``_resolve_configured_target_name_for_adapter`` -- reused from
  ``proposal_execution``, not copied.
- Parsing: ``proposals.validate_assessment_bounds`` (the run path's own
  strict bounds, extracted in P5) then ``AssessmentBody.from_json``.

Storage: ``<home>/scout/<project_id>/quick_assess/<profile_id|ephemeral>/
<sha256(job_identity)>.json`` -- one file per (resume identity, job), latest
wins, ``created_at`` kept from the first write (the same plain atomic-write
JSON shape ``interview_prep/storage.py`` uses; operator answer 2: re-
assessments live here, never in ``runs/*/outputs``).  The stored file is the
``AssessResponse`` JSON: it never contains resume text or PASTED job text.
The text fetched from a public posting URL is stored with it as
``posting_text`` (uat-bug-014), so the job page has the posting to show.

Rank score: a quick assessment carries no rank score of its own (SCOPE-ADD-3 C2:
the Jev score is gone; ranking is the run's model rank step).  A file stored
before that may still hold ``rank_score``/``rank_skip_reason`` and still reads.

Origin (assess-origin-field): the stored item says where the operator
started it, ``quick_assess`` or ``job_page``.  See ``_origin_for``.

Timeouts (operator answer 1): the call is synchronous.  An adapter timeout
(the codex CLI's 120 s default, the local Ollama transport's own timeout)
surfaces as a ``ModelInvocationError`` raised FROM ``subprocess.
TimeoutExpired``/``httpx.TimeoutException``; ``assess_once`` folds that into
``MODEL_UNAVAILABLE`` like any other transport failure, so this module wraps
the port to observe the cause chain and reports ``assess_timeout`` (504)
instead of ``model_unavailable`` (503) when it was a timeout.  Only when the
model test seam is on (``GIGAI_SCOUT_FIND_JOBS_TEST_MODEL=1``) does
``GIGAI_SCOUT_ASSESS_TIMEOUT_SECONDS`` add a deadline of its own around the
fake model call (the fixture ``MockTransport`` has no socket to time out).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import threading
import time

import httpx

from ..adapters.factory import AdapterFactoryError
from ..adapters.port import ModelInvocationError
from gigai_core.canonical import digest_imported_bytes, parse_json_bytes
from ..config import GigAIConfig, load_config
from ..model_targets import ModelTargetResolutionError
from .assessment_basis import posting_sha256
from .call_metrics import KIND_ASSESS, CallMeter
from .assessment_core import INSTRUCTIONS_DIGEST, PLACEHOLDER_REQUIREMENTS, AssessExtras, AssessJob, build_assess_context
from .assessment_core import POSTING_INCOMPLETE_MESSAGE, assess_once, assess_prompt_version, constraints_digest
from .assessment_core import _MAX_PROMPT_POSTING_TEXT, prompt_reads_ids, template_takes
from . import assess_model, story_bank
from .find_jobs.assess_contracts import (
    ORIGIN_QUICK_ASSESS,
    AssessChecks,
    AssessmentBody,
    AssessRequest,
    AssessResponse,
    ResolvedJob,
    VerdictHistoryEntry,
)
from .find_jobs.contracts import (
    FindJobsConfig,
    FindJobsContractError,
    ModelTarget,
    NotAssessedReason,
    Producer,
    ProfileRef,
    StoryBankStamp,
    UsageBlock,
    Verdict,
)
from .find_jobs.discovery.storage import atomic_write, project_id
from .job_store_layout import JOB_FOLDER, job_store_path
from .find_jobs.job_input import job_fetch_client, resolve_job
from .find_jobs.job_source import ATS_FETCH_KINDS
from .find_jobs.job_source import resolve_job_for_assessment
from .find_jobs.resume_input import resolve_preferences, resolve_profile, resolve_resume, resume_for_profile

#: Directory segment for assessments against pasted (ephemeral) resume text.
EPHEMERAL_RESUME_KEY = "ephemeral"

#: A list filter names ONE directory segment under ``quick_assess/``: a
#: profile id (``profile_<uuid>``) or ``"ephemeral"`` -- never a path.
_SAFE_RESUME_KEY = re.compile(r"\A[A-Za-z0-9_-]+\Z")

#: How many more calls a refused answer (too few requirement rows) gets before the error; the jobs that got one, in this process.
GUARD_RETRY_LIMIT = 1
GUARD_RETRIES: list[str] = []

_PRODUCER_CALLABLE = "scout.assess"
_PRODUCER_VERSION = "1"
_PRODUCER_ACTOR = "scout-assess"

_logger = logging.getLogger("gigai.scout.server")

#: Exception types that mean "the model call ran out of time" when found
#: anywhere in a raised adapter error's cause chain.
_TIMEOUT_TYPES: tuple[type[BaseException], ...] = (TimeoutError, subprocess.TimeoutExpired, httpx.TimeoutException)


class QuickAssessError(ValueError):
    """A quick assessment could not run; ``code`` is the API/CLI error code.

    ``reason`` (0110-10-11) names WHICH rule refused, for a code two rules share:
    ``posting_requirements_unreadable`` is :data:`REASON_TOO_FEW_REQUIREMENTS` or
    :data:`REASON_NO_REQUIREMENTS`. ``None`` for every other code.
    """

    def __init__(self, code: str, message: str, *, reason: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.reason = reason


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


# --- storage -------------------------------------------------------------------------


def quick_assess_dir(home_root: Path, target: Path) -> Path:
    return home_root / "scout" / project_id(home_root, target) / "quick_assess"


def resume_key(profile_id: str | None) -> str:
    """The per-resume directory segment: the profile id, or ``"ephemeral"``."""

    return EPHEMERAL_RESUME_KEY if profile_id is None else profile_id


#: What a caller that names NO role passes where a ``profile_id`` is asked (0.1.11.9): the job's own record.
JOB_RECORD = JOB_FOLDER


def is_pasted(profile_id: str | None) -> bool:
    """``profile_id`` names a pasted resume's records (``None``, or the ``"ephemeral"`` a list filter and a route
    take), not a job's.  0.1.11.9: this is ALL a ``profile_id`` says about where a record is; which role it names is
    recorded inside the record and picks nothing."""

    return profile_id is None or profile_id == EPHEMERAL_RESUME_KEY


def quick_assess_path(home_root: Path, target: Path, profile_id: str | None, job_identity: str) -> Path:
    """Where the stored assessment of ``job_identity`` IS (for a read).

    0.1.11.9: a job has ONE assessment, whichever role asked for it: ``quick_assess/job/<sha256(job identity)>.json``.
    ``profile_id`` no longer picks a record; it only tells a pasted resume's assessment (``None``: the ``ephemeral``
    folder, as before) from the job's.  On a home whose stores were not migrated, a job nothing has written since is
    read where its role's folder holds it (``job_store_migration.stored_record``).  A WRITER takes
    :func:`quick_assess_write_path`.
    """

    if is_pasted(profile_id):
        digest = digest_imported_bytes(job_identity.encode("utf-8")).removeprefix("sha256:")
        return quick_assess_dir(home_root, target) / EPHEMERAL_RESUME_KEY / f"{digest}.json"
    from .job_store_migration import stored_record

    return stored_record(quick_assess_dir(home_root, target), job_identity, home_root=home_root, target=target)


def job_quick_assess_path(home_root: Path, target: Path, job_identity: str) -> Path:
    """0.1.11.9 PJ1: where the JOB's one assessment is kept, ``quick_assess/job/<sha256(job identity)>.json`` (no profile)."""

    return job_store_path(quick_assess_dir(home_root, target), job_identity)


def quick_assess_write_path(home_root: Path, target: Path, profile_id: str | None, job_identity: str) -> Path:
    """Where an assessment of ``job_identity`` is WRITTEN: the job's own file, never a role's folder.

    What the roles' folders hold for the job (a home that was not migrated) is copied to the job's folders first
    (``job_store_migration.write_record``), so the stored assessment the writer then reads is the job's.
    A pasted resume's (``profile_id`` ``None``) is written where it always was.
    """

    if is_pasted(profile_id):
        return quick_assess_path(home_root, target, None, job_identity)
    from .job_store_migration import write_record

    return write_record(quick_assess_dir(home_root, target), job_identity, home_root=home_root, target=target)


#: 0.1.10.7 M2: assessments of a job against its TAILORED resume, beside ``quick_assess/``. A variant never
#: replaces the base assessment: the base verdict stays the job's verdict.
#: 0.1.11.9 PJ6: ONE a job, ``quick_assess_tailored/job/<sha256(job_identity)>.json``, whichever role asked.
#: Until then it was kept per role (``<profile_id>/<sha>.json``); such a file is read while the job has none.
TAILORED_VARIANT_DIR = "quick_assess_tailored"


@dataclass(frozen=True)
class AssessVariant:
    """Assess the same job for the same profile against ``resume_text`` (its tailored resume) instead of the base resume."""

    resume_text: str = field(repr=False)


def _tailored_variant_dir(home_root: Path, target: Path) -> Path:
    return home_root / "scout" / project_id(home_root, target) / TAILORED_VARIANT_DIR


def tailored_variant_path(home_root: Path, target: Path, profile_id: str | None, job_identity: str) -> Path:
    """Where the tailored-variant assessment of ``job_identity`` IS (for a read): the job's one (0.1.11.9 PJ6).

    ``profile_id`` only tells a pasted resume's (``None``: the ``ephemeral`` folder) from the job's. A job with
    none in the ``job`` folder is read where a role's folder holds it (``pipeline.steps.job_record_path``: the
    named role's first, then the newest). A WRITER takes :func:`tailored_variant_write_path`.
    """

    if is_pasted(profile_id):
        digest = digest_imported_bytes(job_identity.encode("utf-8")).removeprefix("sha256:")
        return _tailored_variant_dir(home_root, target) / EPHEMERAL_RESUME_KEY / f"{digest}.json"
    from .pipeline.steps import job_record_path

    return job_record_path(_tailored_variant_dir(home_root, target), profile_id, job_identity)


def tailored_variant_write_path(home_root: Path, target: Path, profile_id: str | None, job_identity: str) -> Path:
    """Where a tailored-variant assessment is WRITTEN: the job's own file, never a role's folder (a pasted
    resume's where it always was)."""

    if is_pasted(profile_id):
        return tailored_variant_path(home_root, target, None, job_identity)
    return job_store_path(_tailored_variant_dir(home_root, target), job_identity)


def read_quick_assessment(home_root: Path, target: Path, profile_id: str | None, job_identity: str) -> AssessResponse | None:
    """The stored (base) assessment of ``job_identity``, or ``None``: the job's one (0.1.11.9), whichever role
    ``profile_id`` names; a pasted resume's for ``None``."""

    return _read_stored(quick_assess_path(Path(home_root), Path(target), profile_id, job_identity))


def read_tailored_variant(home_root: Path, target: Path, profile_id: str | None, job_identity: str) -> AssessResponse | None:
    """The stored assessment of ``job_identity`` against its tailored resume, or ``None``: the job's one
    (0.1.11.9 PJ6), whichever role ``profile_id`` names."""

    return _read_stored(tailored_variant_path(Path(home_root), Path(target), profile_id, job_identity))


def _read_stored(path: Path) -> AssessResponse | None:
    if path.is_symlink() or not path.is_file():
        return None
    try:
        return AssessResponse.from_json(parse_json_bytes(path.read_bytes()))
    except Exception:
        return None


def list_quick_assessments(
    home_root: Path,
    target: Path,
    *,
    profile_id: str | None = None,
    verdict: str | None = None,
    origin: str | None = None,
) -> tuple[AssessResponse, ...]:
    """Every stored quick assessment for this project, newest ``updated_at`` first: ONE per job (0.1.11.9), and
    the pasted-resume ones.

    ``profile_id``: ``"ephemeral"`` selects the pasted-resume assessments; a role's id leaves those out and no
    longer narrows further (a job's assessment is not one role's).  ``verdict`` narrows to one verdict value.
    ``origin`` (gigai-1i2, one of ``ASSESS_ORIGINS``): ``job_page`` keeps the items started from a job page;
    ``quick_assess`` keeps the rest that the Assessments page can list, so also the items with no stored
    origin (that page decides those against the run rows it loaded, ``jobModel.isRunPosting``).
    Files that no longer parse are skipped, never raised.  On a home whose stores were not migrated, a job nothing
    has written since is listed from its role's folder (``job_store_migration.role_records``).

    P3 (v0.1.9): ordered by ``updated_at`` (last ASSESSED, which a
    re-assessment after answers bumps) rather than P5's ``created_at`` --
    P5 had nothing that recorded a re-assessment, so the two were always
    equal; P3's Q&A loop is exactly what makes them diverge, and the
    re-assessed item belongs first.
    """

    if profile_id is not None and not _SAFE_RESUME_KEY.fullmatch(profile_id):
        raise QuickAssessError("invalid_value", "profile_id filter is not a profile id")
    try:
        root = quick_assess_dir(home_root, target)
    except Exception as exc:
        raise QuickAssessError("target_unavailable", "this folder is not bound to a GigAI project") from exc
    if not root.is_dir():
        return ()
    paths: list[Path] = []
    if profile_id != EPHEMERAL_RESUME_KEY:
        from .job_store_migration import role_records

        paths += sorted((root / JOB_FOLDER).glob("*.json")) + role_records(root, home_root=Path(home_root), target=Path(target))
    if profile_id in (None, EPHEMERAL_RESUME_KEY):
        paths += sorted((root / EPHEMERAL_RESUME_KEY).glob("*.json"))
    items: list[AssessResponse] = []
    for path in paths:
        stored = _read_stored(path)
        if stored is None:
            continue
        if verdict is not None and (stored.result.verdict is None or stored.result.verdict.value != verdict):
            continue
        if origin is not None and stored.origin != origin and not (origin == ORIGIN_QUICK_ASSESS and stored.origin is None):
            continue
        items.append(stored)
    items.sort(key=lambda item: (item.updated_at, item.stored_path), reverse=True)
    return tuple(items)


def job_store_key(home_root: Path, target: Path, job_identity: str) -> str:
    """0.1.11.9 RB2: the identity ``job_identity``'s records are kept under (``find_jobs.job_key.job_key``): the job's
    own, or, for a copy of a job posted once per country, the one all its copies share."""

    from .find_jobs.job_key import job_key

    return job_key(Path(home_root), Path(target), job_identity)


def _kept_posting(
    request: AssessRequest, resolved_job: ResolvedJob | None, home_root: Path, target: Path,
) -> tuple[AssessRequest, ResolvedJob | None]:
    """0.1.11.9 RB2: an assessment asked for by a COPY of a job (the same job posted once per country) is the job's:
    made on the posting its records are kept under, so there is one assessment a job whichever copy is named.

    The request then names that posting's address and it is resolved from what Scout holds, as any posting is.
    A pasted posting, a posting with no copy and the job's own posting are left as they are.
    """

    from .find_jobs.contracts import normalize_url

    named = resolved_job.job_identity if resolved_job is not None else request.job.job_url
    if not named or request.resume.is_ephemeral:
        return request, resolved_job  # a pasted resume's assessment is kept by the address it was given
    try:
        identity = normalize_url(named)
    except FindJobsContractError:
        return request, resolved_job
    kept = job_store_key(home_root, target, identity)
    if kept == identity:
        return request, resolved_job
    return replace(request, job=replace(request.job, job_url=kept)), None


def job_quick_assessments(home_root: Path, target: Path, job_identity: str) -> tuple[AssessResponse, ...]:
    """What is stored for ONE job, newest first: the job's assessment and, when there is one, a pasted resume's.
    Two small file reads; the store is not listed."""

    home_root, target = Path(home_root), Path(target)
    found = (_read_stored(quick_assess_path(home_root, target, JOB_RECORD, job_identity)), _read_stored(quick_assess_path(home_root, target, None, job_identity)))
    # 0.1.11.9 RB2: a copy of a job posted once per country names the job's one record (kept under ``job_key``).
    named = {job_identity, job_store_key(home_root, target, job_identity)}
    items = [item for item in found if item is not None and item.job.job_identity in named]
    items.sort(key=lambda item: (item.updated_at, item.stored_path), reverse=True)
    return tuple(items)


def find_quick_assessment_by_job_identity(
    home_root: Path, target: Path, job_identity: str
) -> AssessResponse | None:
    """The stored quick assessment for ``job_identity``: the job's or a pasted resume's, the newest
    (P3's re-assess: the request names only the job)."""

    try:
        return next(iter(job_quick_assessments(home_root, target, job_identity)), None)
    except QuickAssessError:
        raise
    except Exception as exc:  # noqa: BLE001 - the listing's own answer for a folder with no project
        raise QuickAssessError("target_unavailable", "this folder is not bound to a GigAI project") from exc


@dataclass(frozen=True)
class ReassessTarget:
    """What a re-assessment by ``job_identity`` acts on (:func:`reassess_target`).

    ``previous`` is the stored assessment that names the posting (``None``: nothing stored for this job);
    ``profile_id`` the role the caller named for the new assessment (``None``: the selected one); ``own`` says
    ``previous`` is the JOB's stored assessment (not a pasted resume's, read only for the posting's address).
    """

    previous: AssessResponse | None
    profile_id: str | None
    own: bool


def reassess_target(home_root: Path, target: Path, job_identity: str, *, profile_id: str | None = None) -> ReassessTarget:
    """What a re-assessment of ``job_identity`` reads and writes: the job's ONE stored assessment (0.1.11.9).

    ``profile_id`` no longer picks a record.  Given, it is the role recorded on the new assessment (whose resume
    stands in when no master is stored); an id that is no role of this gig (or a deleted one) raises
    ``profile_not_found``.  Not given: the selected role, as for any assessment.  Until 0.1.11.9 a job two roles
    held had two assessments, and a caller that named none was refused (``reassess_profile_required``); there is
    nothing to choose between now.
    """

    if profile_id is not None and profile_id not in _profile_ids(home_root, target, states=("active", "archived")):
        raise QuickAssessError("profile_not_found", f"profile {profile_id!r} is not committed in this gig")
    items = job_quick_assessments(home_root, target, job_identity)
    own = next((item for item in items if item.resume.profile_id is not None), None)
    return ReassessTarget(own or (items[0] if items else None), profile_id, own is not None)


def _profile_ids(home_root: Path, target: Path, *, states: tuple[str, ...]) -> frozenset[str]:
    from . import profile_records

    return frozenset(record.profile_id for record in profile_records.list_profiles(_resolve_workpad(home_root, target)) if record.state in states)


# --- model binding observation --------------------------------------------------------


def _is_timeout(exc: BaseException) -> bool:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, _TIMEOUT_TYPES):
            return True
        current = current.__cause__ or current.__context__
    return False


@dataclass
class _StageTiming:
    call: float = 0.0
    parse: float = 0.0
    attempts: int = 0
    answer_chars: int = 0
    model: str = "unknown"


class _TimedBinding:
    """``inner`` with a timed ``port``; everything else is the wrapped binding's (works for any binding, test doubles too)."""

    def __init__(self, inner: object, timing: "_StageTiming") -> None:
        self._inner = inner
        self.port = _TimedPort(inner.port, timing)  # type: ignore[attr-defined]

    def __getattr__(self, name: str) -> object:
        return getattr(self._inner, name)


@dataclass
class _TimedPort:
    """Observe each transport invocation, underneath the model fallback policy."""

    inner: object
    timing: _StageTiming

    def invoke(self, request):
        started = time.monotonic()
        self.timing.attempts += 1
        self.timing.model = getattr(request, "model", "unknown")
        try:
            result = self.inner.invoke(request)
            self.timing.answer_chars += len(result.output_text)
            self.timing.model = result.resolved_model
            return result
        finally:
            self.timing.call += time.monotonic() - started

    def __getattr__(self, name):
        return getattr(self.inner, name)


@dataclass
class _ObservedPort:
    """Wraps a resolved adapter port to (a) notice a timeout in whatever it
    raises and (b) optionally enforce a deadline of its own (test seam only)."""

    inner: object
    deadline_seconds: float | None = None
    timed_out: bool = False
    #: The model id the last successful call answered with (``InvocationResult.resolved_model``).
    resolved_model: str | None = None

    @property
    def name(self) -> str:
        return getattr(self.inner, "name", "")

    def invoke(self, request):
        try:
            if self.deadline_seconds is None:
                result = self.inner.invoke(request)
            else:
                result = self._invoke_with_deadline(request)
        except BaseException as exc:
            if _is_timeout(exc):
                self.timed_out = True
            raise
        self.resolved_model = getattr(result, "resolved_model", None) or self.resolved_model
        return result

    def _invoke_with_deadline(self, request):
        outcome: dict[str, object] = {}

        def run() -> None:
            try:
                outcome["result"] = self.inner.invoke(request)
            except BaseException as exc:  # noqa: BLE001 - re-raised on the calling thread
                outcome["error"] = exc

        worker = threading.Thread(target=run, name="gigai-quick-assess-model", daemon=True)
        worker.start()
        worker.join(self.deadline_seconds)
        if worker.is_alive():
            raise TimeoutError(f"model call exceeded the {self.deadline_seconds:g} s assess timeout")
        if "error" in outcome:
            raise outcome["error"]  # type: ignore[misc]
        return outcome["result"]



@dataclass(frozen=True)
class _ObservedBinding:
    inner: object
    port: _ObservedPort = field(repr=False)

    def request(self, **kwargs):
        return self.inner.request(**kwargs)

    def close(self) -> None:
        close = getattr(self.inner, "close", None)
        if callable(close):
            close()


def _seam_deadline_seconds() -> float | None:
    """``GIGAI_SCOUT_ASSESS_TIMEOUT_SECONDS``, read ONLY while the model test seam is on."""

    from .find_jobs import bindings

    if not bindings._test_model_enabled():
        return None
    return bindings._test_assess_timeout_seconds()


# --- verdict history (Q4a) ----------------------------------------------------------

#: ``VerdictHistoryEntry.trigger`` for the first assessment of a job.
TRIGGER_ASSESS = "assess"
#: ... for a later assessment with no answer in between (CLI/API assess again).
TRIGGER_REASSESS = "reassess"
#: ... prefix for a re-assessment after ``POST /api/answers`` (``answer:<question_id>``).
TRIGGER_ANSWER_PREFIX = "answer:"


def _history_with(previous: AssessResponse | None, entry: VerdictHistoryEntry) -> tuple[VerdictHistoryEntry, ...]:
    """The stored history plus ``entry`` (operator answer 4: re-assess APPENDS).

    A file written before the history field existed carries none; its one
    known state (the verdict it holds, at its ``updated_at``) is
    reconstructed as the first entry so the original assessment is never
    lost from the timeline the job page shows.
    """

    entries: list[VerdictHistoryEntry] = list(previous.history) if previous is not None else []
    if previous is not None and not entries:
        entries.append(
            VerdictHistoryEntry(
                at=previous.updated_at or previous.created_at,
                verdict=previous.result.verdict,
                trigger=TRIGGER_ASSESS,
            )
        )
    entries.append(entry)
    return tuple(entries)


# --- origin (assess-origin-field) -----------------------------------------------------


def _origin_for(request: AssessRequest, previous: AssessResponse | None) -> str | None:
    """The ``origin`` to store for this assessment.

    - The request names one: that is stored (the job page sends
      ``job_page``; "+ Assess a job" and ``gigai scout assess`` send
      ``quick_assess``).
    - The request names none and the job was assessed before: the stored
      origin stays as it is, ``None`` included.  This is every
      re-assessment after an answer (``POST /api/answers``, ``gigai scout
      answer --reassess``): answering never moves a posting between the
      UI's lists, and a file written before this field stays without one.
    - The request names none and the job is new: ``quick_assess`` (a bare
      ``POST /api/assess``).
    """

    if request.origin is not None:
        return request.origin
    if previous is not None:
        return previous.origin
    return ORIGIN_QUICK_ASSESS


# --- unreadable-posting guard (uat-bug-029) -------------------------------------------

#: What the operator is told when the posting text carries no requirements.
POSTING_UNREADABLE_MESSAGE = "Couldn't read this posting's requirements: open the posting and paste its text"
#: BLOCK1: the note a PASTED text keeps when no requirement could be read from it (it is held, never matched).
PASTED_UNREADABLE_NOTE = "No requirements could be read from this text. Check that the whole posting was pasted."

# Words that mark a requirements-like section or bullet in real posting text.
_REQUIREMENT_CUES = re.compile(
    r"requirements?|qualifications?|what you(?:'|\u2019)?ll need|what you need|you have|you(?:'|\u2019)?ve|"
    r"must[- ]have|nice[- ]to[- ]have|preferred|minimum|proficien|experience (?:with|in)|"
    r"\d+\+?\s*years?|years? of|skills?\b|responsibilities|you will|you(?:'|\u2019)ll|about the role|who you are",
    re.IGNORECASE,
)
_NO_STATED_REQUIREMENTS = "no stated requirements"


def _has_requirement_cue(text: str) -> bool:
    return _REQUIREMENT_CUES.search(text) is not None


#: 0110-8-09: why a model call that answered left no stored assessment (the ``QuickAssessError`` code and the call's ``error_code``).
ERROR_POSTING_UNREADABLE = "posting_requirements_unreadable"
ERROR_NOT_STORED = "assessment_not_stored"
#: 0110-10-11: the two rules behind ``posting_requirements_unreadable`` (``QuickAssessError.reason``, a batch failure's
#: ``reason``). The model answered in both; nothing is stored. Until now a batch said only the shared code, so a posting
#: refused by one rule could not be told from one refused by the other.
#: - the model said "Matched" on fewer than three requirement rows for a posting of 1,200+ characters
#:   (``assessment_core.posting_looks_incomplete``, uat-bug-046: the text looks cut off);
REASON_TOO_FEW_REQUIREMENTS = "matched_on_too_few_requirements"
#: - the text has no requirement wording at all AND the model found no requirement (:func:`posting_requirements_unreadable`, uat-bug-029).
REASON_NO_REQUIREMENTS = "no_requirements_in_text"
#: - BLOCK1: a fetched page with no posting body in it (a site's menu and footer): refused before any model call.
REASON_NO_POSTING_BODY = "no_posting_body"
POSTING_UNREADABLE_REASONS: tuple[str, ...] = (REASON_TOO_FEW_REQUIREMENTS, REASON_NO_REQUIREMENTS, REASON_NO_POSTING_BODY)


#: 0.1.11 GUARDFIX (orchestrator #87): an answer with fewer than three requirement rows for a posting of 1,200+
#: characters is stored, after its one retry, with this note (``AssessResponse.requirements_note``).
REQUIREMENTS_NOTE = "Only {count} requirements were read from this posting. Open the posting to check."
REQUIREMENTS_NOTE_ONE = "Only 1 requirement was read from this posting. Open the posting to check."  # 0.1.11 (orchestrator #96)


#: 0.1.11.2: the model is sent only the first 12,000 characters of a posting; a longer one says so on the assessment.
POSTING_CAPPED_NOTE = "Only the first {chars:,} characters of this posting were assessed."


def with_posting_capped_note(note: str | None, posting_text: str) -> str | None:
    if len(posting_text) <= _MAX_PROMPT_POSTING_TEXT:
        return note
    capped = POSTING_CAPPED_NOTE.format(chars=_MAX_PROMPT_POSTING_TEXT)
    return capped if note is None else f"{note} {capped}"


def requirements_note_text(count: int) -> str:
    return REQUIREMENTS_NOTE_ONE if count == 1 else REQUIREMENTS_NOTE.format(count=count)


def requirements_note_lines(batch: Mapping[str, object]) -> list[str]:
    """One line per assessment of a batch that was stored with a requirements note (``requirements_notes``)."""

    return [f"  {item['text']} {item['job_identity']}" for item in batch.get("requirements_notes") or ()]  # type: ignore[union-attr]


def _has_real_requirement(body: AssessmentBody) -> bool:
    return any(row.requirement.strip().lower().rstrip(".") != _NO_STATED_REQUIREMENTS for row in body.matrix)


def posting_requirements_unreadable(text: str, body: AssessmentBody, fetch_kind: str = "generic") -> bool:
    """True when this answer must NOT be presented as an assessment (BLOCK1: never a match on nothing).

    Only an answer with NO real requirement row is looked at (an empty matrix,
    or only "No stated requirements"); an answer with a real row is assessed.
    The one answer without a real row that is kept is "No stated requirements"
    as the ONLY row on a text that is a posting body (:func:`has_posting_body`),
    or on the board's own text (an ATS fetch kind): a real posting can state no
    requirements. Everything else is unreadable: an empty matrix, and a
    "No stated requirements" on a menu-and-footer page that never had a posting.
    A previously stored bad Matched file is left in place (never deleted).
    """

    if _has_real_requirement(body):
        return False
    if not body.matrix:
        return body.verdict is not Verdict.NOT_A_MATCH  # a not-a-match with no rows names no match; every other answer needs a row
    return fetch_kind not in ATS_FETCH_KINDS and not has_posting_body(text)


#: A line this long (in words) is running prose, not a nav/list label.
_PROSE_LINE_WORDS = 8
_PROSE_MIN_WORDS = 15
_PROSE_MIN_SHARE = 0.6
#: A sentence-like line is 4+ words ending in sentence punctuation.
_CUE_SENTENCE_MIN_WORDS = 4
_SENTENCE_END = (".", "!", "?", ":", ";")


def has_posting_body(text: str) -> bool:
    """True when ``text`` reads as a posting's own words, not a site's menu and footer.

    The smallest rule that tells them apart: the text reads as running prose
    (``_reads_as_prose``), OR one line is a sentence about the work (requirement
    wording and either 4+ words ending in sentence punctuation, or 8+ words).
    A menu and footer is short labels without sentences, so it has neither; a
    short real posting ("You will help our team ship. There are no formal
    qualifications.") has both. Residual: a posting of bare short bullet lines
    with no sentence is read as having no body.
    """

    if _reads_as_prose(text):
        return True
    for line in text.splitlines():
        line = line.strip()
        words = len(line.split())
        if words >= _PROSE_LINE_WORDS and _has_requirement_cue(line):
            return True
        if words >= _CUE_SENTENCE_MIN_WORDS and line.endswith(_SENTENCE_END) and _has_requirement_cue(line):
            return True
    return False


def _reads_as_prose(text: str) -> bool:
    """A short real blurb: at least 15 words and 60% of them in lines of 8+ words.

    The scraped NexHealth page (integration names, nav labels, a few slogans)
    puts only ~42% of its words in long lines, so it stays unreadable; a
    one-paragraph "we are hiring" blurb is prose and is assessed.
    """

    counts = [len(line.split()) for line in text.splitlines() if line.strip()]
    total = sum(counts)
    if total < _PROSE_MIN_WORDS:
        return False
    return sum(n for n in counts if n >= _PROSE_LINE_WORDS) / total >= _PROSE_MIN_SHARE


# --- the assessment ----------------------------------------------------------------


def _parse_body(raw: Mapping[str, object]) -> AssessmentBody:
    from . import proposals

    proposals.validate_assessment_bounds(raw)
    return AssessmentBody.from_json(dict(raw))


# --- 0.1.11 N3 (assessment v9, SPEC 1.7): what follows a v9 answer -------------------------------------
#
# Everything here runs only for an answer whose rows carry v9 fields (``resume_gate.uses_v9_rules``). An answer
# in the v8 shape (every answer of the shipped v8 prompt) is stored exactly as before and nothing below runs.


def _checks_of(extras: AssessExtras | None) -> AssessChecks | None:
    """0.1.11.4 OBS: the counts of what the code checks did (rule/reason/action names only, no text, no ids)."""

    if extras is None:
        return None
    from collections import Counter

    def by(names: Iterable[str]) -> tuple[tuple[str, int], ...]:
        return tuple(sorted(Counter(names).items()))

    from .stated_check import QUESTION_ONLY_RULES

    return AssessChecks(
        # 0.1.11.4 A3: a rule that only drops the question of a row met ALREADY is counted by rule, not as a settled row.
        settled_rows=sum(1 for _row, rule in extras.met_by_master if rule not in QUESTION_ONLY_RULES),
        settled_by_rule=by(rule for _row, rule in extras.met_by_master),
        questions_dropped=len(extras.stated_questions),
        questions_capped=len(extras.capped_questions) + len(extras.capped_mandatory_questions),
        suggestions_dropped=by(reason for _kind, reason in extras.checked_suggestions),
        citations_cleaned=by(extras.checked_citations),
        questions_removed=(("place_not_in_posting", extras.unplaced_questions),) if extras.unplaced_questions else (),
    )


def _v9_body(body: AssessmentBody, extras: AssessExtras | None, row_ids: tuple[str, ...] | None) -> AssessmentBody:
    """The v9 answer as it is stored: every row with its id, the structured suggestions, and the pick only when a resume is suggested.

    ``extras``: what the boundary returned beside the payload (``assess_once``).
    ``row_ids``: the ids code gives the rows of a FIRST assessment
    (``requirements_list.extracted``); ``None`` when the prompt carried the
    list and the rows have its ids already.
    """

    from .resume_gate import SUGGEST, gate

    matrix = body.matrix if row_ids is None else tuple(replace(row, id=row_id) for row, row_id in zip(body.matrix, row_ids))
    decided = gate(matrix, body.structured_questions, body.verdict)
    return replace(
        body, matrix=matrix,
        structured_suggestions=() if extras is None else extras.structured_suggestions,
        # OD1: under a hold no pick is kept (the model's verdict stays as it came; the gate is what every reader uses).
        pick=extras.pick if extras is not None and decided.decision == SUGGEST else None,
    )


def _settle_and_record(
    response: AssessResponse, *, job: ResolvedJob, master_input: object | None, profile: object | None, home_root: Path, target: Path, now: str,
) -> None:
    """SPEC 1.7 step 4: settle the pick when the gate suggests a resume, and write the suggestion record.

    The assessment is stored already and nothing here undoes that: a
    selection that cannot be made (no renderer to measure pages with) is
    recorded as ``selection: null`` with its error code, and the record
    itself failing to write is logged, never raised.  No model is called.
    """

    from . import pick
    from .resume_gate import SUGGEST

    gate_record = response.resume_gate
    stored = getattr(master_input, "stored", None)
    inputs = None
    failed: str | None = None
    if gate_record is not None and gate_record.decision == SUGGEST and stored is not None and profile is not None:
        try:
            inputs = pick.pick_inputs(home_root, target, stored=stored, prior=master_input.prior, profile=profile, resume=response.resume, job=job)  # type: ignore[union-attr]
        except Exception:  # noqa: BLE001 - the assessment is stored and stays: the record says no pick was made, and the user picks it again (resume pick --refresh)
            _logger.warning("the inputs of an assessment's pick could not be read", exc_info=True)
            failed = pick.REFUSED_FAILED
    try:
        pick.settle_and_store(home_root, target, response, job=job, inputs=inputs, now=now, selection_error=failed)
    except Exception:  # noqa: BLE001 - the assessment is stored and stays: a selection or a record that fails is made again later (the pick step, resume pick)
        _logger.warning("the suggestion record of an assessment could not be written", exc_info=True)


def _config_location(target: Path) -> str:
    """``find-jobs.json``'s ``location`` (the operator's own "Denver, CO"),
    tolerantly: missing/unreadable/starter/null -> ``""`` (rendered
    "unknown" by ``assessment_core.render_assess_prompt``).

    assess-prompt-v2 (v0.1.9), operator decision: the candidate's location
    reaches the prompt as {{candidate_location}} so assess.md rule 4 can
    decide a posting's state/province restriction without asking; a request
    ``preferences.location`` overrides it (see ``run_quick_assessment``).
    """

    path = target / "find-jobs.json"
    if path.is_symlink() or not path.is_file():
        return ""
    try:
        return FindJobsConfig.from_json(parse_json_bytes(path.read_bytes())).location or ""
    except Exception:
        return ""


def _config_work_mode(home_root: Path, target: Path) -> str:
    """The default profile's work mode, as a run for it would seal it (0110-038).

    ``find-jobs.json``'s ``work_mode``, else the setup's saved answer
    (``effective_config.default_search_settings``); missing or unreadable ->
    ``""`` (no CANDIDATE WORK MODE paragraph in the prompt).
    """

    from .find_jobs.effective_config import default_search_settings

    try:
        settings = default_search_settings(home_root=home_root, target=target)
    except Exception:  # noqa: BLE001 - a missing or unreadable setting means no work-mode paragraph, never a failed assessment
        return ""
    return "" if settings is None else settings.work_mode


def candidate_location_and_work_mode(preferences, profile, *, home_root: Path, target: Path) -> tuple[str, str]:
    """The candidate's own location and work mode, as the assess prompt gets them.

    ``preferences`` are the effective ones (``resolve_preferences``); its
    ``location`` is set only when the request carried one. One rule for the
    assessment itself and for ``assessment_basis`` (what a stored assessment
    is compared with), so the two cannot drift.

    0.1.11.9, ONE set of candidate facts: they are facts about the person, not
    about a search, so they are read where the default role's always were (the
    shared find-jobs.json), whichever role asked.  A role's own
    ``search_settings`` are search filters only (until 0.1.11.9 a role with its
    own settings was assessed for ITS location and work mode, 0110-022 and
    0110-038).  ``profile`` is no longer read.

    Location (assess-prompt-v2): the request's ``preferences.location`` when
    given, else find-jobs.json's. Work mode (0110-038): find-jobs.json's,
    filled from the setup's saved answer like a run's sealed config;
    "any"/none adds nothing to the prompt.
    """

    location = preferences.location if preferences.location is not None else _config_location(target)
    return location, _config_work_mode(home_root, target)


#: A model id as an adapter names it (``claude-opus-5-5``, ``gpt-5.1-codex``, ``llama3.1:8b``): never free text.
_MODEL_ID = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_.:/+-]{0,127}\Z")


def _model_id(value: str | None) -> str | None:
    """``value`` when it is shaped like a model id, else ``None`` (nothing else is stored as one)."""

    return value if value is not None and _MODEL_ID.fullmatch(value) else None


def _default_model_target(target: Path) -> ModelTarget:
    """``find-jobs.json``'s ``default_model_target``, tolerantly (missing/
    unreadable/starter -> the contract default, ``ollama_local``)."""

    path = target / "find-jobs.json"
    if path.is_symlink() or not path.is_file():
        return ModelTarget.OLLAMA_LOCAL
    try:
        return FindJobsConfig.from_json(parse_json_bytes(path.read_bytes())).default_model_target
    except Exception:
        return ModelTarget.OLLAMA_LOCAL


def _resolve_workpad(home_root: Path, target: Path):
    from ..workpad import resolve_workpad

    try:
        return resolve_workpad(home_root=home_root, requested_target=target, gig_id=None, allow_semantic_state=True)
    except Exception as exc:
        raise QuickAssessError("profile_unavailable", "no Scout gig is available for this folder; run `gigai scout install` or pass --resume-text") from exc


def _apply_job_overrides(job: ResolvedJob, request: AssessRequest) -> ResolvedJob:
    title = request.job.title if request.job.title is not None else job.title
    company = request.job.company if request.job.company is not None else job.company
    if title == job.title and company == job.company:
        return job
    return ResolvedJob(
        job_identity=job.job_identity,
        source_url=job.source_url,
        normalized_url=job.normalized_url,
        fetch_kind=job.fetch_kind,
        title=title,
        company=company,
        location=job.location,
        text=job.text,
        text_sha256=job.text_sha256,
    )


def _resolve_binding(config: GigAIConfig, model_target: ModelTarget, *, home_root: Path) -> _ObservedBinding:
    from . import proposal_execution
    from .find_jobs import bindings

    # Inert unless GIGAI_SCOUT_FIND_JOBS_TEST_MODEL=1: the same fixture
    # transport the run path installs before its first model call, installed
    # here too so a server that has never started a run still intercepts.
    bindings._patch_test_model_transport(config)
    try:
        adapter_target = proposal_execution._resolve_configured_target_name_for_adapter(config, model_target.value)
        binding = proposal_execution.resolve_model_adapter(config, adapter_target, home_root=home_root)
    except (
        AdapterFactoryError,
        ModelTargetResolutionError,
        proposal_execution.ScoutProposalExecutionError,
        KeyError,
        # uat-bug-035: a CLI target whose executable is not on PATH
        # ("claude executable is not available on PATH"; codex the same).
        ModelInvocationError,
    ) as exc:
        raise QuickAssessError("model_target_unavailable", str(exc) or "the configured model target or credential is unavailable") from exc
    return _ObservedBinding(binding, _ObservedPort(binding.port, _seam_deadline_seconds()))


def run_quick_assessment(
    request: AssessRequest,
    *,
    home_root: Path,
    target: Path,
    config: GigAIConfig | None = None,
    trigger: str | None = None,
    resolved_job: ResolvedJob | None = None,
    variant: AssessVariant | None = None,
) -> AssessResponse:
    """Assess ``request.job`` against ``request.resume`` and store the answer.

    0.1.10.7 M2 (the pipeline): ``resolved_job`` is the job already resolved
    (nothing is fetched); ``variant`` assesses against the tailored resume's
    text and stores the answer at ``tailored_variant_path``, never over the
    base assessment.

    ``trigger`` names what caused this assessment in the stored verdict
    history (Q4a): ``None`` (the default) records ``"assess"`` for a job
    never assessed before and ``"reassess"`` otherwise; ``POST /api/answers``
    passes ``"answer:<question_id>"``.

    Raises ``QuickAssessError`` with one of: ``job_input_invalid``,
    ``resume_input_invalid``, ``invalid_value`` (bad URL), ``job_text_unavailable``,
    ``job_fetch_failed``, ``profile_not_found``, ``profile_unavailable``,
    ``resume_unavailable``, ``resume_digest_mismatch``, ``model_target_unavailable``,
    ``model_unavailable``, ``model_denied``, ``assess_timeout``, ``model_output_invalid``,
    ``posting_requirements_unreadable``, ``target_unavailable``, ``assessment_not_stored``.

    0110-8-09, the invariant: a model call of this assessment is ``ok`` in the
    call metrics ONLY when its answer was stored. An answer that is withheld
    (``posting_requirements_unreadable``) or cannot be written
    (``assessment_not_stored``) settles its call as an error with that code, and
    the caller gets the same code: a success never leaves nothing behind.
    """

    started = time.monotonic()
    timing = _StageTiming()
    home_root = Path(home_root)
    target = Path(target)
    if variant is None:
        request, resolved_job = _kept_posting(request, resolved_job, home_root, target)

    # 1. Job text (public data; network only for a URL).
    try:
        if resolved_job is not None:
            job = resolved_job
        else:
            # 0110-10-04: the posting Scout already holds (the index's, or the one the stored assessment was
            # made on) before the URL; a re-assessment never becomes a scrape of the company's page.
            job = resolve_job_for_assessment(
                request.job, home_root=home_root, target=target, open_client=lambda: job_fetch_client(),
                resolve=lambda job_input_, client, **stored: resolve_job(job_input_, client=client, home_root=home_root, **stored),
            )
    except FindJobsContractError as exc:
        raise QuickAssessError(exc.code, str(exc)) from exc
    # PL2: the posting's digest as fetched (the index's ``content_sha256``), before any title override.
    posting_digest = posting_sha256(job.title, job.text)
    job = _apply_job_overrides(job, request)

    # 1b. BLOCK1: a page that came back as a site's menu and footer (no posting body in it) is refused BEFORE
    #     any model call: nothing to read, nothing to spend. Pasted text and the boards' own text are not held to it.
    if job.fetch_kind == "generic" and not has_posting_body(job.text):
        raise QuickAssessError(ERROR_POSTING_UNREADABLE, POSTING_UNREADABLE_MESSAGE, reason=REASON_NO_POSTING_BODY)

    # 2. Resume identity + text (the pinned profile resume, or ephemeral).
    profile = None
    resolved = None
    try:
        if request.resume.is_ephemeral:
            resume = resolve_resume(request.resume, resolved=None, home_root=home_root, target=target)  # type: ignore[arg-type]
        else:
            resolved = _resolve_workpad(home_root, target)
            profile = resolve_profile(request.resume, resolved=resolved, home_root=home_root, target=target)
            assert profile is not None
            resume = resume_for_profile(profile, resolved=resolved, home_root=home_root, target=target)
    except FindJobsContractError as exc:
        raise QuickAssessError(exc.code, str(exc)) from exc

    # 3. Effective preferences: find-jobs.json (visa, countries), with the
    #    request's own values overriding them. No role's titles (0.1.11.9).
    preferences = resolve_preferences(request.preferences, target=target, profile=profile)
    assert preferences.countries is not None and preferences.titles is not None
    assert preferences.visa_sponsorship_required is not None
    # 3b. The candidate's own location (assess-prompt-v2): the request's
    #     ``preferences.location`` when given, else find-jobs.json's
    #     ``location``. Kept OUT of the echoed ``preferences`` unless the
    #     request carried it, so a stored/served response's preferences
    #     object is unchanged for every caller that never sends one.
    # 0.1.11.9: ONE set of candidate facts, whichever role asked (a role's own
    #     search settings are search filters only).
    # 0110-038: the work mode too ("any"/none adds nothing to the prompt).
    candidate_location, candidate_work_mode = candidate_location_and_work_mode(
        preferences, profile, home_root=home_root, target=target
    )

    # 4. Storage path first, so the response can name it and a prior
    #    ``created_at`` survives a re-assessment.
    try:
        if variant is not None:
            resume = replace(resume, text=variant.resume_text)
            # 0.1.11.9 PJ6: the JOB's own variant, whichever role asked; a role folder's older one is what it reads first.
            path = tailored_variant_write_path(home_root, target, resume.profile_id, job.job_identity)
            previous_path = tailored_variant_path(home_root, target, resume.profile_id, job.job_identity)
        else:
            # 0.1.11.9: the JOB's own file, whichever role asked (its id is recorded inside, as before).
            path = previous_path = quick_assess_write_path(home_root, target, resume.profile_id, job.job_identity)
    except Exception as exc:
        raise QuickAssessError("target_unavailable", "this folder is not bound to a GigAI project") from exc
    previous = _read_stored(previous_path)

    # 4b. Prior answers (P3's Q&A loop), user-level since 0.1.10.7 C: every
    #     answer the user gave, for any profile and any posting, rendered
    #     into the prompt so the model never re-asks something already
    #     answered (assess.md rule 8). ``bank_answers`` is the same answers
    #     as short lines (id, the question as asked, a one-line answer) for
    #     the STORY BANK paragraph: a requirement worded differently reuses
    #     the answer in this same call. ``for_job`` adds the few stories that
    #     match THIS posting (searched locally) to those lines, as evidence.
    #     A pasted resume reads the same bank. No gig: none, not fatal.
    #     One builder for every path that renders the assess prompt
    #     (``story_bank.assess_bank``: this, assess-all and a find-jobs run).
    bank = story_bank.assess_bank(home_root=home_root, target=target, profile_id=resume.profile_id, resume_text=resume.text)
    job_bank = bank.for_job(title=job.title, text=job.text)

    # 4c. 0.1.10.9 master P7: with a master resume stored, the prompt's RESUME for a profile is the evidence view of
    #     the master for THIS posting (``assess_master``), not the profile's 2 pages. ``None`` (no master, a pasted
    #     resume, a resume replaced by hand, the tailored variant, or the switch on the profile's view): the
    #     profile's resume, exactly as before. ``resume`` stays the identity the assessment is stored under.
    #     0.1.11 N3: with ids on its lines when the shipped prompt explains them (the v8 file does not: nothing changes).
    master_input = None
    if variant is None and profile is not None:
        from .assess_master import assess_input

        master_input = assess_input(
            home_root=home_root, target=target, profile=profile, title=job.title, posting_text=job.text, company=job.company,
            location=job.location, resolved=resolved, ids=prompt_reads_ids(),
        )
    # 4d. 0.1.11 N3 (SPEC 1.4): the posting's stored requirement list, when the shipped prompt has a place for it.
    #     The answer must then hold exactly its rows, by id.
    listed = None
    if variant is None and template_takes(PLACEHOLDER_REQUIREMENTS):
        from .requirements_list import read_list

        listed = read_list(home_root, target, posting_digest)

    # 5. Model target -> adapter (C1/C11), then the shared core (P1).
    model_target = request.model_target or _default_model_target(target)
    active = config if config is not None else load_config(home_root)
    # 0.1.10.7 E: every call of this binding is recorded (``call_metrics``), a timeout of the test seam included.
    meter = CallMeter(
        KIND_ASSESS, model_target.value, home_root, target, profile_id=resume.profile_id, job=job.job_identity
    )
    assess_context = build_assess_context(
        resume_text=resume.text if master_input is None else master_input.resume_text,
        visa_sponsorship_required=preferences.visa_sponsorship_required,
        countries=tuple(preferences.countries),
        titles=tuple(preferences.titles),
        location=candidate_location,
        bank=job_bank,
        work_mode=candidate_work_mode,
        resume_ids=() if master_input is None else master_input.resume_ids,
        resume_notes=master_input is not None and master_input.resume_notes,
        pick_lines=0 if master_input is None else master_input.pick_lines,
        requirements=() if listed is None else listed.rows,
        master_markdown="" if master_input is None else master_input.master_markdown,  # 0.1.11.12 F1: the strict check reads the whole master
    )
    # 0.1.11 (orchestrator #44): a model that returns too few real requirement rows for a posting that states many
    # (the guard below refuses to store it) gets ONE more call before the user sees an error. The refused call is
    # recorded as unused (0110-8-09); ``GUARD_RETRIES`` counts how often this happened, for the eval's report.
    guard_retries = 0
    # 0.1.11 MODELPIN: ONE model-policy state per assessment, not per binding: a guard retry builds a new binding, and a
    # refused evaluated model is asked (and refused) once, the default model answers the rest (outside the meter: all counted).
    policy = assess_model.PolicyState()
    while True:
        observed = _resolve_binding(active, model_target, home_root=home_root)
        binding = meter.bind(_TimedBinding(observed, timing))
        assess_model.apply(binding, model_target.value, policy)
        try:
            attempt = assess_once(
                binding,
                AssessJob(title=job.title, company=job.company, location=job.location, posting_text=job.text),
                assess_context,
                parse=_parse_body,
                keep_thin=True,
            )
        finally:
            binding.close()
        timing.parse += attempt.parse_seconds
        # GUARDFIX: a thin answer (1-2 requirement rows on a long posting) is retried once like a refused one, but is
        # stored with a note when the retry is thin too (below); only an answer with no usable row is refused.
        refused = (
            attempt.incomplete_posting
            if not attempt.ok
            else attempt.thin_requirements is not None or posting_requirements_unreadable(job.text, attempt.parsed, job.fetch_kind)  # type: ignore[arg-type]
        )
        if refused and guard_retries < GUARD_RETRY_LIMIT:
            meter.unused(ERROR_POSTING_UNREADABLE)
            guard_retries += 1
            GUARD_RETRIES.append(job.job_identity)
            continue
        break
    before = max(0.0, time.monotonic() - started - timing.call - timing.parse)

    if not attempt.ok:
        if attempt.incomplete_posting:
            # uat-bug-046: nothing is stored; the job stays "not assessed".
            meter.unused(ERROR_POSTING_UNREADABLE)  # 0110-8-09: the call answered, its answer is not kept
            raise QuickAssessError(ERROR_POSTING_UNREADABLE, POSTING_INCOMPLETE_MESSAGE, reason=REASON_TOO_FEW_REQUIREMENTS)
        reason = attempt.not_assessed_reason
        if reason is NotAssessedReason.MODEL_OUTPUT_INVALID:
            detail = attempt.validation_error or "the model's answer did not match the assessment schema"
            raise QuickAssessError("model_output_invalid", f"the model's answer was invalid after one retry: {detail}")
        if reason is NotAssessedReason.MODEL_DENIED:
            raise QuickAssessError("model_denied", "the configured policy refused this model call")
        if binding.port.timed_out:
            raise QuickAssessError("assess_timeout", "the model call timed out; try again or pick a faster model target")
        raise QuickAssessError("model_unavailable", "the configured model is unavailable right now")

    body = attempt.parsed
    assert isinstance(body, AssessmentBody)
    requirements_note = None if attempt.thin_requirements is None else requirements_note_text(attempt.thin_requirements)
    held_unreadable = False
    if posting_requirements_unreadable(job.text, body, job.fetch_kind):
        if job.fetch_kind != "pasted":
            # Nothing is stored: the job stays "not assessed", never Matched.
            meter.unused(ERROR_POSTING_UNREADABLE)  # 0110-8-09
            raise QuickAssessError(ERROR_POSTING_UNREADABLE, POSTING_UNREADABLE_MESSAGE, reason=REASON_NO_REQUIREMENTS)
        # BLOCK1: PASTED text is what the user chose to give: the answer is HELD (pending, no resume suggested) with a
        # visible note, never matched on nothing. The user checks the paste and assesses again.
        # It is stored without a v9 gate (``held_unreadable``): readers without a gate follow the verdict, and a pending
        # one suggests no resume.
        body = replace(body, verdict=Verdict.PENDING_USER_ANSWERS, pick=None, structured_suggestions=())
        requirements_note = PASTED_UNREADABLE_NOTE
        held_unreadable = True
    requirements_note = with_posting_capped_note(requirements_note, job.text)
    from .proposal_execution import _usage_block

    usage = _usage_block([attempt.usage] if attempt.usage is not None else [], UsageBlock)
    producer = Producer(
        _PRODUCER_CALLABLE, _PRODUCER_VERSION, _PRODUCER_ACTOR, model_target, binding.port.name or model_target.value
    )
    assessed_at = _now()
    # 0.1.11 N3 (SPEC 1.7): a v9 answer (its rows carry v9 fields) gets its row ids, its gate and, below, its
    # requirement list, selection and suggestion record. A v8 answer is stored as it always was.
    from .resume_gate import gate, uses_v9_rules

    is_v9 = variant is None and not held_unreadable and uses_v9_rules(body.matrix)
    extracted_list = None
    requirements_ref = None
    resume_gate = None
    checks = None
    if is_v9:
        row_ids = None
        if listed is not None:
            requirements_ref = listed.ref()
        else:
            from .requirements_list import extracted

            extracted_list, row_ids = extracted(
                posting_digest, body.matrix, extracted_at=assessed_at, prompt_version=assess_prompt_version(candidate_work_mode),
                model=_model_id(getattr(binding.port, "resolved_model", None)), profile_id=resume.profile_id, posting_text=job.text,
            )
        body = _v9_body(body, attempt.extras, row_ids)
        resume_gate = gate(body.matrix, body.structured_questions, body.verdict).record()
        checks = _checks_of(attempt.extras)
    if trigger is None:
        trigger = TRIGGER_ASSESS if previous is None else TRIGGER_REASSESS
    history = _history_with(previous, VerdictHistoryEntry(at=assessed_at, verdict=body.verdict, trigger=trigger))
    response = AssessResponse(
        job=job,
        resume=resume,
        preferences=preferences,
        result=body,
        producer=producer,
        usage=usage,
        instructions_digest=INSTRUCTIONS_DIGEST,
        created_at=previous.created_at if previous is not None else assessed_at,
        stored_path=os.fspath(path),
        updated_at=assessed_at,
        history=history,
        posting_text=None if job.fetch_kind == "pasted" else job.text,
        origin=_origin_for(request, previous),
        # 0110-039: the basis, as a run seals it: what this verdict was made
        # with, so a later read can tell it from what the profile would be
        # assessed with now (``assessment_basis``).
        prompt_version=assess_prompt_version(candidate_work_mode),
        constraints_digest=constraints_digest(
            visa_sponsorship_required=preferences.visa_sponsorship_required,
            countries=tuple(preferences.countries),
            location=candidate_location,
            work_mode=candidate_work_mode,
        ),
        story_bank=None if bank.profile_id is None else StoryBankStamp(bank.profile_id, bank.digest, dict(bank.marks)),
        # 0.1.10.7 PL2: the rest of a run's seal (``assessment_basis``).
        profile_ref=None if profile is None else ProfileRef(profile.profile_id, profile.revision, profile.content_digest),
        posting_sha256=posting_digest,
        model=_model_id(getattr(binding.port, "resolved_model", None)),
        resume_basis=None if master_input is None else master_input.basis,
        requirements_ref=requirements_ref,
        resume_gate=resume_gate,
        checks=checks,
        requirements_note=requirements_note,
        model_asked=_model_id(policy.asked),
        model_fallback=policy.fallback,
    )
    # 1. Store the assessment (0110-8-09: a call is ok only when its answer was stored).
    store_started = time.monotonic()
    try:
        atomic_write(path, json.dumps(response.to_json(), indent=2, sort_keys=True).encode("utf-8"))
    except OSError as exc:
        # 0110-8-09: the model answered and the answer could not be written: a named failure, never a silent success.
        meter.unused(ERROR_NOT_STORED)
        raise QuickAssessError(ERROR_NOT_STORED, f"the assessment could not be stored ({type(exc).__name__}); nothing was saved") from exc
    if is_v9:
        # 2. The requirement list: a first assessment's own rows become the posting's list unless one is stored
        #    already (the first to write wins); the assessment then says which list its rows are. A list that
        #    cannot be written leaves the assessment stored, without a reference.
        if extracted_list is not None:
            from .requirements_list import settle_first

            try:
                response = replace(response, requirements_ref=settle_first(home_root, target, extracted_list))
                atomic_write(path, json.dumps(response.to_json(), indent=2, sort_keys=True).encode("utf-8"))
            except OSError:
                _logger.warning("the requirement list of a posting could not be stored", exc_info=True)
        # 3. The gate is stored with the assessment above. 4. The selection and the suggestion record (no model call).
        store_finished = time.monotonic()
        _settle_and_record(response, job=job, master_input=master_input, profile=profile, home_root=home_root, target=target, now=assessed_at)
    else:
        store_finished = time.monotonic()
    if (bank.entries or bank.stories) and variant is None:
        # Which answers and stories this assessment cited ("Story bank <id>: ...").
        story_bank.record_reuse(
            home_root=home_root, target=target, entries=bank.entries, stories=bank.stories,
            evidence=[evidence for row in body.matrix for evidence in row.resume_evidence],
            posting={"job_identity": job.job_identity, "title": job.title, "company": job.company, "url": job.source_url},
        )
    finished = time.monotonic()
    _logger.info(
        "assess stages before=%.6fs call=%.6fs parse=%.6fs store=%.6fs settle=%.6fs total=%.6fs "
        "answer_chars=%d attempts=%d guard_retries=%d model=%s",
        before, timing.call, timing.parse, store_finished - store_started, finished - store_finished,
        finished - started, timing.answer_chars, timing.attempts, guard_retries,
        re.sub(r"[^A-Za-z0-9_.:/-]", "_", timing.model),
    )
    return response


__all__ = [
    "EPHEMERAL_RESUME_KEY",
    "ERROR_NOT_STORED",
    "JOB_RECORD",
    "ERROR_POSTING_UNREADABLE",
    "POSTING_UNREADABLE_REASONS",
    "REASON_NO_POSTING_BODY",
    "REASON_NO_REQUIREMENTS",
    "REASON_TOO_FEW_REQUIREMENTS",
    "TAILORED_VARIANT_DIR",
    "TRIGGER_ANSWER_PREFIX",
    "TRIGGER_ASSESS",
    "TRIGGER_REASSESS",
    "AssessVariant",
    "QuickAssessError",
    "ReassessTarget",
    "candidate_location_and_work_mode",
    "find_quick_assessment_by_job_identity",
    "is_pasted",
    "job_quick_assess_path",
    "job_quick_assessments",
    "list_quick_assessments",
    "quick_assess_dir",
    "quick_assess_path",
    "quick_assess_write_path",
    "read_quick_assessment",
    "read_tailored_variant",
    "reassess_target",
    "resume_key",
    "run_quick_assessment",
    "tailored_variant_path",
    "tailored_variant_write_path",
]
