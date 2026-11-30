"""Durable private-Git semantic journal for an already provisioned workpad."""

from __future__ import annotations

import base64
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
import fnmatch
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
from typing import Callable, Collection, Iterable, Iterator, TypeVar

from gigai_core.canonical import (
    canonical_json_bytes,
    digest_imported_bytes,
    digest_owned_text,
    parse_json_bytes,
)
from .canonical_ids import (
    EntityPrefix,
    parse_json_front_matter,
    render_json_front_matter,
    validate_entity_id,
)
from .diagnostics import run_mount_probes
from .workpad import (
    RUN_LOCAL_ARTIFACT_EXCLUDES,
    WORKPAD_GITIGNORE,
    WORKPAD_GIT_USER_EMAIL,
    WORKPAD_GIT_USER_NAME,
    WORKPAD_V2_GITIGNORE,
    WORKPAD_LAYOUT_PATH,
    committed_read_cache_active,
    layout_paths_touched,
    ownership_config_proven,
    read_cache_key_lock as _read_cache_key_lock,
    read_still_holds,
    repository_check_holds,
    scratch_cache_path,
    straight_commits_between,
    straight_history,
    workpad_fingerprint,
    workpad_head_without_git,
    workpad_layout_version,
)


LOCK_FILENAME = "gigai-writer.lock"
LOCK_TIMEOUT_SECONDS = 10.0
_MUTABLE_CAPABILITY_MANIFEST = re.compile(
    r"^manifests/capabilities/capmanifest_[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\.json$"
)
SEQUENCE_TRAILER = "GigAI-Handoff-Sequence"
HANDOFF_TRAILER = "GigAI-Handoff"
TRANSACTION_DIRECTORY = "scratch"
TRANSACTION_PREFIX = ".gigai-journal-"
TRANSITIONS = frozenset(
    {
        "creation_started",
        "proposal_interview_started",
        "proposal_interview_references_selected",
        "proposal_interview_updated",
        "gig_discovery_manifest_written",
        "proposal_interview_blocked",
        "proposal_interview_approved",
        "gig_builder_researching",
        "gig_builder_draft_ready",
        "gig_builder_failed",
        "gig_builder_approved",
        "gig_builder_revised",
        "gig_builder_rejected",
        "improvement_manifest_staged",
        "gig_proposal_ready",
        "gig_graph_set_proposed",
        "gig_proposal_feedback_recorded",
        "gig_proposal_revised",
        "gig_proposal_approved",
        "gig_proposal_rejected",
        "run_started",
        "run_review_loop_materialized",
        "run_plan_sealed",
        "requirements_baseline_approved",
        "provider_review_no_fix_required",
        "goal_started",
        "goal_completed",
        "goal_failed",
        # A host-owned proposal invocation attempt is durable evidence, not a
        # Goal terminal transition.  It may be committed after a competing
        # Run cancellation and is read through the proposal attempt reader.
        "proposal_invocation_recorded",
        "tailor_invocation_recorded",
        "goal_blocked",
        "gate_waiting",
        "gate_continued",
        "recovery_followed",
        "run_succeeded",
        "run_failed",
        "run_cancelled",
        "run_interrupted",
        "comparison_started",
        "gig_accepted",
        "gig_closed",
        "target_effect_authorized",
        "target_effect_prepared",
        "target_effect_exposed",
        "target_effect_verified",
        "target_effect_applied",
        "target_effect_refused",
        "target_effect_failed",
        "target_effect_cancelled",
        "target_effect_rolled_back",
        "target_effect_blocked",
        "occurrence_declared",
        "occurrence_triggered",
        "occurrence_snapshot_verified",
        "occurrence_run_prepared",
        "occurrence_run_terminal",
        "occurrence_compared",
        "occurrence_closed",
        "occurrence_blocked",
        "occurrence_skipped",
        "occurrence_cancelled",
        "occurrence_unavailable",
        "occurrence_failed",
        "occurrence_missed",
        "comparison_published",
        "workpad_layout_migrated",
        "template_instance_bound",
        "scout_source_materialized",
        "scout_public_acquisition_progress",
        "scout_profile_revised",
        "scout_profile_selected",
        "capability_review_decided",
        "capability_successor_prepared",
        "private_reference_imported",
        "run_input_imported",
        "private_record_revised",
        "private_record_archived",
        "external_recording_plan_sealed",
        "external_recording_started",
        "external_recording_checkpointed",
        "external_recording_waiting_input",
        "external_recording_succeeded",
        "external_recording_cancelled",
        "external_recording_interrupted",
    }
)
JournalObserver = Callable[[str], None]
JournalContinuation = Callable[["JournalEntry"], "JournalTransition"]
_WriterResult = TypeVar("_WriterResult")


class JournalError(RuntimeError):
    code = "journal_error"


class JournalConflictError(JournalError):
    code = "journal_conflict"
    #: RJ2: the command to run, on the one refusal an interrupted write explains (:func:`_extra_working_evidence`); else ``None``.
    next_action: str | None = None


#: 0110-10-17: the command that runs :func:`reconcile_journal` over every managed workpad of a home
#: (``gigai.diagnostics.run_journal_repair``). A write refused behind an interrupted one names it.
JOURNAL_REPAIR_COMMAND = "gigai doctor --repair-journal"
#: What a read adds when it meets a file no commit holds: an interrupted write leaves such files too (not only it).
INTERRUPTED_WRITE_HINT = f": if a save was interrupted, run '{JOURNAL_REPAIR_COMMAND}' to finish it, then retry"


class JournalReconciliationRequired(JournalError):
    code = "journal_reconciliation_required"
    #: The command to run when :func:`reconcile_journal` is what lets the refused write through; else ``None``.
    next_action: str | None = None


def _interrupted_write(found: str) -> JournalReconciliationRequired:
    """The refusal of a write that met an earlier, interrupted one: it names the command that finishes it."""

    refusal = JournalReconciliationRequired(
        f"{found}: an earlier write was interrupted; run '{JOURNAL_REPAIR_COMMAND}' to finish it, then retry"
    )
    refusal.next_action = JOURNAL_REPAIR_COMMAND
    return refusal


def _extra_working_evidence(root: Path, head: str) -> JournalConflictError:
    """RJ2: the refusal of a read that met a file no commit holds; it says so when an interrupted write left that file.

    A write killed after it replaced its files and before its commit leaves them uncommitted, with its
    transaction in ``scratch/``: every later save AND read ends here, not at :func:`_interrupted_write`'s
    sites. When the transaction :func:`reconcile_journal` would finish is there (the next sequence's), the
    refusal carries :func:`_interrupted_write`'s sentence and ``next_action`` (it stays a
    ``JournalConflictError``: its callers catch that); a stray file with no such transaction is refused in
    the words it always was. Asked only here, on the refusal: a read that is not refused looks at nothing
    more, and a refusal with no transaction file in ``scratch/`` asks git nothing.
    """

    found = "journal working evidence is extra or redirected"
    try:
        if any(name.startswith(TRANSACTION_PREFIX) for name in os.listdir(root / TRANSACTION_DIRECTORY)):
            pending = _transaction_path(root, _next_sequence(root, head)[0])
            if pending.exists() or pending.is_symlink():
                refusal = JournalConflictError(str(_interrupted_write(found)))
                refusal.next_action = JOURNAL_REPAIR_COMMAND
                return refusal
    except (JournalError, OSError):
        pass  # what is there cannot be read as an interrupted write: the refusal names nothing more
    return JournalConflictError(found + INTERRUPTED_WRITE_HINT)


class JournalUnbornError(JournalReconciliationRequired):
    """The private Git substrate exists but has no committed journal yet."""

    code = "journal_unborn"


class JournalArtifactMissingError(JournalConflictError):
    """A requested immutable artifact has not yet been published."""

    code = "journal_artifact_missing"


class InterprocessLockUnavailable(JournalError):
    code = "interprocess_lock_unavailable"


@dataclass(frozen=True)
class JournalEntry:
    sequence: int
    handoff_id: str
    path: Path
    commit: str


@dataclass(frozen=True)
class ReconciliationResult:
    reconciled: bool
    sequence: int | None
    commit: str | None


@dataclass(frozen=True)
class JournalArtifact:
    """One stable workpad file committed with its semantic handoff."""

    path: str
    content: bytes


@dataclass(frozen=True)
class JournalTransition:
    """Caller-owned data for one semantic journal entry."""

    handoff_id: str
    transition: str
    body: str
    artifacts: tuple[JournalArtifact, ...] = ()
    front_matter: dict[str, object] | None = None


@dataclass(frozen=True)
class JournalWriter:
    """One already-validated writer critical section.

    It is intentionally only handed to a callback while the private-Git lock
    is held.  Storage services use it for their lookup/CAS/publish sequence;
    ordinary callers continue to use :func:`record_transition`.
    """

    root: Path
    project_id: str
    gig_id: str
    observer: JournalObserver

    def record(self, entry: JournalTransition, *, allow_artifact_replacement: bool = False) -> JournalEntry:
        _validate_ids(self.project_id, self.gig_id, entry.handoff_id)
        _validate_transition(entry.transition, entry.body)
        checked = JournalTransition(
            entry.handoff_id,
            entry.transition,
            entry.body,
            _validate_artifacts(entry.artifacts),
            entry.front_matter,
        )
        return _record_transition_locked(
            self.root,
            self.project_id,
            self.gig_id,
            checked,
            self.observer,
            allow_artifact_replacement,
        )

    def snapshot(
        self, prefixes: tuple[str, ...], child_prefixes: tuple[tuple[str, str], ...] = ()
    ) -> "JournalSnapshot":
        """Capture and verify one committed private-artifact tree at this lock.

        ``child_prefixes`` is :func:`read_committed_snapshot`'s: each
        ``(parent, pattern)`` adds ``<parent><child>/`` for every committed
        direct child directory of ``parent`` whose name fully matches
        ``pattern``, listed at the head this section holds (it cannot move).
        A writer that consults only ``records/record_<uuid>/`` names that
        family this way instead of capturing all of ``records/``.
        """

        if child_prefixes:
            head = self.head()
            children = _committed_child_prefixes(self.root, head, child_prefixes) if head is not None else ()
            prefixes = tuple(dict.fromkeys((*prefixes, *children)))
        return _capture_committed_snapshot(
            self.root, self.project_id, self.gig_id, prefixes
        )

    # 0110-036: what a caller that keeps a family between writes asks under
    # the lock, of the workpad this section already checked.

    def head(self) -> str | None:
        """The journal head now; it cannot move while this section holds the lock."""

        return _committed_head(self.root)

    def is_committed(self, path: str) -> bool:
        """Whether ``path`` is in the tree at the head."""

        checked = _validate_artifacts((JournalArtifact(path, b""),))[0].path
        head = self.head()
        if head is None:
            return False
        return _git(self.root, "cat-file", "-e", f"{head}:{checked}", check=False).returncode == 0

    def additions(self, old_head: str, prefix: str, known: Collection[str]) -> dict[str, tuple[str, bytes]] | None:
        """:func:`read_committed_additions` from ``old_head`` to the head now."""

        head = self.head()
        if head is None:
            return None
        return _read_committed_additions(self.root, self.gig_id, old_head, head, prefix, known)

    def family(self, prefix: str) -> tuple["JournalSnapshot", frozenset[str]]:
        """:func:`read_committed_family`."""

        if not _snapshot_prefix_is_valid(prefix):
            raise JournalConflictError("journal snapshot prefixes are invalid")
        history: dict[str, list[str]] = {}
        snapshot = _capture_committed_snapshot(self.root, self.project_id, self.gig_id, (prefix,), history)
        return snapshot, frozenset(history)

    def blob_ids(self, head: str, prefix: str) -> dict[str, str] | None:
        """:func:`committed_blob_ids`."""

        return _committed_blob_ids(self.root, head, prefix)


@dataclass(frozen=True)
class JournalSnapshot:
    """Exact committed bytes plus a checked working-tree mirror at one HEAD.

    ``read_token`` (0110-033) is set on a snapshot answered inside
    ``workpad.committed_read_cache``: two snapshots with the same token hold
    the same artifacts, whatever their heads, so what was built from one need
    not be built again from the other. ``None`` says nothing.
    """

    head: str
    artifacts: dict[str, bytes]
    read_token: object | None = field(default=None, compare=False, repr=False)


def run_with_journal_writer(
    *,
    workpad: Path,
    project_id: str,
    gig_id: str,
    operation: Callable[[JournalWriter], _WriterResult],
    lock_timeout_seconds: float = LOCK_TIMEOUT_SECONDS,
    observer: JournalObserver | None = None,
) -> _WriterResult:
    """Run lookup, compare-and-swap, and publication as one writer operation."""

    _validate_ids(project_id, gig_id, None)
    root = _validate_workpad(workpad, project_id, gig_id)
    _require_mount_probes(root)
    with _writer_lock(root / ".git" / LOCK_FILENAME, lock_timeout_seconds):
        return operation(JournalWriter(root, project_id, gig_id, observer or (lambda _step: None)))


def record_transition(
    *,
    workpad: Path,
    project_id: str,
    gig_id: str,
    handoff_id: str,
    transition: str,
    body: str,
    artifacts: tuple[JournalArtifact, ...] = (),
    front_matter: dict[str, object] | None = None,
    lock_timeout_seconds: float = LOCK_TIMEOUT_SECONDS,
    observer: JournalObserver | None = None,
    allow_artifact_replacement: bool = True,
) -> JournalEntry:
    """Durably record one caller-owned semantic transition under the writer lock."""

    entry = JournalTransition(handoff_id, transition, body, artifacts, front_matter)
    return _record_chain(
        workpad=workpad,
        project_id=project_id,
        gig_id=gig_id,
        first=entry,
        continuation=None,
        lock_timeout_seconds=lock_timeout_seconds,
        observer=observer,
        allow_artifact_replacement=allow_artifact_replacement,
    )[0]


def record_transition_chain(
    *,
    workpad: Path,
    project_id: str,
    gig_id: str,
    first: JournalTransition,
    continuation: JournalContinuation,
    lock_timeout_seconds: float = LOCK_TIMEOUT_SECONDS,
    observer: JournalObserver | None = None,
    preflight: Callable[[], None] | None = None,
) -> tuple[JournalEntry, JournalEntry]:
    """Write two ordered transitions under one G06 writer lock.

    The continuation receives the sealed first commit, so it can construct a
    second artifact that safely refers to that commit without self-reference.
    """

    entries = _record_chain(
        workpad=workpad,
        project_id=project_id,
        gig_id=gig_id,
        first=first,
        continuation=continuation,
        lock_timeout_seconds=lock_timeout_seconds,
        observer=observer,
        allow_artifact_replacement=True,
        preflight=preflight,
    )
    assert len(entries) == 2
    return entries[0], entries[1]


def _record_chain(
    *,
    workpad: Path,
    project_id: str,
    gig_id: str,
    first: JournalTransition,
    continuation: JournalContinuation | None,
    lock_timeout_seconds: float,
    observer: JournalObserver | None,
    allow_artifact_replacement: bool,
    preflight: Callable[[], None] | None = None,
) -> tuple[JournalEntry, ...]:
    observer = observer or (lambda _step: None)
    _validate_ids(project_id, gig_id, first.handoff_id)
    _validate_transition(first.transition, first.body)
    first = JournalTransition(
        first.handoff_id,
        first.transition,
        first.body,
        _validate_artifacts(first.artifacts),
        first.front_matter,
    )
    root = _validate_workpad(workpad, project_id, gig_id)
    _require_mount_probes(root)
    with _writer_lock(root / ".git" / LOCK_FILENAME, lock_timeout_seconds):
        if preflight is not None:
            preflight()
        first_entry = _record_transition_locked(
            root, project_id, gig_id, first, observer, allow_artifact_replacement
        )
        if continuation is None:
            return (first_entry,)
        second = continuation(first_entry)
        if type(second) is not JournalTransition:
            raise JournalConflictError(
                "journal continuation must return a JournalTransition"
            )
        _validate_ids(project_id, gig_id, second.handoff_id)
        _validate_transition(second.transition, second.body)
        second = JournalTransition(
            second.handoff_id,
            second.transition,
            second.body,
            _validate_artifacts(second.artifacts),
            second.front_matter,
        )
        second_entry = _record_transition_locked(
            root, project_id, gig_id, second, observer, allow_artifact_replacement
        )
        return first_entry, second_entry


def _record_transition_locked(
    root: Path,
    project_id: str,
    gig_id: str,
    entry: JournalTransition,
    observer: JournalObserver,
    allow_artifact_replacement: bool,
) -> JournalEntry:
    mount = _mount_identity(root)
    head = _read_head(root)
    sequence, previous_handoff, previous_commit = _next_sequence(root, head)
    handoffs = root / "handoffs"
    handoffs.mkdir(mode=0o700, exist_ok=True)
    destination = handoffs / f"{sequence:012d}-{entry.transition.replace('_', '-')}.txt"
    if destination.exists() or destination.is_symlink():
        raise _interrupted_write("next handoff path is already present and uncommitted")
    # Every committed artifact must be addressable through the closed
    # publication metadata.  Older callers often supplied richer semantic
    # front matter but omitted these mechanical refs; fill them from the
    # exact bytes being committed so later pinned snapshots can authenticate
    # the whole Run tree without granting any new authority.
    front_matter = dict(entry.front_matter or {})
    if entry.artifacts and "artifact_refs" not in front_matter:
        front_matter["artifact_refs"] = [
            {
                "path": artifact.path,
                "content_sha256": digest_imported_bytes(artifact.content),
                "media_type": "application/octet-stream",
                "size_bytes": len(artifact.content),
            }
            for artifact in entry.artifacts
        ]
    document = _render_handoff(
        sequence,
        gig_id,
        entry.handoff_id,
        entry.transition,
        entry.body,
        previous_commit,
        front_matter=front_matter,
    )
    _preflight_artifact_destinations(
        root, entry.artifacts, allow_replacement=allow_artifact_replacement
    )
    transaction = _write_transaction_manifest(
        root, sequence, entry.handoff_id, entry.transition, document, entry.artifacts,
        allow_artifact_replacement=allow_artifact_replacement,
    )
    observer("after_transaction_prepare")
    _replace_artifacts(root, entry.artifacts, allow_replacement=allow_artifact_replacement)
    observer("after_artifact_replace")
    temporary = _write_atomic_temporary(handoffs, document)
    observer("before_replace")
    os.replace(temporary, destination)
    _fsync_directory(handoffs)
    observer("after_replace")
    _assert_mount_identity(root, mount)
    observer("before_commit")
    _commit_handoff(
        root,
        destination,
        sequence,
        entry.handoff_id,
        previous_handoff,
        entry.transition,
        artifact_paths=tuple(item.path for item in entry.artifacts),
    )
    _assert_mount_identity(root, mount)
    commit = _head_commit(root)
    observer("after_commit")
    if transaction is not None:
        transaction.unlink(missing_ok=True)
    return JournalEntry(sequence, entry.handoff_id, destination, commit)


def reconcile_journal(
    *,
    workpad: Path,
    project_id: str,
    gig_id: str,
    lock_timeout_seconds: float = LOCK_TIMEOUT_SECONDS,
) -> ReconciliationResult:
    """Explicitly reconcile one interrupted writer state; normal writes never scan."""

    _validate_ids(project_id, gig_id, None)
    try:
        root = _validate_workpad(workpad, project_id, gig_id)
    except JournalConflictError:
        # A prepared migration can already have installed its v2 marker, which
        # normal admission must reject until the handoff commits.  Recovery is
        # the sole narrow path that may inspect that prepared intent.
        root = _validate_recovery_migration_root(workpad, project_id, gig_id)
    _require_mount_probes(root)
    with _writer_lock(root / ".git" / LOCK_FILENAME, lock_timeout_seconds):
        handoffs = root / "handoffs"
        handoffs.mkdir(mode=0o700, exist_ok=True)
        # G06 writers create matching temporary handoffs only while holding this
        # same lock. Reconciliation therefore cannot unlink a live G06 writer's
        # file; deliberately different temporary names remain untouched.
        for temporary in handoffs.glob(".gigai-handoff-*.tmp"):
            temporary.unlink()
        head = _read_head(root)
        sequence, previous_handoff, _previous_commit = _next_sequence(root, head)
        transaction = _load_transaction_manifest(root, sequence)
        if transaction is not None:
            _restore_transaction(root, transaction)
            destination = (
                handoffs
                / f"{sequence:012d}-{transaction.transition.replace('_', '-')}.txt"
            )
            _commit_handoff(
                root,
                destination,
                sequence,
                transaction.handoff_id,
                previous_handoff,
                transaction.transition,
                artifact_paths=tuple(item.path for item in transaction.artifacts),
            )
            transaction.path.unlink(missing_ok=True)
            return ReconciliationResult(True, sequence, _head_commit(root))
        candidates = sorted(handoffs.glob(f"{sequence:012d}-*.txt"))
        if not candidates:
            return ReconciliationResult(False, None, _head_commit(root, required=False))
        if len(candidates) != 1:
            raise JournalReconciliationRequired(
                "journal recovery found ambiguous next handoffs"
            )
        path = candidates[0]
        metadata = _read_handoff(path)
        if metadata.get("sequence") != sequence or metadata.get("gig_id") != gig_id:
            raise JournalReconciliationRequired(
                "journal recovery found an invalid next handoff"
            )
        handoff_id = metadata.get("handoff_id")
        transition = metadata.get("transition")
        if not isinstance(handoff_id, str) or not isinstance(transition, str):
            raise JournalReconciliationRequired(
                "journal recovery handoff lacks canonical identity"
            )
        _commit_handoff(root, path, sequence, handoff_id, previous_handoff, transition)
        return ReconciliationResult(True, sequence, _head_commit(root))


@contextmanager
def _writer_lock(path: Path, timeout_seconds: float) -> Iterator[None]:
    if os.name != "posix":
        raise InterprocessLockUnavailable(
            "interprocess_lock_unavailable: POSIX flock is required"
        )
    if timeout_seconds < 0:
        raise InterprocessLockUnavailable(
            "interprocess_lock_unavailable: timeout must be non-negative"
        )
    import fcntl

    deadline = time.monotonic() + timeout_seconds
    with path.open("a+b") as stream:
        while True:
            try:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise InterprocessLockUnavailable(
                        "interprocess_lock_unavailable: writer lock timeout "
                        f"owner={_lock_owner(path)}"
                    ) from None
                # Do not turn a nearly expired contention wait into a busy spin.
                time.sleep(min(0.01, max(0.001, deadline - time.monotonic())))
        try:
            stream.seek(0)
            stream.truncate()
            stream.write(f"pid={os.getpid()}\n".encode("ascii"))
            stream.flush()
            os.fsync(stream.fileno())
            yield
        finally:
            stream.seek(0)
            stream.truncate()
            stream.flush()
            os.fsync(stream.fileno())
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _validate_ids(project_id: str, gig_id: str, handoff_id: str | None) -> None:
    try:
        validate_entity_id(project_id, expected_prefix=EntityPrefix.PROJECT)
        validate_entity_id(gig_id, expected_prefix=EntityPrefix.GIG)
        if handoff_id is not None:
            validate_entity_id(handoff_id, expected_prefix=EntityPrefix.HANDOFF)
    except Exception as exc:
        raise JournalConflictError(
            "journal caller supplied invalid canonical ownership IDs"
        ) from exc


def _lock_owner(path: Path) -> str:
    try:
        value = path.read_text(encoding="ascii").strip()
    except OSError:
        return "unknown"
    return value or "unknown"


_MOUNT_PROBE_CACHE_LOCK = threading.Lock()
# probe-cache: every journal writer acquisition used to spawn
# `python -m gigai.diagnostics --contend-lock` (~0.35s) to prove the
# workpad's interprocess advisory lock actually excludes, on every single
# records/profile/run operation -- a fixed structural cost paid over and
# over for a fact that does not change while the mount stays the same.
# Cache only a PASS, per process, keyed by the resolved root plus its
# (st_dev, st_ino): a remount or a replaced directory changes one of those
# and re-probes. A FAIL is never cached -- a failing probe must keep
# raising on every acquisition, since "the mount broke mid-session" is
# exactly the case this exists to catch. `gigai doctor` never consults this
# cache; it always calls `run_mount_probes` directly so an operator's
# diagnostic reflects the mount right now.
_mount_probe_cache: dict[tuple[str, int, int], bool] = {}


# 0110-033: what a read keeps inside ``workpad.committed_read_cache`` (and
# only there). Every entry is held with the workpad fingerprint it was read
# at. A journal write moves the head: an entry is then used again only when
# none of the commits since touched what it was read from
# (``workpad.read_still_holds``), and read again otherwise. Nothing is kept
# when the fingerprint moved while the read ran, or when the head cannot be
# read from the ``.git`` files.
#
# Bounded by bytes, least recently used out first: a run's sealed outputs are
# megabytes, and what is kept stays in memory. A read larger than the bound
# is not kept at all (it is made every time, as before).
_READ_CACHE_LOCK = threading.Lock()
_validated_workpads: dict[tuple[str, str, str], tuple[object, ...]] = {}
_SNAPSHOT_CACHE_MAX_BYTES = 192 * 1024 * 1024
_ARTIFACT_CACHE_MAX_BYTES = 64 * 1024 * 1024
_READ_CACHE_MAX_ENTRIES = 4096


class _KeptReads:
    """key -> (fingerprint, value), least recently used first, at most ``max_bytes`` of values."""

    def __init__(self, max_bytes: int) -> None:
        self.max_bytes = max_bytes
        self.bytes = 0
        self._entries: dict[tuple[object, ...], tuple[tuple[object, ...], object, int]] = {}

    def get(self, key: tuple[object, ...]) -> tuple[tuple[object, ...], object] | None:
        with _READ_CACHE_LOCK:
            entry = self._entries.pop(key, None)
            if entry is None:
                return None
            self._entries[key] = entry  # the most recently used is last
            return entry[0], entry[1]

    def put(self, key: tuple[object, ...], fingerprint: tuple[object, ...], value: object, size: int) -> None:
        with _READ_CACHE_LOCK:
            old = self._entries.pop(key, None)
            if old is not None:
                self.bytes -= old[2]
            if size > self.max_bytes:
                return
            self._entries[key] = (fingerprint, value, size)
            self.bytes += size
            while self.bytes > self.max_bytes or len(self._entries) > _READ_CACHE_MAX_ENTRIES:
                _first, dropped = next(iter(self._entries.items()))
                del self._entries[_first]
                self.bytes -= dropped[2]

    def clear(self) -> None:
        with _READ_CACHE_LOCK:
            self._entries.clear()
            self.bytes = 0

    def __len__(self) -> int:
        return len(self._entries)

    def __eq__(self, other: object) -> bool:  # ``cache == {}`` reads as "nothing kept"
        return self._entries == other


_snapshot_cache = _KeptReads(_SNAPSHOT_CACHE_MAX_BYTES)
_artifact_cache = _KeptReads(_ARTIFACT_CACHE_MAX_BYTES)


def _mount_probe_cache_key(root: Path) -> tuple[str, int, int] | None:
    """Identity of the mount to cache a PASS against, or ``None`` if it

    cannot be established (the probe then always runs, uncached).
    """

    try:
        stat = root.stat()
    except OSError:
        return None
    return (os.fspath(root), stat.st_dev, stat.st_ino)


def _require_mount_probes(root: Path) -> None:
    cache_key = _mount_probe_cache_key(root)
    if cache_key is None:
        _run_and_raise_on_failure(root)
        return
    with _MOUNT_PROBE_CACHE_LOCK:
        if _mount_probe_cache.get(cache_key):
            return
        # Hold the lock across the probe itself (it is a subprocess-bound
        # call, not a hot path once warm) so two threads racing on the same
        # mount's first acquisition probe at most once for a PASS, never
        # concurrently.
        _run_and_raise_on_failure(root)
        _mount_probe_cache[cache_key] = True


def _run_and_raise_on_failure(root: Path) -> None:
    failed = [check.id for check in run_mount_probes(root) if check.status != "PASS"]
    if failed:
        raise InterprocessLockUnavailable(
            "interprocess_lock_unavailable: configured workpad mount probe failed "
            + ",".join(failed)
        )


def _validate_transition(transition: str, body: str) -> None:
    if transition not in TRANSITIONS or type(body) is not str or not body.strip():
        raise JournalConflictError("journal transition or body is invalid")


def _validate_workpad(workpad: Path, project_id: str, gig_id: str) -> Path:
    root = workpad.resolve(strict=True)
    if root != workpad or root.is_symlink() or not root.is_dir():
        raise JournalConflictError("journal workpad is unavailable or redirected")
    # 0110-033: inside a read (``workpad.committed_read_cache``), a workpad
    # that passed these checks at this exact fingerprint is not asked again;
    # readers arriving together ask once.
    cache_key = (os.fspath(root), project_id, gig_id)
    checked_at = workpad_fingerprint(root) if committed_read_cache_active() else None
    if checked_at is None:
        _check_workpad(root, project_id, gig_id)
        return root
    with _read_cache_key_lock(("workpad", *cache_key)):
        with _READ_CACHE_LOCK:
            passed_at = _validated_workpads.get(cache_key)
        if (passed_at is None or not read_still_holds(root, passed_at, checked_at, layout_paths_touched)) and not (
            # 0110-036: ``workpad``'s repository check asks git for everything
            # these checks ask (and more); passed at this fingerprint, it is
            # not asked a second time (10 subprocesses a first read).
            repository_check_holds(root, project_id, gig_id, checked_at)
        ):
            _check_workpad(root, project_id, gig_id)
            if workpad_fingerprint(root) != checked_at:
                return root  # it moved while it was checked: this pass is not kept
        with _READ_CACHE_LOCK:
            _validated_workpads[cache_key] = checked_at
    return root


def _check_workpad(root: Path, project_id: str, gig_id: str) -> None:
    """The checks of :func:`_validate_workpad`, asked of git every time."""

    expected = {
        "user.name": WORKPAD_GIT_USER_NAME,
        "user.email": WORKPAD_GIT_USER_EMAIL,
        "gigai.project-id": project_id,
        "gigai.gig-id": gig_id,
    }
    try:
        layout_version = workpad_layout_version(root, project_id=project_id, gig_id=gig_id)
    except Exception as exc:
        raise JournalConflictError("journal workpad layout is invalid") from exc
    expected_ignore = WORKPAD_V2_GITIGNORE if layout_version == 2 else WORKPAD_GITIGNORE
    if (root / ".gitignore").read_bytes() != expected_ignore:
        raise JournalConflictError("journal workpad ignore rules differ from declared layout")
    # 0110-11 STORE2: one git process when it proves all five answers below
    # (``workpad.ownership_config_proven``); the five questions themselves,
    # and every refusal, whenever it does not.
    if ownership_config_proven(root, project_id, gig_id):
        return
    for key, value in expected.items():
        observed = _git(root, "config", "--local", "--get", key, check=False)
        if observed.returncode != 0 or observed.stdout.rstrip("\n") != value:
            raise JournalConflictError("journal workpad ownership marker mismatches")
    if _git(root, "remote").stdout.strip():
        raise JournalConflictError("journal workpad has a remote")


def _validate_recovery_migration_root(workpad: Path, project_id: str, gig_id: str) -> Path:
    root = workpad.resolve(strict=True)
    if root != workpad or root.is_symlink() or not root.is_dir():
        raise JournalReconciliationRequired("journal recovery workpad is unavailable")
    expected = {
        "user.name": WORKPAD_GIT_USER_NAME,
        "user.email": WORKPAD_GIT_USER_EMAIL,
        "gigai.project-id": project_id,
        "gigai.gig-id": gig_id,
    }
    for key, value in expected.items():
        observed = _git(root, "config", "--local", "--get", key, check=False)
        if observed.returncode != 0 or observed.stdout.rstrip("\n") != value:
            raise JournalReconciliationRequired("journal recovery ownership marker mismatches")
    if _git(root, "remote").stdout.strip():
        raise JournalReconciliationRequired("journal recovery workpad has a remote")
    head = _read_head(root)
    sequence, _previous, _commit = _next_sequence(root, head)
    transaction = _load_transaction_manifest(root, sequence)
    if transaction is None or transaction.transition != "workpad_layout_migrated":
        raise JournalReconciliationRequired("journal layout state is not recoverable")
    marker = next((item for item in transaction.artifacts if item.path == WORKPAD_LAYOUT_PATH), None)
    ignore = next((item for item in transaction.artifacts if item.path == ".gitignore"), None)
    if marker is None or ignore is None or ignore.content != WORKPAD_V2_GITIGNORE:
        raise JournalReconciliationRequired("journal migration artifacts are invalid")
    try:
        payload = parse_json_bytes(marker.content)
    except ValueError as exc:
        raise JournalReconciliationRequired("journal migration marker is invalid") from exc
    if not isinstance(payload, dict) or payload != {
        "schema_version": "2.0",
        "layout_version": 2,
        "project_id": project_id,
        "gig_id": gig_id,
        "ignore_sha256": digest_imported_bytes(WORKPAD_V2_GITIGNORE),
    }:
        raise JournalReconciliationRequired("journal migration marker identity differs")
    return root


def _read_head(root: Path) -> str | None:
    result = _git(root, "rev-parse", "--verify", "HEAD", check=False)
    if result.returncode != 0:
        return None
    return result.stdout.strip()


def _head_commit(root: Path, *, required: bool = True) -> str | None:
    value = _read_head(root)
    if value is None and required:
        raise JournalUnbornError("journal head is unexpectedly unborn")
    return value


def _next_sequence(root: Path, head: str | None) -> tuple[int, str | None, str | None]:
    if head is None:
        return 1, None, None
    message = _git(root, "show", "--format=%B", "--no-patch", "HEAD").stdout
    trailers = _trailers(message)
    sequence_value = trailers.get(SEQUENCE_TRAILER)
    handoff_id = trailers.get(HANDOFF_TRAILER)
    if (
        sequence_value is None
        or handoff_id is None
        or not sequence_value.isdigit()
        or len(sequence_value) != 12
    ):
        raise JournalReconciliationRequired("journal head lacks valid handoff trailers")
    sequence = int(sequence_value)
    try:
        validate_entity_id(handoff_id, expected_prefix=EntityPrefix.HANDOFF)
    except Exception as exc:
        raise JournalReconciliationRequired(
            "journal head has an invalid handoff trailer"
        ) from exc
    path = _git(root, "show", "--format=", "--name-only", "HEAD").stdout
    if not any(
        name.startswith(f"handoffs/{sequence_value}-") for name in path.splitlines()
    ):
        raise JournalReconciliationRequired(
            "journal head does not commit its named handoff"
        )
    return sequence + 1, handoff_id, head


def _trailers(message: str) -> dict[str, str]:
    """Read GigAI ownership trailers only from Git's final trailer paragraph."""

    stripped = message.rstrip("\n")
    if "\n\n" not in stripped:
        return {}
    paragraph = stripped.rsplit("\n\n", 1)[1]
    result: dict[str, str] = {}
    for line in paragraph.splitlines():
        if ": " not in line:
            return {}
        key, value = line.split(": ", 1)
        if key in {SEQUENCE_TRAILER, HANDOFF_TRAILER}:
            if key in result:
                raise JournalReconciliationRequired(
                    f"journal head has duplicate {key} trailers"
                )
            result[key] = value
    return result


def _render_handoff(
    sequence: int,
    gig_id: str,
    handoff_id: str,
    transition: str,
    body: str,
    previous_commit: str | None,
    *,
    front_matter: dict[str, object] | None = None,
) -> bytes:
    normalized_body = body.rstrip("\n") + "\n"
    metadata: dict[str, object] = {
        "schema_version": "1.0",
        "handoff_id": handoff_id,
        "sequence": sequence,
        "gig_id": gig_id,
        "gig_version": None,
        "goal_id": None,
        "goal_version": None,
        "run_id": None,
        "transition": transition,
        "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "actor": {"kind": "gigai", "id": "journal", "model_target": None},
        "parent_handoff_ids": [],
        "previous_journal_commit": previous_commit,
        "goal_graph_sha256": None,
        "source_manifest_sha256": None,
        "outcome": None,
        "evidence": [],
        "usage": {
            "input_tokens": None,
            "output_tokens": None,
            "total_tokens": None,
            "cost": None,
            "currency": None,
            "cost_status": "not_applicable",
        },
        "body_sha256": digest_owned_text(normalized_body),
    }
    if front_matter is not None:
        metadata.update(front_matter)
        metadata["body_sha256"] = digest_owned_text(normalized_body)
    return render_json_front_matter(metadata, normalized_body)


@dataclass(frozen=True)
class _JournalTransaction:
    path: Path
    sequence: int
    handoff_id: str
    transition: str
    handoff: bytes
    artifacts: tuple[JournalArtifact, ...]
    allow_artifact_replacement: bool


def _validate_artifacts(
    artifacts: tuple[JournalArtifact, ...],
) -> tuple[JournalArtifact, ...]:
    if type(artifacts) is not tuple:
        raise JournalConflictError("journal artifacts must be an immutable tuple")
    paths: set[str] = set()
    validated: list[JournalArtifact] = []
    for artifact in artifacts:
        if type(artifact) is not JournalArtifact:
            raise JournalConflictError("journal artifact has an invalid type")
        path = Path(artifact.path)
        if (
            not artifact.path
            or path.is_absolute()
            or "\\" in artifact.path
            or ".." in path.parts
            or path.name in {"", ".", ".."}
            or artifact.path in paths
            or type(artifact.content) is not bytes
        ):
            raise JournalConflictError("journal artifact path or bytes are invalid")
        paths.add(artifact.path)
        validated.append(artifact)
    return tuple(sorted(validated, key=lambda item: item.path))


def _transaction_path(root: Path, sequence: int) -> Path:
    return root / TRANSACTION_DIRECTORY / f"{TRANSACTION_PREFIX}{sequence:012d}.json"


def _write_transaction_manifest(
    root: Path,
    sequence: int,
    handoff_id: str,
    transition: str,
    handoff: bytes,
    artifacts: tuple[JournalArtifact, ...],
    *,
    allow_artifact_replacement: bool,
) -> Path | None:
    if not artifacts:
        return None
    directory = root / TRANSACTION_DIRECTORY
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink() or not directory.is_dir():
        raise JournalConflictError("journal transaction directory is invalid")
    path = _transaction_path(root, sequence)
    if path.exists() or path.is_symlink():
        raise _interrupted_write("journal transaction state already exists")
    payload = {
        "schema_version": "1.0",
        "sequence": sequence,
        "handoff_id": handoff_id,
        "transition": transition,
        "handoff_base64": base64.b64encode(handoff).decode("ascii"),
        "artifacts": [
            {
                "path": item.path,
                "content_base64": base64.b64encode(item.content).decode("ascii"),
                "content_sha256": digest_imported_bytes(item.content),
            }
            for item in artifacts
        ],
        "allow_artifact_replacement": allow_artifact_replacement,
    }
    _write_atomic_bytes(
        path, canonical_json_bytes(payload), prefix=".gigai-transaction-"
    )
    return path


def _load_transaction_manifest(root: Path, sequence: int) -> _JournalTransaction | None:
    path = _transaction_path(root, sequence)
    if not path.exists() and not path.is_symlink():
        return None
    if path.is_symlink() or not path.is_file():
        raise JournalReconciliationRequired("journal transaction state is invalid")
    try:
        payload = parse_json_bytes(path.read_bytes())
        if not isinstance(payload, dict) or set(payload) not in ({
            "schema_version",
            "sequence",
            "handoff_id",
            "transition",
            "handoff_base64",
            "artifacts",
        }, {
            "schema_version",
            "sequence",
            "handoff_id",
            "transition",
            "handoff_base64",
            "artifacts",
            "allow_artifact_replacement",
        }):
            raise ValueError
        if payload["schema_version"] != "1.0" or payload["sequence"] != sequence:
            raise ValueError
        handoff_id = payload["handoff_id"]
        transition = payload["transition"]
        if not isinstance(handoff_id, str) or not isinstance(transition, str):
            raise ValueError
        _validate_ids(
            "project_00000000-0000-4000-8000-000000000000",
            "gig_00000000-0000-4000-8000-000000000000",
            handoff_id,
        )
        _validate_transition(transition, "transaction recovery")
        handoff = base64.b64decode(payload["handoff_base64"], validate=True)
        artifact_payloads = payload["artifacts"]
        allow_artifact_replacement = payload.get("allow_artifact_replacement", True)
        if type(allow_artifact_replacement) is not bool:
            raise ValueError
        if not isinstance(artifact_payloads, list):
            raise ValueError
        artifacts: list[JournalArtifact] = []
        for item in artifact_payloads:
            if not isinstance(item, dict) or set(item) != {
                "path",
                "content_base64",
                "content_sha256",
            }:
                raise ValueError
            content = base64.b64decode(item["content_base64"], validate=True)
            if item["content_sha256"] != digest_imported_bytes(content):
                raise ValueError
            artifacts.append(JournalArtifact(item["path"], content))
        return _JournalTransaction(
            path=path,
            sequence=sequence,
            handoff_id=handoff_id,
            transition=transition,
            handoff=handoff,
            artifacts=_validate_artifacts(tuple(artifacts)),
            allow_artifact_replacement=allow_artifact_replacement,
        )
    except Exception as exc:
        raise JournalReconciliationRequired(
            "journal transaction state is corrupt"
        ) from exc


def _restore_transaction(root: Path, transaction: _JournalTransaction) -> None:
    # Layout migration is the only recovery that may replace one existing
    # policy file.  Every immutable record/snapshot/receipt remains no-clobber
    # even while recovering an interrupted transaction.
    if transaction.transition == "workpad_layout_migrated":
        policy = tuple(item for item in transaction.artifacts if item.path == ".gitignore")
        immutable = tuple(item for item in transaction.artifacts if item.path != ".gitignore")
        if len(policy) != 1:
            raise JournalReconciliationRequired("layout migration transaction lacks its ignore policy")
        _replace_artifacts(root, immutable, allow_replacement=False)
        _replace_artifacts(root, policy, allow_replacement=True)
    else:
        _replace_artifacts(
            root,
            transaction.artifacts,
            allow_replacement=transaction.allow_artifact_replacement,
        )
    handoffs = root / "handoffs"
    destination = (
        handoffs
        / f"{transaction.sequence:012d}-{transaction.transition.replace('_', '-')}.txt"
    )
    if destination.exists() or destination.is_symlink():
        if destination.is_symlink() or destination.read_bytes() != transaction.handoff:
            raise JournalReconciliationRequired(
                "journal recovery handoff conflicts with transaction"
            )
    else:
        _replace_one(
            root, destination.relative_to(root).as_posix(), transaction.handoff
        )


def _replace_artifacts(
    root: Path, artifacts: tuple[JournalArtifact, ...], *, allow_replacement: bool
) -> None:
    for artifact in artifacts:
        destination = root / artifact.path
        if destination.exists() or destination.is_symlink():
            if destination.is_symlink() or destination.is_dir():
                raise JournalConflictError("journal artifact destination is invalid")
            if not allow_replacement:
                if destination.read_bytes() != artifact.content:
                    raise JournalReconciliationRequired(
                        "journal artifact bytes conflict with transaction"
                    )
                continue
        _replace_one(root, artifact.path, artifact.content)


def _preflight_artifact_destinations(
    root: Path, artifacts: tuple[JournalArtifact, ...], *, allow_replacement: bool
) -> None:
    """Refuse immutable collisions before creating recoverable transaction state."""

    for artifact in artifacts:
        destination = root / artifact.path
        parent = destination.parent
        if not parent.is_relative_to(root):
            raise JournalConflictError("journal artifact path escaped its workpad")
        current = root
        for part in parent.relative_to(root).parts:
            current = current / part
            if current.is_symlink():
                raise JournalConflictError("journal artifact parent is redirected")
        if destination.is_symlink() or destination.is_dir():
            raise JournalConflictError("journal artifact destination is invalid")
        if not allow_replacement and destination.exists():
            raise JournalConflictError("journal immutable artifact already exists")


def _replace_one(root: Path, relative: str, data: bytes) -> None:
    path = root / relative
    parent = path.parent
    if not parent.is_relative_to(root):
        raise JournalConflictError("journal artifact path escaped its workpad")
    current = root
    for part in parent.relative_to(root).parts:
        current = current / part
        if current.is_symlink():
            raise JournalConflictError("journal artifact parent is redirected")
        current.mkdir(mode=0o700, exist_ok=True)
    if path.is_symlink() or path.is_dir():
        raise JournalConflictError("journal artifact destination is invalid")
    _write_atomic_bytes(path, data, prefix=".gigai-artifact-")


def _write_atomic_temporary(directory: Path, data: bytes) -> Path:
    return _write_temporary(directory, data, prefix=".gigai-handoff-")


def _write_atomic_bytes(destination: Path, data: bytes, *, prefix: str) -> None:
    temporary = _write_temporary(destination.parent, data, prefix=prefix)
    try:
        os.replace(temporary, destination)
        _fsync_directory(destination.parent)
    finally:
        temporary.unlink(missing_ok=True)


def _write_temporary(directory: Path, data: bytes, *, prefix: str) -> Path:
    descriptor, name = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=directory)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    return temporary


#: How many paths one ``git add`` names (see ``_commit_handoff``).
_GIT_ADD_BATCH = 1000


def _commit_handoff(
    root: Path,
    path: Path,
    sequence: int,
    handoff_id: str,
    previous_handoff: str | None,
    transition: str,
    *,
    artifact_paths: tuple[str, ...] = (),
) -> None:
    # 0.1.11.8: one ``git add`` per 1,000 paths. A commit that seeds the shipped catalog names every watchlist
    # entry (21,034 records in rev4), and one command line with all of them is longer than the OS allows
    # (macOS: ``OSError: Argument list too long``). The commit itself stays one.
    paths = (".gitignore", os.fspath(path.relative_to(root)), *artifact_paths)
    for start in range(0, len(paths), _GIT_ADD_BATCH):
        _git(root, "add", "--", *paths[start : start + _GIT_ADD_BATCH])
    message = f"journal: {transition.replace('_', ' ')}\n\n{SEQUENCE_TRAILER}: {sequence:012d}\n{HANDOFF_TRAILER}: {handoff_id}"
    if previous_handoff is not None:
        message += f"\nGigAI-Previous-Handoff: {previous_handoff}"
    _git(root, "commit", "--quiet", "-m", message)


def _read_handoff(path: Path) -> dict[str, object]:
    from .canonical_ids import parse_json_front_matter

    metadata, _body = parse_json_front_matter(path.read_bytes())
    return metadata


@dataclass(frozen=True)
class _CommitFiles:
    """The paths one publishing commit touched, indexed once per commit.

    ``_validate_committed_artifact`` asks two things of a commit's file
    list: "is ``checked`` in it?" and "does it name exactly one handoff?".
    Answering both from a list was O(files) per artifact, so a snapshot of
    N records published by one commit (a watchlist seed) paid O(N^2) --
    see ``_capture_committed_snapshot``. Built once per distinct commit
    and shared by every artifact that commit published.
    """

    names: frozenset[str]
    handoffs: tuple[str, ...]

    @classmethod
    def from_names(cls, names: Iterable[str]) -> "_CommitFiles":
        listed = tuple(names)
        return cls(
            frozenset(listed),
            tuple(name for name in listed if name.startswith("handoffs/") and name.endswith(".txt")),
        )


class _HandoffIndex:
    """One handoff document, parsed at most once, with its ``artifact_refs``

    indexed by path. ``parsed()`` is lazy on purpose: it runs only when
    ``_validate_committed_artifact`` reaches its front-matter step, so an
    artifact whose earlier checks fail (multiple publishers, incomplete
    publication) still raises that earlier error, exactly as it did when
    every artifact re-parsed the handoff itself. A parse failure is
    remembered and re-raised the same way on every later ``parsed()``.

    The by-path index holds, for each path, the same ``[item ...]`` list
    the former per-artifact scan ``[item for item in refs if
    isinstance(item, dict) and item.get("path") == checked]`` produced
    (``checked`` is always a ``str``; a ref whose ``path`` is not a ``str``
    can never equal it, and is left out of the index for the same reason).
    ``None`` in place of the index means ``artifact_refs`` was not a list.
    """

    __slots__ = ("_document", "_result")

    def __init__(self, document: bytes) -> None:
        self._document = document
        self._result: (
            tuple[dict[str, object], dict[str, list[dict[str, object]]] | None] | ValueError | None
        ) = None

    def parsed(self) -> tuple[dict[str, object], dict[str, list[dict[str, object]]] | None]:
        if self._result is None:
            try:
                metadata, _body = parse_json_front_matter(self._document)
            except ValueError as exc:
                self._result = exc
            else:
                refs = metadata.get("artifact_refs")
                by_path: dict[str, list[dict[str, object]]] | None = None
                if isinstance(refs, list):
                    by_path = {}
                    for item in refs:
                        if isinstance(item, dict):
                            key = item.get("path")
                            if isinstance(key, str):
                                by_path.setdefault(key, []).append(item)
                self._result = (metadata, by_path)
        if isinstance(self._result, ValueError):
            raise JournalConflictError("journal artifact publication is invalid") from self._result
        return self._result


def _validate_committed_artifact(
    *,
    path: str,
    checked: str,
    gig_id: str,
    candidates: list[str],
    commit: str,
    files: _CommitFiles,
    handoff: _HandoffIndex,
    data: bytes,
    allow_replaced_run_details: bool,
    allow_replaced_manifests: bool,
) -> None:
    """The exact publication/authenticity checks ``read_committed_artifact``

    applies to one already-fetched artifact -- pulled out so a batched,
    multi-artifact caller (``_capture_committed_snapshot``) can reuse the
    identical logic against git data it fetched in bulk, instead of each
    caller re-deriving its own copy. No git I/O happens in here.

    ``files`` and ``handoff`` are the publishing commit's file list and its
    handoff document, pre-indexed (``_CommitFiles`` / ``_HandoffIndex``) so
    a caller checking many artifacts published by one commit builds each
    once and shares it; every check below is then O(1) in the number of
    sibling artifacts. The checks themselves, their order and their error
    messages are unchanged.
    """

    # Immutable records have one publisher.  More than one means a legacy or
    # malicious replacement and is not an authority source.
    # Run details are deliberately mutable scheduler state: each goal
    # transition publishes a replacement at the same stable path.  A pinned
    # snapshot may read the newest authenticated replacement, while all
    # immutable records continue to require exactly one publisher.
    mutable_run_details = allow_replaced_run_details and path.startswith("runs/") and path.endswith("/run-details.json")
    mutable_manifest = allow_replaced_manifests and bool(_MUTABLE_CAPABILITY_MANIFEST.fullmatch(path))
    if len(candidates) != 1 and not (mutable_run_details or mutable_manifest):
        raise JournalConflictError("journal immutable artifact has multiple publishers")
    if len(files.handoffs) != 1 or checked not in files.names:
        raise JournalConflictError("journal artifact publication is incomplete")
    metadata, refs_by_path = handoff.parsed()
    if metadata.get("gig_id") != gig_id:
        raise JournalConflictError("journal artifact belongs to another Gig")
    if refs_by_path is None:
        raise JournalConflictError("journal artifact lacks authenticated references")
    matches = refs_by_path.get(checked, ())
    if len(matches) != 1:
        raise JournalConflictError("journal artifact reference is ambiguous")
    reference = matches[0]
    if reference.get("content_sha256") != digest_imported_bytes(data) or reference.get("size_bytes") != len(data):
        raise JournalConflictError("journal artifact digest differs from publication")
    if mutable_manifest:
        # Only reviewed, versioned capability manifests use replacement
        # semantics.  Active pointers, graph sets, proposals and arbitrary
        # nested manifests retain immutable exactly-one-publisher behavior.
        # Initial materialization has one publisher and remains immutable in
        # practice.  Replacement is the only case that requires the review
        # transition; accepting its normal bootstrap transition keeps the
        # existing capability provisioning path intact.
        if len(candidates) != 1 and metadata.get("transition") != "capability_review_decided":
            raise JournalConflictError("mutable capability manifest has an invalid publishing transition")
        try:
            manifest = parse_json_bytes(data)
            from .validators import validate_serialized_contract
            valid = validate_serialized_contract("capability-manifest.schema.json", data).valid
        except Exception as exc:
            raise JournalConflictError("mutable capability manifest is invalid") from exc
        if not valid or not isinstance(manifest, dict) or manifest.get("manifest_id") != Path(path).stem or manifest.get("gig_id") != gig_id:
            raise JournalConflictError("mutable capability manifest owner or schema is invalid")


def read_committed_artifact(
    *, workpad: Path, project_id: str, gig_id: str, path: str, head: str | None = None,
    allow_replaced_run_details: bool = False,
    allow_replaced_manifests: bool = False,
) -> tuple[bytes, str]:
    """Return an exact immutable artifact only when its publication is proven.

    A schema-valid file in the working tree is deliberately insufficient: the
    path must have been added by a journal commit and be listed, with its exact
    bytes, in that commit's handoff metadata.  Callers must not follow paths
    from the record itself before this check succeeds.

    0110-033: inside ``workpad.committed_read_cache`` a proven artifact is
    kept while the workpad's fingerprint is unchanged and no later commit
    touched its path; a refusal is never kept.
    """

    def read(pinned: str | None) -> tuple[bytes, str]:
        return _read_committed_artifact(
            workpad=workpad, project_id=project_id, gig_id=gig_id, path=path, head=pinned,
            allow_replaced_run_details=allow_replaced_run_details,
            allow_replaced_manifests=allow_replaced_manifests,
        )

    before = workpad_fingerprint(workpad) if committed_read_cache_active() else None
    if before is None:
        return read(head)
    key = ("artifact", os.fspath(workpad), project_id, gig_id, path, head, allow_replaced_run_details, allow_replaced_manifests)
    with _read_cache_key_lock(key):
        held = _artifact_cache.get(key)
        if held is not None:
            # A caller's own pinned head does not move with the journal's: only the workpad must be the same.
            holds = held[0][1:] == before[1:] if head is not None else read_still_holds(
                workpad, held[0], before, lambda touched: path in touched
            )
            if holds:
                kept: tuple[bytes, str] = held[1]  # type: ignore[assignment]
                _artifact_cache.put(key, before, kept, len(kept[0]))
                return kept
        # Pinned to the head the fingerprint names, so what is kept is that head's.
        data, commit = read(head or str(before[0]))
        if workpad_fingerprint(workpad) == before:
            _artifact_cache.put(key, before, (data, commit), len(data))
        return data, commit


def _read_committed_artifact(
    *, workpad: Path, project_id: str, gig_id: str, path: str, head: str | None = None,
    allow_replaced_run_details: bool = False,
    allow_replaced_manifests: bool = False,
) -> tuple[bytes, str]:
    """:func:`read_committed_artifact`, read from git every time."""

    _validate_ids(project_id, gig_id, None)
    checked = _validate_artifacts((JournalArtifact(path, b""),))[0].path
    root = _validate_workpad(workpad, project_id, gig_id)
    pinned_head = head or _head_commit(root)
    commits = _git(root, "log", "--format=%H", pinned_head, "--", checked, check=False)
    candidates = [line for line in commits.stdout.splitlines() if line]
    if not candidates:
        raise JournalArtifactMissingError("journal artifact is not committed")
    # Same early exit as before extracting _validate_committed_artifact: a
    # multi-publisher conflict (the common tamper/legacy case) is rejected
    # before any further git I/O, not just before the final return.
    mutable_run_details = allow_replaced_run_details and path.startswith("runs/") and path.endswith("/run-details.json")
    mutable_manifest = allow_replaced_manifests and bool(_MUTABLE_CAPABILITY_MANIFEST.fullmatch(path))
    if len(candidates) != 1 and not (mutable_run_details or mutable_manifest):
        raise JournalConflictError("journal immutable artifact has multiple publishers")
    commit = candidates[0]
    # -z: without it, git C-quotes/octal-escapes any non-ASCII path byte in
    # --name-only output (e.g. "r\303\251sum\303\251..." for "résum...") --
    # uat-bug-008-r1's equivalence test caught this same gap in the new
    # batched code and traced it back to this pre-existing line, latent in
    # production today only because every real committed path is built from
    # a UUID (references/record path components are ASCII hex+hyphens), so
    # no real artifact path has ever hit it. `checked`/`path` below are
    # always the plain (unquoted) spelling, so without -z here `checked not
    # in names` would wrongly fail for a hypothetical non-ASCII path.
    files = _CommitFiles.from_names(
        name for name in _git(root, "show", "-z", "--format=", "--name-only", commit).stdout.split("\x00") if name
    )
    handoffs = files.handoffs
    try:
        handoff_bytes = _git_bytes(root, "show", f"{commit}:{handoffs[0]}") if len(handoffs) == 1 else b""
        data = _git_bytes(root, "show", f"{pinned_head}:{checked}")
    except JournalConflictError as exc:
        raise JournalConflictError("journal artifact publication is invalid") from exc
    _validate_committed_artifact(
        path=path, checked=checked, gig_id=gig_id, candidates=candidates, commit=commit,
        files=files, handoff=_HandoffIndex(handoff_bytes), data=data,
        allow_replaced_run_details=allow_replaced_run_details,
        allow_replaced_manifests=allow_replaced_manifests,
    )
    return data, commit


def _parse_z_name_only_log(stdout: str) -> dict[str, list[str]]:
    """Parse ``git log -z --format=%x01%H --name-only``'s output into

    ``path -> [commits]`` (newest first). ``-z`` is required, not optional:
    without it, git C-quotes any path with a non-ASCII byte (wraps it in
    ``"..."`` and octal-escapes each such byte -- e.g. ``r\\303\\251sum...``
    for ``résum...``), which would never match that same path's plain UTF-8
    spelling from ``git ls-tree -z --name-only`` (uat-bug-008-r1: caught by
    the equivalence test on a unicode path -- the batched snapshot raised
    ``JournalArtifactMissingError`` where the old per-path implementation
    correctly found the commit). The ``%x01`` marker (a byte that can't
    start a real path) disambiguates a commit-sha record from a filename
    record after splitting on ``\\0``, without guessing from a chunk's
    shape (a 40-hex-character filename would otherwise be misread as a
    sha) -- the first record after a sha is prefixed with ``\\n`` (git's
    blank subject-line separator before the name-only listing); later
    filenames in the same commit are not.
    """

    by_path: dict[str, list[str]] = {}
    current_commit: str | None = None
    for chunk in stdout.split("\x00"):
        if not chunk:
            continue
        if chunk[0] == "\x01":
            current_commit = chunk[1:]
            continue
        name = chunk[1:] if chunk[0] == "\n" else chunk
        if name and current_commit is not None:
            by_path.setdefault(name, []).append(current_commit)
    return by_path


def _batch_publishing_commits(
    root: Path, head: str, prefixes: tuple[str, ...]
) -> dict[str, list[str]]:
    """``path -> [commits that touched it]`` (newest first) for every path

    under ``prefixes`` reachable from ``head`` -- one ``git log`` walk of
    that slice of history, instead of a separate ``git log --format=%H
    <head> -- <path>`` per artifact (what ``read_committed_artifact`` does
    for a single path). Same commit set and order a per-path call would
    return for each of those paths; see the equivalence test in
    ``tests/behaviors/runtime_run_authority/test_journal_snapshot_equivalence.py``.
    """

    result = _git(
        root, "log", "-z", "--format=%x01%H", "--name-only", head, "--", *prefixes,
        check=False,
    )
    return _parse_z_name_only_log(result.stdout)


# --- 0110-044: the publishers of a snapshot's paths, kept at the journal head --
#
# ``_batch_publishing_commits`` (``git log --name-only <head> -- <prefixes>``)
# visits every journal commit for each snapshot: 200 to 300 ms at 3,000
# commits, two to four times a command. What it answers depends on nothing but
# the commits reachable from the head, so ``scratch/journal-publishers.sqlite``
# keeps it (``scratch/`` is ignored by git in both layouts and never
# transferred; deleting the file is always safe):
#
# * for each prefix a snapshot asked for, every change under it in the journal
#   up to the head the file was made at (its "base"), listed once
#   (``straight_history`` limited to the prefix: what one walk cost);
# * every change of every commit since the base, added by one listing of only
#   the new commits whenever the head has moved.
#
# A change is kept with what it did (added, modified, removed, ...) and the
# commit's place in the journal, so a selection is a range of one table. It is
# a cache, not a defence, and it answers only when all of this holds:
#
# * it is this schema's, this project's and this Gig's, and well formed;
# * the snapshot's head is its head, or one it descends from or leads to in a
#   straight line (one parent each: how the journal grows);
# * nothing under the selected prefixes was ever removed or changed type. The
#   walk pairs a removed file with an added one as a rename, and then lists it
#   differently depending on the paths it is limited to; with only additions
#   and modifications there is nothing to pair, and the walk lists exactly the
#   changed paths under the prefixes. The journal itself only ever adds or
#   replaces;
# * the prefixes are plain directory paths (nothing git reads as a pattern).
#
# A journal that is not a straight line from its first commit (a merge) is
# recorded as such for its head, so the walk is taken without listing again
# while the journal only grows from there. Everything a snapshot checks of a
# publisher (its file list, its handoff, the digests, the working bytes) is
# checked as before, and any refusal is the walk's (``_capture_committed_snapshot``).

PUBLISHERS_FILENAME = "journal-publishers.sqlite"
PUBLISHERS_SCHEMA = "journal-publishers/1"
_PUBLISHERS_META = frozenset({"schema", "project_id", "gig_id", "head", "commits", "base_head", "base", "usable"})
_PUBLISHERS_BUSY_SECONDS = 2.0
_PLAIN_PREFIX = re.compile(r"(?:(?!\.{1,2}/)[A-Za-z0-9._-]+/)+")
_History = tuple[tuple[str, tuple[tuple[str, str], ...]], ...]  # ``workpad.straight_history``'s


@dataclass(frozen=True)
class _KeptPublishers:
    head: str
    commits: int  # the head's place in the journal: 1 for the first commit
    base_head: str
    base: int
    usable: bool
    covered: frozenset[str]  # the selected prefixes whose changes up to the base are kept
    changes: dict[tuple[str, int], tuple[str, str]]  # (path, place) -> (commit, status), under the selected prefixes


def _is_commit_id(value: object) -> bool:
    return isinstance(value, str) and len(value) in (40, 64) and all(character in "0123456789abcdef" for character in value)


def _kept_publishing_commits(
    root: Path, project_id: str, gig_id: str, head: str, prefixes: tuple[str, ...]
) -> dict[str, list[str]] | None:
    """What :func:`_batch_publishing_commits` answers, from the kept publishers; ``None``: walk."""

    if not _is_commit_id(head) or not prefixes or not all(_PLAIN_PREFIX.fullmatch(prefix) for prefix in prefixes):
        return None
    # A prefix inside another one selects nothing more.
    selected = tuple(prefix for prefix in dict.fromkeys(prefixes) if not any(prefix != other and prefix.startswith(other) for other in prefixes))
    try:
        # Readers of one process arriving together list the journal once.
        with _read_cache_key_lock(("publishers", os.fspath(root))):
            return _publishers_at(root, project_id, gig_id, head, selected)
    except (sqlite3.Error, OSError, ValueError):
        return None


def _publishers_at(
    root: Path, project_id: str, gig_id: str, head: str, selected: tuple[str, ...]
) -> dict[str, list[str]] | None:
    kept = _read_publishers(root, project_id, gig_id, selected)
    if kept is not None:
        last: int | None = None  # the place of ``head`` in the journal, when the file can tell
        since: _History = ()
        if kept.head == head:
            last = kept.commits
        else:
            between = straight_history(root, kept.head, head)
            if between is not None:
                _extend_publishers(root, kept, head, between)
                last, since = kept.commits + len(between), between
            else:
                # Another process may have carried the file past the head this snapshot is pinned to.
                behind = straight_history(root, head, kept.head)
                if behind is not None:
                    last = kept.commits - len(behind)
        if last is not None:
            if not kept.usable:
                return None
            changes = dict(kept.changes)
            _add_changes(changes, since, kept.commits + 1, selected)
            uncovered = tuple(prefix for prefix in selected if prefix not in kept.covered)
            listed: _History | None = ()
            if uncovered:
                if last < kept.base:
                    return None
                listed = straight_history(root, None, kept.base_head, *uncovered)
                if listed is not None and len(listed) == kept.base:
                    _cover_publishers(root, kept, uncovered, listed)
                    _add_changes(changes, listed, 1, uncovered)
                else:
                    listed = None  # not the journal the file was made for
            if listed is not None:
                return _publishers_of(changes, last)
    # No file, one that cannot be used, or a journal that is not its head's: made anew, from one listing of the selection.
    if not _publishers_writable(root):
        return None
    whole = straight_history(root, None, head, *selected)
    _write_publishers(root, project_id, gig_id, head, selected, whole)
    if whole is None:
        return None
    changes = {}
    _add_changes(changes, whole, 1, selected)
    return _publishers_of(changes, len(whole))


def _add_changes(
    changes: dict[tuple[str, int], tuple[str, str]], history: _History, first_place: int, selected: tuple[str, ...]
) -> None:
    """Add the changes under ``selected`` of commits given newest first; the oldest one is at ``first_place``."""

    for place, (commit, changed) in enumerate(reversed(history), start=first_place):
        for status, name in changed:
            if any(name.startswith(prefix) for prefix in selected):
                changes[(name, place)] = (commit, status)


def _publishers_of(changes: dict[tuple[str, int], tuple[str, str]], last: int) -> dict[str, list[str]] | None:
    """``path -> [commits]`` newest first, of the changes up to place ``last``; ``None`` when one is not an addition or a modification."""

    found: dict[str, list[str]] = {}
    for (name, place), (commit, status) in sorted(changes.items(), key=lambda item: -item[0][1]):
        if place > last:
            continue
        if status not in ("A", "M"):
            return None
        found.setdefault(name, []).append(commit)
    return found


def _publishers_writable(root: Path) -> bool:
    """Whether the kept file can be written at all: a workpad where it cannot never pays for a listing."""

    path = scratch_cache_path(root, PUBLISHERS_FILENAME, create=True)
    if path is None:
        return False
    try:
        descriptor, staged = tempfile.mkstemp(prefix=f".{PUBLISHERS_FILENAME}.", dir=path.parent)
        os.close(descriptor)
        os.unlink(staged)
    except OSError:
        return False
    return True


def _open_publishers(path: Path, *, write: bool) -> sqlite3.Connection:
    # ``isolation_level=None``: every transaction is opened and closed here, by name.
    if write:
        return sqlite3.connect(path, timeout=_PUBLISHERS_BUSY_SECONDS, isolation_level=None)
    return sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=_PUBLISHERS_BUSY_SECONDS, isolation_level=None)


def _read_publishers(root: Path, project_id: str, gig_id: str, selected: tuple[str, ...]) -> _KeptPublishers | None:
    """What the file keeps for ``selected``; ``None``: no usable file."""

    path = scratch_cache_path(root, PUBLISHERS_FILENAME, create=False)
    if path is None:
        return None
    try:
        connection = _open_publishers(path, write=False)
    except sqlite3.Error:
        return None
    try:
        connection.execute("BEGIN")  # the head and the rows are of one moment
        meta = dict(connection.execute("SELECT key, value FROM meta").fetchall())
        if set(meta) != _PUBLISHERS_META or not all(isinstance(value, str) for value in meta.values()):
            return None
        if meta["schema"] != PUBLISHERS_SCHEMA or meta["project_id"] != project_id or meta["gig_id"] != gig_id:
            return None
        if not (_is_commit_id(meta["head"]) and _is_commit_id(meta["base_head"]) and meta["usable"] in ("0", "1")):
            return None
        if not (meta["commits"].isdigit() and meta["base"].isdigit()) or not 1 <= int(meta["base"]) <= int(meta["commits"]):
            return None
        commits = int(meta["commits"])
        kept_prefixes = [prefix for (prefix,) in connection.execute("SELECT prefix FROM covered")]
        if not all(isinstance(prefix, str) for prefix in kept_prefixes):
            return None
        covered = frozenset(prefix for prefix in selected if any(prefix.startswith(other) for other in kept_prefixes))
        changes: dict[tuple[str, int], tuple[str, str]] = {}
        if meta["usable"] == "1":
            for prefix in selected:
                # Every path under ``prefix``: "/" is followed by "0" in byte order.
                for name, place, commit, status in connection.execute(
                    "SELECT path, place, commit_id, status FROM changed WHERE path >= ? AND path < ?", (prefix, prefix[:-1] + "0")
                ):
                    if not isinstance(name, str) or type(place) is not int or not 1 <= place <= commits:
                        return None
                    if not _is_commit_id(commit) or not isinstance(status, str):
                        return None
                    changes[(name, place)] = (commit, status)
        return _KeptPublishers(meta["head"], commits, meta["base_head"], int(meta["base"]), meta["usable"] == "1", covered, changes)
    except sqlite3.Error:
        return None
    finally:
        connection.close()


def _change_rows(history: _History, first_place: int) -> Iterator[tuple[str, int, str, str]]:
    """``(path, place, commit, status)`` for commits given newest first; the oldest one is at ``first_place``."""

    for place, (commit, changed) in enumerate(reversed(history), start=first_place):
        for status, name in changed:
            yield name, place, commit, status


def _change_publishers(root: Path, expected: dict[str, str], statements: Callable[[sqlite3.Connection], None]) -> None:
    """Change the kept file in one transaction, only while it still says ``expected``; a failure changes nothing."""

    path = scratch_cache_path(root, PUBLISHERS_FILENAME, create=False)
    if path is None:
        return
    try:
        connection = _open_publishers(path, write=True)
    except sqlite3.Error:
        return
    try:
        connection.execute("BEGIN IMMEDIATE")
        now = dict(connection.execute("SELECT key, value FROM meta").fetchall())
        if any(now.get(key) != value for key, value in expected.items()):
            connection.execute("ROLLBACK")  # another process moved it
            return
        statements(connection)
        connection.execute("COMMIT")
    except sqlite3.Error:
        pass
    finally:
        connection.close()


def _extend_publishers(root: Path, kept: _KeptPublishers, head: str, between: _History) -> None:
    """Carry the kept file from its head to ``head``: every change of the commits between."""

    def statements(connection: sqlite3.Connection) -> None:
        if kept.usable:
            connection.executemany(
                "INSERT OR REPLACE INTO changed(path, place, commit_id, status) VALUES (?, ?, ?, ?)", _change_rows(between, kept.commits + 1)
            )
        connection.execute("UPDATE meta SET value = ? WHERE key = 'head'", (head,))
        connection.execute("UPDATE meta SET value = ? WHERE key = 'commits'", (str(kept.commits + len(between)),))

    _change_publishers(root, {"head": kept.head, "commits": str(kept.commits)}, statements)


def _cover_publishers(root: Path, kept: _KeptPublishers, prefixes: tuple[str, ...], listed: _History) -> None:
    """Keep the changes under ``prefixes`` up to the file's base."""

    def statements(connection: sqlite3.Connection) -> None:
        connection.executemany("INSERT OR REPLACE INTO changed(path, place, commit_id, status) VALUES (?, ?, ?, ?)", _change_rows(listed, 1))
        connection.executemany("INSERT OR IGNORE INTO covered(prefix) VALUES (?)", [(prefix,) for prefix in prefixes])

    _change_publishers(root, {"base_head": kept.base_head, "base": str(kept.base), "usable": "1"}, statements)


def _write_publishers(
    root: Path, project_id: str, gig_id: str, head: str, selected: tuple[str, ...], whole: _History | None
) -> None:
    """Write the kept file anew with ``head`` as its base (``whole`` ``None``: a journal that cannot be kept); a failure changes nothing."""

    path = scratch_cache_path(root, PUBLISHERS_FILENAME, create=True)
    if path is None:
        return
    commits = "1" if whole is None else str(len(whole))
    staged: str | None = None
    try:
        descriptor, staged = tempfile.mkstemp(prefix=f".{PUBLISHERS_FILENAME}.", dir=path.parent)
        os.close(descriptor)
        connection = _open_publishers(Path(staged), write=True)
        try:
            connection.execute("BEGIN")
            connection.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            connection.execute("CREATE TABLE covered (prefix TEXT PRIMARY KEY)")
            connection.execute(
                "CREATE TABLE changed (path TEXT NOT NULL, place INTEGER NOT NULL, commit_id TEXT NOT NULL, status TEXT NOT NULL, "
                "PRIMARY KEY (path, place)) WITHOUT ROWID"
            )
            connection.executemany(
                "INSERT INTO meta(key, value) VALUES (?, ?)",
                {
                    "schema": PUBLISHERS_SCHEMA, "project_id": project_id, "gig_id": gig_id,
                    "head": head, "commits": commits, "base_head": head, "base": commits,
                    "usable": "0" if whole is None else "1",
                }.items(),
            )
            if whole is not None:
                connection.executemany("INSERT INTO changed(path, place, commit_id, status) VALUES (?, ?, ?, ?)", _change_rows(whole, 1))
                connection.executemany("INSERT INTO covered(prefix) VALUES (?)", [(prefix,) for prefix in selected])
            connection.execute("COMMIT")
        finally:
            connection.close()
        os.replace(staged, path)
        staged = None
    except (sqlite3.Error, OSError):
        pass
    finally:
        if staged is not None:
            try:
                os.unlink(staged)
            except OSError:
                pass


def _batch_read_blobs(root: Path, refs: list[str]) -> dict[str, bytes]:
    """:func:`_batch_read_blob_objects` without the object ids."""

    return {ref: data for ref, (_object_id, data) in _batch_read_blob_objects(root, refs).items()}


def _batch_read_blob_objects(root: Path, refs: list[str]) -> dict[str, tuple[str, bytes]]:
    """``git cat-file --batch`` for every ``<ref>:<path>`` in ``refs`` at once,

    instead of one ``git show <ref>:<path>`` subprocess per blob. Missing
    objects surface as a ``JournalConflictError`` exactly like
    ``_git_bytes(root, "show", ref)`` would (via its non-zero exit), not
    silently -- ``git cat-file --batch`` reports those as a ``missing``
    line rather than exiting non-zero, so that line is checked explicitly.

    Each blob comes with the object id git names it by (0110-036: what a kept
    family files a proven artifact under).
    """

    if not refs:
        return {}
    executable = shutil.which("git")
    if executable is None:
        raise JournalConflictError("Git executable is unavailable")
    process = subprocess.run(
        [executable, "-C", os.fspath(root), "cat-file", "--batch"],
        input=("\n".join(refs) + "\n").encode("utf-8"),
        env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_OPTIONAL_LOCKS": "0"},
        capture_output=True, text=False, check=False, shell=False,
    )
    if process.returncode != 0:
        raise JournalConflictError("journal Git object lookup failed")
    stdout = process.stdout
    blobs: dict[str, tuple[str, bytes]] = {}
    offset = 0
    for ref in refs:
        header_end = stdout.index(b"\n", offset)
        header = stdout[offset:header_end].decode("utf-8", errors="strict")
        offset = header_end + 1
        if header.endswith(" missing"):
            raise JournalConflictError("journal Git object lookup failed")
        parts = header.split(" ")
        if len(parts) != 3:
            raise JournalConflictError("journal Git object lookup failed")
        size = int(parts[2])
        blobs[ref] = (parts[0], stdout[offset : offset + size])
        offset += size + 1  # the trailing newline after each blob's content
    return blobs


# Pre-split once: each RUN_LOCAL_ARTIFACT_EXCLUDES entry is a gitignore-
# style "/runs/*/progress/" line (leading "/" = anchored to the workpad
# root; trailing "/" = that directory and everything beneath it; "*" =
# exactly one path segment, gitignore semantics, never "**"/recursive).
# Stored here as its bare segment tuple (("runs", "*", "progress")) for
# `_is_run_local_artifact`'s own segment-wise match.
_RUN_LOCAL_ARTIFACT_PREFIX_PARTS: tuple[tuple[str, ...], ...] = tuple(
    tuple(line.strip("/").split("/")) for line in RUN_LOCAL_ARTIFACT_EXCLUDES
)


def _is_run_local_artifact(relative: str) -> bool:
    """True for a path under one of ``RUN_LOCAL_ARTIFACT_EXCLUDES``'s roots.

    These roots (``runs/*/raw/``, ``runs/*/progress/``, ``runs/*/logs/``)
    are additive, working-tree-only evidence a run writes directly to disk
    (e.g. ``progress.py``'s ``acquire.jsonl``/``assess.jsonl``) and never
    journals -- ``workpad.ensure_run_local_artifact_excludes`` already
    excludes them from git itself (``.git/info/exclude``) for exactly this
    reason. A committed-snapshot read (``_capture_committed_snapshot``) must
    tolerate their presence in the working tree rather than treating them as
    unexplained "extra" evidence: this is the one place that check is
    relaxed, and ONLY for a path strictly under one of these exact roots --
    a symlink anywhere under them, or any other stray file, is still
    rejected by the caller's existing checks (this function only ever
    answers "skip the committed-membership check for this path", never
    "skip every check").
    """

    parts = Path(relative).parts
    for prefix_parts in _RUN_LOCAL_ARTIFACT_PREFIX_PARTS:
        if len(parts) <= len(prefix_parts):  # strictly under the root, not the root itself
            continue
        if all(fnmatch.fnmatchcase(part, pattern) for part, pattern in zip(parts, prefix_parts)):
            return True
    return False


def _capture_committed_snapshot(
    root: Path,
    project_id: str,
    gig_id: str,
    prefixes: tuple[str, ...],
    history: dict[str, list[str]] | None = None,
) -> JournalSnapshot:
    """:func:`_capture_snapshot` with the publishers kept at the journal head (0110-044) when they can answer.

    A refusal met with the kept publishers is never returned: the capture is
    made again with the walk of the journal, and what that says stands.
    """

    kept_used: list[bool] = []
    try:
        return _capture_snapshot(root, project_id, gig_id, prefixes, history, kept_used)
    except JournalConflictError:
        if not kept_used:
            raise
    return _capture_snapshot(root, project_id, gig_id, prefixes, history, None)


def _capture_snapshot(
    root: Path,
    project_id: str,
    gig_id: str,
    prefixes: tuple[str, ...],
    history: dict[str, list[str]] | None,
    kept_used: list[bool] | None,
) -> JournalSnapshot:
    """Enumerate private authority from a pinned Git tree, never ``glob``.

    ``kept_used`` ``None``: the publishers are walked. A list: the kept ones
    are asked first, and the list is given an item when they answered.

    uat-bug-008: this used to call ``read_committed_artifact`` once per
    committed path, each doing 3-4 of its own ``git`` subprocess calls --
    O(commits x paths) subprocess spawns for a snapshot. ``root`` is
    already ``_validate_workpad``-validated by the writer lock this runs
    under (see ``JournalWriter.snapshot``'s docstring), so re-validating it
    per path was pure waste. This batches the same checks
    (``_validate_committed_artifact``) over data fetched in bulk: one
    ``git log`` walk for publishing commits, one ``git show --name-only``
    for the distinct candidate commits' file lists, one ``git cat-file
    --batch`` for every blob -- three subprocess calls total instead of
    ~4 per artifact.

    journal-snapshot-perf: the subprocess count was linear after uat-bug-008
    but the CPU work was not. Every artifact re-parsed its publishing
    commit's handoff (whose ``artifact_refs`` lists every sibling artifact)
    and re-scanned that commit's file list, so a snapshot of N records
    published together -- the Scout watchlist seed, ~10k records in one
    commit -- was O(N^2): ~4 s at 1,000 records, ~16 s at 2,000, ~6 min at
    10,370. Now each distinct commit's file list (``_CommitFiles``) and
    each distinct handoff (``_HandoffIndex``, keyed by its commit-pinned
    blob ref, i.e. immutable content) is indexed once per snapshot and
    shared by every artifact it published; the per-artifact checks are
    unchanged (same function, same order, same errors), see
    ``tests/behaviors/runtime_run_authority/test_journal_snapshot_scaling.py``.
    """

    if not prefixes or any(
        not prefix.endswith("/") or Path(prefix).is_absolute() or ".." in Path(prefix).parts
        for prefix in prefixes
    ):
        raise JournalConflictError("journal snapshot prefixes are invalid")
    head = _head_commit(root)
    assert head is not None
    # Full ``ls-tree`` records (``<mode> <type> <oid>\t<path>``), not just
    # ``--name-only``: the blob oid is what the bulk read below asks git
    # for. Asking ``git cat-file --batch`` for ``<head>:<path>`` instead
    # made git re-read and re-scan the containing tree for every path (a
    # 10k-entry ``records/scout-watchlist/`` tree, 10k times): measured
    # 1.6 s vs 0.24 s by oid at 4,000 blobs, and growing quadratically.
    # The bytes are identical either way -- the oid IS the tree entry
    # ``<head>:<path>`` resolves to.
    result = _git_bytes(root, "ls-tree", "-r", "-z", head, "--", *prefixes)
    blob_ref_by_path: dict[str, str] = {}
    for item in result.split(b"\0"):
        if not item:
            continue
        entry, _tab, raw_path = item.partition(b"\t")
        path = raw_path.decode("utf-8")
        fields = entry.decode("ascii", errors="strict").split(" ")
        if len(fields) != 3 or not _tab:
            raise JournalConflictError("journal snapshot tree listing is invalid")
        _mode, kind, oid = fields
        # A blob is read by oid; anything else (a gitlink) keeps the
        # ``<head>:<path>`` spelling so it fails exactly as it always did.
        blob_ref_by_path[path] = oid if kind == "blob" else f"{head}:{path}"
    all_paths = tuple(blob_ref_by_path)
    paths: list[str] = []
    for path in all_paths:
        if not any(path.startswith(prefix) for prefix in prefixes):
            raise JournalConflictError("journal snapshot escaped its requested family")
        # Top-level provisioning manifests are mutable indexes (for example
        # ``gig-proposal.json``) and are not needed by the journal-derived
        # Run/source readers.  Keep only approved Graph Set resources and the
        # fixed discovery validator bytes needed to redeem a posting; broad
        # software manifests would needlessly make every snapshot expensive.
        if path.startswith("manifests/") and (
            len(Path(path).parts) == 2
            or (
                path.startswith("manifests/software/")
                and "/compiled/" not in path
                and "/tools/cap_00000000-0000-4000-8000-000000000074/" not in path
            )
        ):
            continue
        paths.append(path)

    publishing_commits = None if kept_used is None else _kept_publishing_commits(root, project_id, gig_id, head, prefixes)
    if publishing_commits is None:
        publishing_commits = _batch_publishing_commits(root, head, prefixes)
    else:
        kept_used.append(True)  # type: ignore[union-attr]
    if history is not None:
        # 0110-036: every path under the prefixes that ever had a publisher,
        # for a caller that keeps the family (``read_committed_family``).
        history.clear()
        history.update(publishing_commits)
    checked_paths: dict[str, str] = {
        path: _validate_artifacts((JournalArtifact(path, b""),))[0].path for path in paths
    }
    candidates_by_path: dict[str, list[str]] = {}
    for path in paths:
        candidates = publishing_commits.get(checked_paths[path], [])
        if not candidates:
            raise JournalArtifactMissingError("journal artifact is not committed")
        candidates_by_path[path] = candidates

    distinct_commits = sorted({candidates[0] for candidates in candidates_by_path.values()})
    names_by_commit: dict[str, list[str]] = {commit: [] for commit in distinct_commits}
    if distinct_commits:
        # -z (see _parse_z_name_only_log): without it a non-ASCII filename
        # comes back C-quoted/octal-escaped and would never match the same
        # path's plain UTF-8 spelling used everywhere else in this function.
        names_result = _git(
            root, "show", "-z", "--format=%x01%H", "--name-only", *distinct_commits, check=False
        )
        path_to_commits = _parse_z_name_only_log(names_result.stdout)
        for path, commits in path_to_commits.items():
            for commit in commits:
                if commit in names_by_commit:
                    names_by_commit[commit].append(path)

    files_by_commit: dict[str, _CommitFiles] = {
        commit: _CommitFiles.from_names(names) for commit, names in names_by_commit.items()
    }
    empty_files = _CommitFiles.from_names(())
    handoff_refs: dict[str, str] = {}  # path -> "<commit>:<handoff>" ref, when resolvable
    for path in paths:
        commit = candidates_by_path[path][0]
        handoffs = files_by_commit.get(commit, empty_files).handoffs
        if len(handoffs) == 1:
            handoff_refs[path] = f"{commit}:{handoffs[0]}"

    blob_refs = sorted({blob_ref_by_path[path] for path in paths} | set(handoff_refs.values()))
    blobs = _batch_read_blobs(root, blob_refs)

    # One _HandoffIndex per distinct handoff blob: parsed lazily on first use
    # (so a per-artifact error that precedes the parse still wins), then
    # shared by every artifact that handoff published.
    handoff_index_by_ref: dict[str, _HandoffIndex] = {}
    missing_handoff = _HandoffIndex(b"")
    artifacts: dict[str, bytes] = {}
    for path in paths:
        commit = candidates_by_path[path][0]
        data = blobs.get(blob_ref_by_path[path], b"")
        ref = handoff_refs.get(path)
        if ref is None:
            handoff = missing_handoff
        else:
            handoff = handoff_index_by_ref.get(ref)
            if handoff is None:
                handoff = handoff_index_by_ref[ref] = _HandoffIndex(blobs.get(ref, b""))
        _validate_committed_artifact(
            path=path, checked=checked_paths[path], gig_id=gig_id,
            candidates=candidates_by_path[path], commit=commit,
            files=files_by_commit.get(commit, empty_files), handoff=handoff, data=data,
            allow_replaced_run_details=True,
            allow_replaced_manifests=True,
        )
        candidate = root / path
        current = root
        for component in Path(path).parts:
            current = current / component
            if current.is_symlink():
                raise JournalConflictError("journal working evidence is redirected")
        if not candidate.is_file() or candidate.read_bytes() != data:
            raise JournalConflictError("journal working evidence differs from committed bytes")
        artifacts[path] = data
    for prefix in prefixes:
        directory = root / prefix.rstrip("/")
        if not directory.exists():
            continue
        if directory.is_symlink() or not directory.is_dir():
            raise JournalConflictError("journal private evidence root is unavailable")
        for current, directories, files in os.walk(directory, followlinks=False):
            current_path = Path(current)
            if any((current_path / name).is_symlink() for name in directories):
                raise JournalConflictError("journal working evidence is redirected")
            for name in files:
                candidate = current_path / name
                relative = candidate.relative_to(root).as_posix()
                if relative.startswith("manifests/") and (
                    len(Path(relative).parts) == 2
                    or (
                        relative.startswith("manifests/software/")
                        and "/compiled/" not in relative
                        and "/tools/cap_00000000-0000-4000-8000-000000000074/" not in relative
                    )
                ):
                    continue
                if candidate.is_symlink():
                    raise JournalConflictError("journal working evidence is extra or redirected")
                if relative not in artifacts and not _is_run_local_artifact(relative):
                    raise _extra_working_evidence(root, head)
    return JournalSnapshot(head, artifacts)


def _snapshot_prefix_is_valid(prefix: object) -> bool:
    return (
        isinstance(prefix, str)
        and prefix.endswith("/")
        and not Path(prefix).is_absolute()
        and ".." not in Path(prefix).parts
    )


def _committed_child_prefixes(
    root: Path, head: str, child_prefixes: tuple[tuple[str, str], ...]
) -> tuple[str, ...]:
    """``<parent><child>/`` for each committed direct child directory of

    ``parent`` whose name fully matches ``pattern``, at the pinned ``head``.
    One non-recursive ``git ls-tree`` per parent: the cost is the number of
    direct children, never the number of files beneath them.
    """

    resolved: list[str] = []
    for item in child_prefixes:
        if (
            not isinstance(item, tuple)
            or len(item) != 2
            or not _snapshot_prefix_is_valid(item[0])
            or not isinstance(item[1], str)
        ):
            raise JournalConflictError("journal snapshot prefixes are invalid")
        parent, pattern = item
        try:
            compiled = re.compile(pattern)
        except re.error as exc:
            raise JournalConflictError("journal snapshot prefixes are invalid") from exc
        # The trailing "/" on the pathspec lists the directory's entries
        # instead of the directory itself; an absent parent lists nothing.
        listing = _git_bytes(root, "ls-tree", "-z", head, "--", parent)
        for record in listing.split(b"\0"):
            if not record:
                continue
            entry, tab, raw_path = record.partition(b"\t")
            fields = entry.decode("ascii", errors="strict").split(" ")
            if len(fields) != 3 or not tab:
                raise JournalConflictError("journal snapshot tree listing is invalid")
            path = raw_path.decode("utf-8")
            if fields[1] != "tree" or not path.startswith(parent):
                continue
            name = path[len(parent):]
            if "/" not in name and compiled.fullmatch(name):
                resolved.append(f"{parent}{name}/")
    return tuple(resolved)


def read_committed_snapshot(
    *,
    workpad: Path,
    project_id: str,
    gig_id: str,
    prefixes: tuple[str, ...] = (),
    child_prefixes: tuple[tuple[str, str], ...] = (),
    lock_timeout_seconds: float = LOCK_TIMEOUT_SECONDS,
) -> JournalSnapshot:
    """A read-only committed snapshot that does not take the writer lock.

    Same validation and the same ``_capture_committed_snapshot`` a
    :class:`JournalWriter` runs under the lock, so a returned snapshot is
    exactly what ``run_with_journal_writer(... writer.snapshot(prefixes))``
    returns at the same head. Readers no longer queue behind each other (or
    behind a writer) on the one exclusive lock.

    ``child_prefixes`` is for a family whose members are direct child
    directories of a shared parent: each ``(parent, pattern)`` adds
    ``<parent><child>/`` for every committed child directory whose name fully
    matches the regular expression ``pattern``, listed at the same head the
    snapshot is captured at. A caller that needs ``records/record_<uuid>/``
    names that family this way instead of snapshotting all of ``records/``.
    Nothing selected at all returns an empty snapshot at the current head.

    Why this is safe without the lock: every byte comes from Git objects at
    one pinned head, and the capture still requires the working tree under
    the requested prefixes to match that head exactly. A writer replaces
    working files BEFORE it commits, so a read that overlaps a transition
    touching these prefixes sees a differing or extra file and fails its
    capture; a head that moved between the listing and the capture fails the
    same way. Any such ``JournalConflictError`` is retried ONCE under the
    writer lock, where no transition can be in flight. A lock-free read
    therefore never returns a half-written transition, and every error a
    caller sees comes from a locked, authoritative read.

    It depends on one more thing: a committed Git object must not disappear
    while a reader that pinned its head is still reading it. That holds
    because every journal Git call that can write goes through ``_git``,
    which passes ``_GIT_NO_AUTO_MAINTENANCE`` (``maintenance.auto=false``,
    ``gc.auto=0``): no journal commit forks a background repack or prune.
    Removing those flags would make this read unsafe; see
    ``tests/behaviors/runtime_run_authority/test_journal_read_snapshot.py``.
    """

    _validate_ids(project_id, gig_id, None)
    if type(prefixes) is not tuple or type(child_prefixes) is not tuple:
        raise JournalConflictError("journal snapshot prefixes are invalid")
    if not all(_snapshot_prefix_is_valid(prefix) for prefix in prefixes) or not (
        prefixes or child_prefixes
    ):
        raise JournalConflictError("journal snapshot prefixes are invalid")
    # 0110-033: inside ``workpad.committed_read_cache`` a snapshot is kept
    # while the workpad's fingerprint is unchanged and no later commit touched
    # a path under what it selected. Each caller gets its own mapping; the
    # bytes are shared.
    before = workpad_fingerprint(workpad) if committed_read_cache_active() else None
    if before is None:
        return _read_committed_snapshot(workpad, project_id, gig_id, prefixes, child_prefixes, lock_timeout_seconds)
    try:
        key = ("snapshot", os.fspath(workpad), project_id, gig_id, prefixes, child_prefixes)
        hash(key)
    except TypeError:
        raise JournalConflictError("journal snapshot prefixes are invalid") from None
    with _read_cache_key_lock(key):
        held = _snapshot_cache.get(key)
        if held is not None and read_still_holds(
            workpad, held[0], before, lambda touched: _snapshot_selection_touched(prefixes, child_prefixes, touched)
        ):
            kept: JournalSnapshot = held[1]  # type: ignore[assignment]
            if held[0] != before:
                # The same artifacts at the newer head: nothing they were read from changed.
                kept = JournalSnapshot(str(before[0]), kept.artifacts, kept.read_token)
                _snapshot_cache.put(key, before, kept, _snapshot_bytes(kept))
            return JournalSnapshot(kept.head, dict(kept.artifacts), kept.read_token)
        snapshot = _read_committed_snapshot(workpad, project_id, gig_id, prefixes, child_prefixes, lock_timeout_seconds)
        if snapshot.head == before[0] and workpad_fingerprint(workpad) == before:
            snapshot = JournalSnapshot(snapshot.head, snapshot.artifacts, object())
            _snapshot_cache.put(key, before, snapshot, _snapshot_bytes(snapshot))
        return JournalSnapshot(snapshot.head, dict(snapshot.artifacts), snapshot.read_token)


def _snapshot_bytes(snapshot: JournalSnapshot) -> int:
    return sum(len(path) + len(data) for path, data in snapshot.artifacts.items())


def _snapshot_selection_touched(
    prefixes: tuple[str, ...], child_prefixes: tuple[tuple[str, str], ...], touched: frozenset[str]
) -> bool:
    """Whether a commit that touched ``touched`` changes what a snapshot of this selection holds."""

    families = [(parent, re.compile(pattern)) for parent, pattern in child_prefixes]
    for path in touched:
        if any(path.startswith(prefix) for prefix in prefixes):
            return True
        for parent, pattern in families:
            if path.startswith(parent):
                child, slash, _rest = path[len(parent):].partition("/")
                if slash and pattern.fullmatch(child):
                    return True
    return False


def _read_committed_snapshot(
    workpad: Path,
    project_id: str,
    gig_id: str,
    prefixes: tuple[str, ...],
    child_prefixes: tuple[tuple[str, str], ...],
    lock_timeout_seconds: float,
    history: dict[str, list[str]] | None = None,
) -> JournalSnapshot:
    """:func:`read_committed_snapshot` after its argument checks, read from git every time."""

    root = _validate_workpad(workpad, project_id, gig_id)
    _require_mount_probes(root)

    def capture() -> JournalSnapshot:
        head = _head_commit(root)
        assert head is not None
        selected = tuple(
            dict.fromkeys((*prefixes, *_committed_child_prefixes(root, head, child_prefixes)))
        )
        if not selected:
            return JournalSnapshot(head, {})
        if history is None:
            snapshot = _capture_committed_snapshot(root, project_id, gig_id, selected)
        else:
            snapshot = _capture_committed_snapshot(root, project_id, gig_id, selected, history)
        if snapshot.head != head:
            raise JournalConflictError("journal head moved during a snapshot read")
        return snapshot

    try:
        return capture()
    except JournalConflictError:
        with _writer_lock(root / ".git" / LOCK_FILENAME, lock_timeout_seconds):
            return capture()


# --- 0110-036: one immutable family, read from where the last read stopped ---
#
# A snapshot of a family walks every commit that ever published into it (one
# ``git log --name-only`` over the family, one ``git show --name-only`` of the
# publishing commits): with one commit an application event, a read after
# every write cost the whole history again. A caller that keeps what it read
# at one head asks only for what the commits since added; every artifact it
# gets back passed ``_validate_committed_artifact`` and the working-tree
# comparison, exactly as in a snapshot. Anything that is not a plain addition
# answers ``None``: the caller takes a snapshot, and any refusal comes from
# there.


def committed_head(*, workpad: Path, project_id: str, gig_id: str) -> str | None:
    """The journal head of a checked workpad (from the ``.git`` files when they say; else asked of git)."""

    _validate_ids(project_id, gig_id, None)
    return _committed_head(_validate_workpad(workpad, project_id, gig_id))


def _committed_head(root: Path) -> str | None:
    return workpad_head_without_git(root) or _head_commit(root, required=False)


def read_committed_family(
    *, workpad: Path, project_id: str, gig_id: str, prefix: str, lock_timeout_seconds: float = LOCK_TIMEOUT_SECONDS,
) -> tuple[JournalSnapshot, frozenset[str]]:
    """A snapshot of ``prefix`` and every path under it that ever had a publisher, still there or not.

    The snapshot is :func:`read_committed_snapshot`'s (no writer lock, retried
    once under it), read from git every time. The paths are what
    :func:`read_committed_additions` takes as ``known`` at the snapshot's head;
    they come from the walk the snapshot makes anyway.
    """

    _validate_ids(project_id, gig_id, None)
    if not _snapshot_prefix_is_valid(prefix):
        raise JournalConflictError("journal snapshot prefixes are invalid")
    history: dict[str, list[str]] = {}
    snapshot = _read_committed_snapshot(workpad, project_id, gig_id, (prefix,), (), lock_timeout_seconds, history)
    return snapshot, frozenset(history)


def committed_blob_ids(*, workpad: Path, project_id: str, gig_id: str, head: str, prefix: str) -> dict[str, str] | None:
    """``path -> blob id`` of everything under ``prefix`` at ``head``; ``None`` when ``head`` cannot be listed."""

    _validate_ids(project_id, gig_id, None)
    return _committed_blob_ids(_validate_workpad(workpad, project_id, gig_id), head, prefix)


def _committed_blob_ids(root: Path, head: str, prefix: str) -> dict[str, str] | None:
    if not _snapshot_prefix_is_valid(prefix):
        raise JournalConflictError("journal snapshot prefixes are invalid")
    try:
        listing = _git_bytes(root, "ls-tree", "-r", "-z", head, "--", prefix)
    except JournalConflictError:
        return None
    found: dict[str, str] = {}
    for item in listing.split(b"\0"):
        if not item:
            continue
        entry, tab, raw_path = item.partition(b"\t")
        fields = entry.decode("ascii", errors="replace").split(" ")
        if len(fields) != 3 or not tab or fields[1] != "blob":
            return None
        found[raw_path.decode("utf-8", errors="replace")] = fields[2]
    return found


def read_committed_additions(
    *,
    workpad: Path,
    project_id: str,
    gig_id: str,
    old_head: str,
    new_head: str,
    prefix: str,
    known: Collection[str],
) -> dict[str, tuple[str, bytes]] | None:
    """What the commits after ``old_head`` up to ``new_head`` added under ``prefix``, each artifact proven: ``path -> (blob id, bytes)``.

    ``known`` is every path under ``prefix`` that had a publisher at
    ``old_head`` (``read_committed_family``). ``None``, "take a snapshot",
    unless ``new_head`` descends straight from ``old_head`` and every path the
    commits between touched under ``prefix`` is new, was touched by exactly
    one of them, passes the publication checks of a snapshot and is in the
    working tree with the committed bytes. Two subprocesses whatever the
    journal holds: the commits between (shared with the other kept reads) and
    one ``git cat-file --batch``.
    """

    _validate_ids(project_id, gig_id, None)
    root = _validate_workpad(workpad, project_id, gig_id)
    return _read_committed_additions(root, gig_id, old_head, new_head, prefix, known)


def _read_committed_additions(
    root: Path, gig_id: str, old_head: str, new_head: str, prefix: str, known: Collection[str]
) -> dict[str, tuple[str, bytes]] | None:
    if not _snapshot_prefix_is_valid(prefix):
        raise JournalConflictError("journal snapshot prefixes are invalid")
    commits = straight_commits_between(root, old_head, new_head)
    if commits is None:
        return None
    publisher: dict[str, str] = {}
    for commit, names in commits:
        for name in names:
            if not name.startswith(prefix):
                continue
            if name in known or name in publisher or "\n" in name:
                return None  # a second publisher, or a path removed and published again
            publisher[name] = commit
    if not publisher:
        return {}
    files = {commit: _CommitFiles.from_names(names) for commit, names in commits if commit in publisher.values()}
    try:
        checked = {path: _validate_artifacts((JournalArtifact(path, b""),))[0].path for path in publisher}
        handoff_refs: dict[str, str] = {}
        for path, commit in publisher.items():
            handoffs = files[commit].handoffs
            if len(handoffs) != 1:
                return None
            handoff_refs[path] = f"{commit}:{handoffs[0]}"
        blobs = _batch_read_blob_objects(root, sorted({f"{new_head}:{path}" for path in publisher} | set(handoff_refs.values())))
        handoffs_parsed: dict[str, _HandoffIndex] = {}
        added: dict[str, tuple[str, bytes]] = {}
        for path, commit in sorted(publisher.items()):
            blob_id, data = blobs[f"{new_head}:{path}"]
            ref = handoff_refs[path]
            handoff = handoffs_parsed.get(ref)
            if handoff is None:
                handoff = handoffs_parsed[ref] = _HandoffIndex(blobs[ref][1])
            _validate_committed_artifact(
                path=path, checked=checked[path], gig_id=gig_id, candidates=[commit], commit=commit,
                files=files[commit], handoff=handoff, data=data,
                allow_replaced_run_details=True, allow_replaced_manifests=True,
            )
            current = root
            for component in Path(path).parts:
                current = current / component
                if current.is_symlink():
                    return None
            if not current.is_file() or current.read_bytes() != data:
                return None
            added[path] = (blob_id, data)
    except (JournalConflictError, OSError, ValueError):
        return None
    return added


def _mount_identity(root: Path) -> tuple[int, int]:
    stat_result = root.stat()
    return stat_result.st_dev, stat_result.st_ino


def _assert_mount_identity(root: Path, expected: tuple[int, int]) -> None:
    if _mount_identity(root) != expected:
        raise JournalConflictError("configured journal mount changed during mutation")


def _fsync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


# `git commit` otherwise forks `git maintenance run --auto --detach`, whose
# default tasks keep rewriting `.git/objects` after the commit returned:
# `repack -d` prunes the packed loose objects and removes their now-empty
# fan-out directories, and the commit-graph task writes `objects/info`.  A
# journal `git add` racing that prune fails with "unable to create temporary
# file", and a workpad removed under the repack sees `objects/pack` re-created
# (".git: Directory not empty").  The journal is the only writer of its
# workpad; it never wants background maintenance.  `gc.auto=0` covers gits
# older than `maintenance.auto` (2.29), which run `gc --auto` directly.
_GIT_NO_AUTO_MAINTENANCE = ("-c", "maintenance.auto=false", "-c", "gc.auto=0")


def _git(
    root: Path, *args: str, check: bool = True
) -> subprocess.CompletedProcess[str]:
    executable = shutil.which("git")
    if executable is None:
        raise JournalConflictError("Git executable is unavailable")
    result = subprocess.run(
        [executable, "-C", os.fspath(root), *_GIT_NO_AUTO_MAINTENANCE, *args],
        env={
            **os.environ,
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_OPTIONAL_LOCKS": "0",
        },
        capture_output=True,
        text=True,
        check=False,
        shell=False,
    )
    if check and result.returncode != 0:
        raise JournalConflictError(
            f"journal Git operation failed: {result.stderr.strip()}"
        )
    return result


def committed_tree_id(workpad: Path, prefix: str) -> str | None:
    """The Git tree id of ``prefix`` at the journal head: it changes exactly when a committed file under it does.

    One ``git rev-parse``; nothing is read or validated. ``None`` when there
    is no head, nothing is committed under ``prefix``, or git cannot say. It
    is an identity to compare (0110-9-01: "is the watchlist the one I read
    last time?"), never authority: what is under the prefix is still read
    with :func:`read_committed_snapshot`.
    """

    if not _snapshot_prefix_is_valid(prefix):
        raise JournalConflictError("journal snapshot prefixes are invalid")
    try:
        root = Path(workpad).resolve(strict=True)
        found = _git_bytes(root, "rev-parse", "--verify", "--quiet", f"HEAD:{prefix.rstrip('/')}").decode("ascii").strip()
    except (JournalError, OSError, UnicodeError):
        return None
    return found if found and all(character in "0123456789abcdef" for character in found) else None


def _git_bytes(root: Path, *args: str) -> bytes:
    executable = shutil.which("git")
    if executable is None:
        raise JournalConflictError("Git executable is unavailable")
    result = subprocess.run(
        [executable, "-C", os.fspath(root), *args],
        env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_OPTIONAL_LOCKS": "0"},
        capture_output=True,
        check=False,
        shell=False,
    )
    if result.returncode != 0:
        raise JournalConflictError("journal Git object lookup failed")
    return result.stdout


__all__ = [
    "InterprocessLockUnavailable",
    "JournalArtifact",
    "JournalArtifactMissingError",
    "JournalConflictError",
    "JournalEntry",
    "JournalError",
    "INTERRUPTED_WRITE_HINT",
    "JOURNAL_REPAIR_COMMAND",
    "JournalReconciliationRequired",
    "JournalUnbornError",
    "JournalTransition",
    "JournalWriter",
    "JournalSnapshot",
    "ReconciliationResult",
    "record_transition",
    "record_transition_chain",
    "reconcile_journal",
    "committed_blob_ids",
    "committed_head",
    "read_committed_additions",
    "read_committed_artifact",
    "read_committed_family",
    "committed_tree_id",
    "read_committed_snapshot",
    "run_with_journal_writer",
]
