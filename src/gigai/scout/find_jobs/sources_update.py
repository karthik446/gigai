"""``gigai scout sources update`` (N11-C): refresh every watchlist board, write the company index.

Operator direction 2026-09-27: refreshing the sources and searching are two
steps. This is the refresh: every company on the watchlist (the catalog
boards seeding admits plus the ones the operator or discovery added) gets
one conditional GET through the existing board client, at the existing
polite pacing, and its file in the company index (``company_index.py``) is
brought in step with the body the board cache now holds. The search side
(``index_search.read_indexed_boards``) reads that index and makes no board
request.

The engine is the acquire rotation, unchanged (``market_acquisition.
_fetch_boards``): least recently attempted boards first, per-provider pools
and pacer, a time budget, the last-fetched index flushed as it goes. So an
update is resumable: the boards a budget (or a killed process) left behind
lead the next one. This module only supplies the board list, listens to the
per-board outcomes, and writes the index and one status snapshot
(``<home>/cache/scout/companies/last-update.json``) that the CLI, the API
and a later search all read.

Nothing here writes a journal record except the watchlist seeding acquire
already does (one transition when the catalog or the prefs changed).

0110-025 (hourly background refresh) adds three things, all additive:

* the snapshot's ``failures`` block: a histogram of per-board failure codes
  (``http_429``, ``http_404``, ``timeout`` ...), so a provider pushing back
  is visible;
* :func:`run_refresh_tick`: ONE background tick. It asks the boards
  ``refresh_plan.plan_tick`` picks (busy boards, one slice of the quiet
  ones), spread evenly over the tick instead of at the polite maximum, and
  stops between boards when its stop event is set. It starts no thread: the
  server's tick loop calls it;
* ``stop`` on :func:`update_sources`: a stopped update ends ``partial`` with
  ``cancelled: true`` and the boards it did not ask counted in ``remaining``.

0110-024/025 hooks (only when the caller names the GigAI home): as each
company file is written, the titles of its new and changed postings are
rules-tagged (``posting_tags.tag_new_titles``) and its postings replace the
company's rows in the text index (``text_index.upsert_company``). A manual
update also drops boards that left the watchlist from the text index. The
tag store is a cache: when it never covered the whole index (deleted, or an
index built before it existed) the update tags every title the index already
holds, a few company files after each board that settles and the rest once
the boards are done; a text index that does not exist yet is built once,
after the boards (0110-028: neither runs before the first request, and the
snapshot's ``catch_up`` block says how far they are). No model call, no
request; a failure there is counted in the snapshot's ``stores`` block and
never fails the update.

0.1.11.7 SI2 keeps the local search index (``search_index``, ``search.sqlite``)
the same way: each company file written is upserted (``verify=False``: one
``quick_check`` at the end of the update, not 0.5 s per board), and an index that does not exist yet is built
once after the boards, never per board. A failed upsert marks the index
unusable for the rest of the update, and the end-of-update ``refresh`` (which
re-indexes every company file that differs from its stamp, then verifies) makes
it current again. A reader is never blocked by these writes (WAL). Nothing
here is counted in ``stores``; ``catch_up.search_index`` is ``deferred`` or
``building`` like ``text_index``.

One update at a time, across a tick's long quiet stretches too: a running
update rewrites its snapshot at least every
:data:`HEARTBEAT_INTERVAL_SECONDS`. A manual Full refresh started in the
process that runs a tick stops that tick and takes over.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any
import uuid

from .ats_board_clients import ATSBoardClients, BoardCache
from .ats_feeds import WORKDAY_MAX_LIST_PAGES
from .company_index import (
    DEFAULT_STALE_AFTER_HOURS,
    INDEX_EMPTY,
    INDEX_READY,
    INDEX_STALE,
    STATUS_INDEXED,
    STATUS_UPDATED,
    CompanyChange,
    CompanyIndex,
    UpdateTotals,
    cached_posting_rows,
    company_key,
    index_stamp,
    refresh_company,
)
from .contracts import FindJobsConfig, SourceToggles, WatchlistEntry
from .excluded_boards import excluded_boards_json
from .market_acquisition import (
    ATS_MIN_INTERVAL_ENV,
    CANCELLED_CODE,
    RATE_LIMITED_CODE,
    RETRY_AFTER_MAX_SECONDS,
    ROBOTS_UNKNOWN_SKIP_CODE,
    AcquireLimits,
    _catalog_us_counts,
    _fetch_boards,
    _PassCancelled,
    _ProviderRateLimited,
    _seed_watchlist,
)
from .refresh_plan import CHECK_QUIET_PERIOD_SECONDS, CHECK_QUIET_SLICES, TICK_INTERVAL_SECONDS, BoardFacts, RefreshPlan, plan_tick

SOURCES_UPDATE_STATUS_SCHEMA = "scout-sources-update-status:1"
#: How often the running snapshot is rewritten (it is also the liveness
#: heartbeat another process reads before it starts a second update). The
#: first board that settles is written at once, so a short update still
#: shows progress.
SNAPSHOT_INTERVAL_SECONDS = 1.0
#: A ``running`` snapshot not rewritten for this long belongs to a process
#: that died: it reads as ``interrupted`` and no longer blocks a new update.
HEARTBEAT_TIMEOUT_SECONDS = 300.0
#: A running update rewrites its snapshot at least this often, whatever the
#: pacing: a spread tick over a short watchlist can wait minutes between two
#: boards, and it must not read as dead (and let a second update start).
HEARTBEAT_INTERVAL_SECONDS = 30.0
#: How long a manual Full refresh waits for the tick it stopped to settle
#: (a request already on the wire finishes first).
TICK_YIELD_TIMEOUT_SECONDS = 30.0

STATUS_RUNNING = "running"
STATUS_SUCCEEDED = "succeeded"  # every board was attempted
STATUS_PARTIAL = "partial"  # the time budget left boards for the next update
STATUS_FAILED = "failed"
STATUS_INTERRUPTED = "interrupted"  # a running snapshot whose process is gone

#: Who started an update (the snapshot's ``trigger``): the operator (CLI,
#: the Update sources button) or the background refresh tick.
TRIGGER_MANUAL = "manual"
TRIGGER_AUTO = "auto"
#: How many failed boards the snapshot names (``failures.boards``); the
#: histogram (``failures.codes``) always counts every one.
FAILED_BOARDS_LISTED = 50
#: 0110-029: a background check asks at a moderate fixed rate, 2.5 requests
#: a second to each provider (a manual update asks 8), so a check of about
#: 4,000 boards is done in under 15 minutes and Scout is idle until the next
#: one. It gives up on what it has not started by the budget.
CHECK_MIN_INTERVAL_SECONDS = 0.4
CHECK_BUDGET_SECONDS = 1800.0
#: A provider that answers ``429`` (a background check or a manual update, 0.1.11.8) is left alone for as long as
#: its ``Retry-After`` says (at most ``market_acquisition.RETRY_AFTER_MAX_SECONDS``); without that header this
#: long, doubling while it keeps refusing, up to the maximum.
CHECK_BACKOFF_SECONDS = 30.0
CHECK_BACKOFF_MAX_SECONDS = 600.0
#: Test/operator override of the pace: spread a check's requests evenly over
#: this many seconds (the 0110-025 hourly tick spread them over
#: :data:`TICK_SPREAD_SECONDS`); ``0`` is the polite maximum, as a manual update.
TICK_SPREAD_ENV = "GIGAI_SCOUT_REFRESH_SPREAD_SECONDS"
TICK_SPREAD_SECONDS = 3000.0
TICK_BUDGET_SECONDS = 3300.0
#: 0110-028: how many company files the one-time rules catch-up reads after
#: each board that settles (and per step once the boards are done). Small on
#: purpose: a step sits between two boards on the update's own thread.
CATCH_UP_COMPANIES_PER_BOARD = 10


class SourcesUpdateError(RuntimeError):
    """A sources update that could not start; ``code`` is stable, the message is for a person."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class SourcesUpdateRunningError(SourcesUpdateError):
    def __init__(self) -> None:
        super().__init__("sources_update_running", "a sources update is already running")


def board_cache_for_home(home_root: Path) -> BoardCache:
    """``<home>/cache/scout/ats-boards``: the cache the acquire path already fills."""

    return BoardCache(Path(home_root) / "cache" / "scout" / "ats-boards")


def new_update_id() -> str:
    return f"sources_update_{uuid.uuid4().hex}"


def listing_config() -> FindJobsConfig:
    """A config that matches no title: board lists only, no Greenhouse detail requests."""

    return FindJobsConfig(
        roles=(),
        merged_queries=(),
        location=None,
        remote=True,
        published_after=None,
        sources=SourceToggles(exa=False, ats=True, hiringcafe=False),
    )


def default_http_client() -> Any:
    """The HTTP client a find-jobs run's acquire node uses (same timeouts, no redirects, no proxies)."""

    from .bindings import _http_client

    return _http_client()


def load_effective_config(home_root: Path, target: Path) -> FindJobsConfig | None:
    """``find-jobs.json`` with the titles of EVERY active profile as its roles, as a run would read the rest; ``None`` if unusable.

    Only ``roles`` matters here (which Greenhouse descriptions to fetch
    now), so an unreadable config or profile never stops an update: it
    falls back to the shared file, then to listing only.

    0110-8-03: the roles are the union over all ACTIVE profiles (the selected
    one first; archived and deleted ones are left out), because a posting the
    second profile matches needs its description as much as the selected
    profile's. Which of those titles then asks for a description is the
    update's gate (:func:`_description_gate`).
    """

    from dataclasses import replace

    from gigai_core.canonical import parse_json_bytes
    from ...workpad import resolve_workpad
    from .. import profile_records
    from .effective_config import overlay_selected_profile

    path = Path(target) / "find-jobs.json"
    try:
        if path.is_symlink() or not path.is_file():
            return None
        config = FindJobsConfig.from_json(parse_json_bytes(path.read_bytes()))
    except (OSError, ValueError):
        return None
    try:
        resolved = resolve_workpad(home_root=Path(home_root), requested_target=Path(target), gig_id=None, allow_semantic_state=True)
        profile = profile_records.selected_profile(resolved, home_root=Path(home_root), target=Path(target))
    except Exception as exc:  # noqa: BLE001 - the shared roles are a fine fallback
        print(f"scout sources update: selected profile unavailable, using find-jobs.json roles ({type(exc).__name__})", file=sys.stderr)
        return config
    config = overlay_selected_profile(config, profile)
    try:
        roles = list(config.roles)
        for record in profile_records.list_profiles(resolved):
            if record.state == "active":
                roles.extend(title for title in record.titles if title not in roles)
        return replace(config, roles=tuple(roles))
    except Exception as exc:  # noqa: BLE001 - the selected profile's roles are a fine fallback
        print(f"scout sources update: profiles unavailable, using the selected profile's roles ({type(exc).__name__})", file=sys.stderr)
        return config


def _description_gate(roles: Sequence[str], home_root: Path | None) -> Callable[[str], bool]:
    """Which Greenhouse titles get a description request: the read model's own matcher over ``roles``, plus the function tag NOW.

    ``title_query.TitleMatcher`` (the whole-word rule, or the tag store's (level, function) for a role's pair) is what the posting
    read model matches by, so a title it will list gets a description. A NEW posting has no stored tag yet (the update tags it after
    its board is fetched), so the rules tagger the update would use runs on the title here.
    """

    from .posting_tags import tag_title
    from .title_query import TitleMatcher, open_tag_store, tag_query_for_roles

    matcher = TitleMatcher(roles, open_tag_store(home_root))
    pairs = tag_query_for_roles(roles).pairs

    def gate(title: str) -> bool:
        if matcher.matches(title):
            return True
        if not pairs or type(title) is not str:
            return False
        found = tag_title(title)
        return found.function is not None and (found.level, found.function) in pairs

    return gate


def _parse(value: object) -> datetime | None:
    if type(value) is not str or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _process_is_gone(pid: object) -> bool:
    """Whether ``pid`` (a snapshot's writer) certainly no longer exists on this machine."""

    if type(pid) is not int or pid <= 0 or pid == os.getpid() or os.name != "posix":
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        return False  # it exists (another user's), or we cannot tell: the heartbeat decides
    return False


def snapshot_is_live(snapshot: Mapping[str, object] | None, *, now: datetime | None = None) -> bool:
    """Whether ``snapshot`` is an update some process is still running.

    Not live: a heartbeat older than :data:`HEARTBEAT_TIMEOUT_SECONDS`, or a
    writer process that is gone (a Scout server stopped mid-tick: the next
    start does not wait out the heartbeat).
    """

    if snapshot is None or snapshot.get("status") != STATUS_RUNNING:
        return False
    beat = _parse(snapshot.get("updated_at"))
    if beat is None:
        return False
    if _process_is_gone(snapshot.get("pid")):
        return False
    moment = datetime.now(timezone.utc) if now is None else now
    return moment - beat <= timedelta(seconds=HEARTBEAT_TIMEOUT_SECONDS)


def settled_snapshot(snapshot: Mapping[str, object] | None, *, now: datetime | None = None) -> dict[str, object] | None:
    """``snapshot`` as a reader should see it: a dead ``running`` one reads as ``interrupted``."""

    if snapshot is None:
        return None
    value = dict(snapshot)
    if value.get("status") == STATUS_RUNNING and not snapshot_is_live(value, now=now):
        value["status"] = STATUS_INTERRUPTED
    return value


def index_summary(
    index: CompanyIndex,
    snapshot: Mapping[str, object] | None,
    *,
    now: datetime | None = None,
    stale_after_hours: float = DEFAULT_STALE_AFTER_HOURS,
) -> dict[str, object]:
    """The index's state without reading a company file (one directory listing).

    Cheap enough for a status poll: ``empty`` when no company file exists,
    ``stale`` when the last update is older than ``stale_after_hours`` (or
    left no snapshot), else ``ready``. A search computes the exact state
    over the companies it reads (``company_index.index_state``).
    """

    indexed = sum(1 for _key in index.keys())
    last = None
    if snapshot is not None:
        last = snapshot.get("finished_at") or snapshot.get("updated_at")
    checked = _parse(last)
    status = INDEX_READY
    if indexed == 0:
        status = INDEX_EMPTY
    else:
        moment = datetime.now(timezone.utc) if now is None else now
        if checked is None or moment - checked > timedelta(hours=stale_after_hours):
            status = INDEX_STALE
    message = None
    if status == INDEX_EMPTY:
        message = "No company postings are stored on this machine yet. Run Update sources, then search again."
    elif status == INDEX_STALE:
        message = "The stored company postings are out of date. Run Update sources, then search again."
    return {
        "status": status,
        "needs_update": status != INDEX_READY,
        "message": message,
        "companies_indexed": indexed,
        "last_checked_at": last if isinstance(last, str) and checked is not None else None,
        "stale_after_hours": stale_after_hours,
    }


@dataclass(frozen=True)
class SourcesUpdateResult:
    """The final snapshot of one update (the same dict the API and ``--json`` return)."""

    snapshot: dict[str, object]

    @property
    def status(self) -> str:
        return str(self.snapshot["status"])

    @property
    def summary(self) -> str:
        return str(self.snapshot["summary"])

    def to_json(self) -> dict[str, object]:
        return dict(self.snapshot)


class _PostingStores:
    """The tag store and the text index, kept in step with the company files one update writes.

    Used from the update's own thread only. Every failure is counted and
    printed once per kind; none reaches the update. Rules only: no model
    call and no request.
    """

    def __init__(self, home_root: Path, *, index: CompanyIndex, cache: BoardCache) -> None:
        self._home = Path(home_root)
        self._index = index
        self._cache = cache
        self._tags: Any = None
        self._text_usable = True
        self._text_rebuild_due = False
        self._text_deferred = False  # no text index file yet: built once, after the boards
        self._search_usable = True
        self._search_rebuild_due = False
        self._search_deferred = False  # no search index yet: built once, after the boards
        self._search_dirty = False  # an upsert/removal ran unverified, or failed: refresh + verify at the end
        self.search_rebuilding = False
        self._pending: deque[tuple[str, str]] | None = None  # company files the rules catch-up has not read yet
        self.catch_up_total = 0
        self.catch_up_done = 0
        self._reported: set[str] = set()
        self.titles_tagged = 0
        self.titles_backfilled = 0
        self.tag_failures = 0
        self.text_companies = 0
        self.text_removed = 0
        self.text_rebuilding = False
        self.text_failures = 0

    def _failed(self, kind: str, exc: BaseException | None) -> None:
        if kind in self._reported:
            return
        self._reported.add(kind)
        why = type(exc).__name__ if exc is not None else "unavailable"
        print(f"scout sources update: the {kind} was not updated ({why}); the update goes on", file=sys.stderr)

    def _tag_store(self) -> Any:
        from . import posting_tags

        if self._tags is None:
            self._tags = posting_tags.default_store(self._home)
        return self._tags

    def begin(self) -> None:
        """Before the first board: decide what this update still owes the two stores. Cheap: no company file is read.

        0110-028: the hooks below only see titles that are new or changed,
        so a tag store that never covered the whole index (deleted, or an
        index older than the tag store) is caught up over every company
        file, :data:`CATCH_UP_COMPANIES_PER_BOARD` at a time as boards
        settle (:meth:`catch_up`) and the rest when the boards are done
        (:meth:`finish`). Never before the first request: on a large index
        that pass took long enough to look like a stalled update.

        A text index that does not exist yet is not built by the first
        board that settles (the full build held that board, and every one
        behind it, uncounted): it is built once, when the boards are done.
        """

        try:
            if not self._tag_store().rules_catch_up_done():
                self._pending = deque(self._index.keys())
                self.catch_up_total = len(self._pending)
                if not self._pending:
                    self._tag_store().mark_rules_catch_up_done()  # nothing indexed yet: the hooks tag everything
                    self._pending = None
        except Exception as exc:  # noqa: BLE001 - the tag store is a cache: counted, never fails the update
            self._pending = None
            self.tag_failures += 1
            self._failed("tag store", exc)
        try:
            from . import text_index

            # ``is_built`` (side-effect free) where the text index has it; else "the file is there".
            is_built = getattr(text_index, "is_built", None)
            built = bool(is_built(self._home)) if callable(is_built) else text_index.text_index_path(self._home).is_file()
            if not built and next(iter(self._index.keys()), None) is not None:
                self._text_rebuild_due = True
                self._text_deferred = True
        except Exception as exc:  # noqa: BLE001 - the text index is a cache: counted, never fails the update
            self.text_failures += 1
            self._failed("text index", exc)
        try:
            from . import search_index

            if not search_index.is_built(self._home) and next(iter(self._index.keys()), None) is not None:
                self._search_rebuild_due = True
                self._search_deferred = True
        except Exception as exc:  # noqa: BLE001 - the search index is a cache: never fails the update
            self._search_usable = False
            self._failed("search index", exc)

    @property
    def catching_up(self) -> bool:
        return self._pending is not None

    def catch_up(self, companies: int = CATCH_UP_COMPANIES_PER_BOARD) -> bool:
        """Rules-tag the titles of the next ``companies`` company files; ``True`` once none is left."""

        pending = self._pending
        if pending is None:
            return True
        try:
            from . import posting_tags

            titles: list[str] = []
            for _ in range(max(1, companies)):
                if not pending:
                    break
                ats, slug = pending.popleft()
                self.catch_up_done += 1
                entry = self._index.read(ats, slug)
                if entry is not None:
                    titles.extend(posting.title for posting in entry.live())
            if titles:
                self.titles_backfilled += posting_tags.tag_new_titles(self._tag_store(), titles).tagged
            if not pending:
                self._tag_store().mark_rules_catch_up_done()
                self._pending = None
        except Exception as exc:  # noqa: BLE001 - the tag store is a cache: counted, never fails the update
            self._pending = None  # not marked done: the next update starts the catch-up again
            self.tag_failures += 1
            self._failed("tag store", exc)
        return self._pending is None

    def company_written(self, change: CompanyChange) -> None:
        """After ``change``'s company file was written (first indexed, or its body re-read)."""

        if change.status not in (STATUS_INDEXED, STATUS_UPDATED):
            return
        entry = self._index.read(change.ats, change.slug)
        if entry is None:
            return
        live = entry.live()
        wanted = set(change.new) | set(change.changed)
        titles = [posting.title for posting in live if posting.posting_id in wanted]
        if titles:
            try:
                from . import posting_tags

                self.titles_tagged += posting_tags.tag_new_titles(self._tag_store(), titles).tagged
            except Exception as exc:  # noqa: BLE001 - the tag store is a cache: counted, never fails the update
                self.tag_failures += 1
                self._failed("tag store", exc)
        self._search_upsert(change.key)
        if not self._text_usable:
            return
        try:
            from . import text_index

            if self._text_deferred or not getattr(text_index, "_SUPPORTS_CONTENTLESS_DELETE", False):
                # Replacing one company would rebuild the whole index each
                # time on this SQLite, and a missing index would be built
                # in full by this one board: rebuild once, when the update ends.
                self._text_rebuild_due = True
                return
            cached = cached_posting_rows(self._cache, change.ats, change.slug, (posting.posting_id for posting in live), allow_stale=True)
            postings = []
            for posting in live:
                row = cached.rows.get(posting.posting_id)
                postings.append(text_index.TextPosting(posting.posting_id, posting.title, row.text if row is not None else None))
            if text_index.upsert_company(self._home, change.key, postings):
                self.text_companies += 1
            else:
                self._text_usable = False
                self.text_failures += 1
                self._failed("text index", None)
        except Exception as exc:  # noqa: BLE001 - the text index is a cache: counted, never fails the update
            self.text_failures += 1
            self._failed("text index", exc)

    def _search_upsert(self, key: str) -> None:
        """One company file was written: bring the search index in step. Never raises, never builds."""

        if not self._search_usable or self._search_deferred:
            return  # an index that does not exist is built once, after the boards
        try:
            from . import search_index

            if not search_index.is_built(self._home):
                self._search_rebuild_due = True  # deleted or other version since ``begin``: rebuilt at the end
                return
            if search_index.upsert_company(self._home, key, verify=False):
                self._search_dirty = True
            else:
                self._search_usable = False
                self._search_dirty = True  # the end-of-update refresh re-reads what this skipped
                self._failed("search index", None)
        except Exception as exc:  # noqa: BLE001 - the search index is a cache: never fails or slows the update
            self._search_usable = False
            self._search_dirty = True
            self._failed("search index", exc)

    def boards_dropped(self, keys: Sequence[str]) -> None:
        """Companies still indexed but no longer on the watchlist: out of the text index.

        Not out of the search index: that mirrors the company FOLDER, and an update leaves the file (only
        ``snapshot.import`` deletes one, and the end-of-update refresh catches a file deleted by hand).
        """

        if not keys or not self._text_usable:
            return
        try:
            from . import text_index

            if not text_index.text_index_path(self._home).is_file():
                return  # nothing built yet; a later build reads the company files
            if not getattr(text_index, "_SUPPORTS_CONTENTLESS_DELETE", False):
                self._text_rebuild_due = True
                return
            for key in keys:
                if not text_index.remove_company(self._home, key):
                    self._text_usable = False
                    self.text_failures += 1
                    self._failed("text index", None)
                    return
                self.text_removed += 1
        except Exception as exc:  # noqa: BLE001 - the text index is a cache: counted, never fails the update
            self.text_failures += 1
            self._failed("text index", exc)

    def finish(self, *, stop: threading.Event | None = None, progress: Callable[[], object] | None = None, work: bool = True) -> None:
        """The end of the update: the rest of the rules catch-up, the deferred rebuild, then this thread's connections.

        Both are skipped once ``stop`` is set (a shutdown, or a Full refresh
        taking over, does not wait for them) and when ``work`` is false (the
        update failed): the catch-up is not marked done and the text index
        stays unbuilt, so the next update (or the first keyword search) does
        the work. ``progress`` is called after every catch-up step and before
        the rebuild, so the snapshot shows the count moving.
        """

        def skipped() -> bool:
            return not work or (stop is not None and stop.is_set())

        while self._pending is not None and not skipped():
            self.catch_up()
            if progress is not None:
                progress()
        try:
            from . import text_index

            if self._text_rebuild_due and self._text_usable and not skipped():
                self._text_rebuild_due = False
                self.text_rebuilding = True
                if progress is not None:
                    progress()
                try:
                    if not text_index.rebuild_from_cache(self._home).available:
                        self.text_failures += 1
                        self._failed("text index", None)
                finally:
                    self.text_rebuilding = False
            text_index.close(self._home)
        except Exception as exc:  # noqa: BLE001 - the text index is a cache: counted, never fails the update
            self.text_failures += 1
            self._failed("text index", exc)
        self._finish_search(skipped(), progress)
        try:
            if self._tags is not None:
                self._tags.close()
        except Exception as exc:  # noqa: BLE001 - closing a cache connection never fails the update
            self._failed("tag store", exc)

    def _search_stale(self, search_index: Any) -> bool:
        """Whether a built index no longer matches the company folder (a file written or deleted outside this update)."""

        return search_index.status(self._home).reason == search_index.STALE

    def _finish_search(self, skipped: bool, progress: Callable[[], object] | None) -> None:
        """Build the missing search index once, or refresh it and record one ``quick_check``; then close this thread's connections."""

        try:
            from . import search_index

            if not skipped:
                if self._search_rebuild_due:
                    self._search_rebuild_due = False
                    self.search_rebuilding = True
                    if progress is not None:
                        progress()
                    try:
                        if not search_index.rebuild_from_index(self._home).available:
                            self._failed("search index", None)
                    finally:
                        self.search_rebuilding = False
                elif self._search_dirty or self._search_stale(search_index):
                    # Files that changed outside, or in a skipped or failed upsert, are re-read; the state is verified once.
                    if not search_index.refresh(self._home):
                        self._failed("search index", None)
                self._search_dirty = False
            search_index.close(self._home)
        except Exception as exc:  # noqa: BLE001 - the search index is a cache: never fails the update
            self._failed("search index", exc)

    def to_json(self) -> dict[str, object]:
        return {
            "tags": {"titles_tagged": self.titles_tagged, "titles_backfilled": self.titles_backfilled, "failures": self.tag_failures},
            "text": {"companies_written": self.text_companies, "companies_removed": self.text_removed, "failures": self.text_failures},
        }

    def catch_up_json(self) -> dict[str, object] | None:
        """The one-time work this update does besides asking boards; ``None`` when it has none.

        ``tags``: the rules catch-up over the company files (``companies_done``
        of ``companies_total``; ``pending`` until the last one is read).
        ``text_index``: ``deferred`` while a missing text index waits for
        the boards to be done, ``building`` while it is built, else ``None``.
        ``search_index``: the same for the local search index (0.1.11.7).
        """

        text = "building" if self.text_rebuilding else "deferred" if self._text_rebuild_due and self._text_deferred else None
        search = "building" if self.search_rebuilding else "deferred" if self._search_rebuild_due and self._search_deferred else None
        if self.catch_up_total == 0 and not self._text_deferred and not self._search_deferred:
            return None
        return {
            "tags": {"companies_done": self.catch_up_done, "companies_total": self.catch_up_total, "pending": self._pending is not None},
            "text_index": text,
            "search_index": search,
        }


class _Listener:
    """What ``_fetch_boards`` reports to, in place of a run's ``ProgressWriter``.

    ``board_finished`` is called from the fetch loop's own (main) thread as
    each board settles, so the index is written one company at a time and
    never from two threads at once. The heartbeat thread only calls
    :meth:`publish`; ``_lock`` keeps its read of the counters whole.
    """

    def __init__(
        self,
        *,
        update_id: str,
        index: CompanyIndex,
        cache: BoardCache,
        companies: Mapping[tuple[str, str], str],
        limits: AcquireLimits,
        roles: Sequence[str],
        on_progress: Callable[[dict[str, object]], None] | None,
        stores: _PostingStores | None = None,
    ) -> None:
        self._index = index
        self._cache = cache
        self._companies = companies
        self._on_progress = on_progress
        self._stores = stores
        self._lock = threading.RLock()
        self._last_write = 0.0
        self.totals = UpdateTotals()
        self.counts = {"fetched": 0, "cached": 0, "failed": 0, "skipped": 0}
        self.requests = 0
        #: 0110-8-03: the requests each board made (a list is one; the rest are descriptions), for the boards that made more than one.
        self.board_requests: dict[str, int] = {}
        self.total = len(companies)
        self.done = 0  # boards settled: checked, or skipped by the budget
        self.checked = 0  # boards that were asked (fetched, unchanged or did not answer)
        self.never_checked: int | None = None
        self.up_to_date = 0  # boards left alone: checked within the stale window
        self.full_refresh = False
        self.trigger = TRIGGER_MANUAL
        self.tick: dict[str, object] | None = None
        self.backoff: _BackoffClients | None = None
        #: 0.1.11.8: the robots.txt requests this update's guard made (``robots_guard.RequestTally``); part of ``requests``.
        self.robots: Any = None
        self.cancelled = False
        self.failure_codes: dict[str, int] = {}
        self.failed_boards: list[dict[str, str]] = []
        #: 0.1.11.8: ``{provider: {code: boards}}`` for the failures above (``failures.by_provider``).
        self.failure_by_provider: dict[str, dict[str, int]] = {}
        self.rotation: dict[str, object] | None = None
        self.watchlist_seed: dict[str, object] | None = None
        self.state: dict[str, object] = {
            "update_id": update_id,
            "status": STATUS_RUNNING,
            "started_at": index_stamp(),
            "finished_at": None,
            "pid": os.getpid(),
            "roles": list(roles),
            "limits": limits.to_json(),
            "error": None,
        }
        self._started = time.monotonic()

    # -- the ProgressWriter methods the acquire code calls -------------------

    def watchlist_seeded(self, payload: Mapping[str, object]) -> None:
        self.watchlist_seed = dict(payload)

    def boards_planned(self, *, total: int, budget_seconds: float | None, rotation: Mapping[str, object] | None = None) -> None:
        del budget_seconds
        with self._lock:
            self.total = total
            self.rotation = dict(rotation) if rotation is not None else None
        self.publish(force=True)

    def board_finished(
        self,
        *,
        provider: str,
        board_token: str,
        status: str,
        requests: int = 0,
        cache: str | None = None,
        postings: int = 0,
        matched: int = 0,
        elapsed_ms: int = 0,
        code: str | None = None,
    ) -> None:
        del cache, postings, matched, elapsed_ms
        change = self._refresh(provider, board_token) if status in ("fetched", "cached") else None
        with self._lock:
            self.done += 1
            if status == "failed":
                failure = code or "error"
                self.failure_codes[failure] = self.failure_codes.get(failure, 0) + 1
                per_provider = self.failure_by_provider.setdefault(provider, {})
                per_provider[failure] = per_provider.get(failure, 0) + 1
                if len(self.failed_boards) < FAILED_BOARDS_LISTED:
                    self.failed_boards.append({"board": f"{provider}:{board_token}", "code": failure})
            elif status == "skipped" and code == CANCELLED_CODE:
                self.cancelled = True
            self.counts[status] = self.counts.get(status, 0) + 1
            self.requests += requests
            if requests > 1:
                self.board_requests[f"{provider}:{board_token}"] = requests
            first = False
            if status != "skipped":
                first = self.checked == 0
                self.checked += 1
            if change is not None:
                self.totals.add(change)
        self.publish(force=first)
        if self._stores is not None and status != "skipped":
            # After this board was counted and published: one bounded step of the one-time rules catch-up.
            self._stores.catch_up()

    def boards_finished(self, summary: Mapping[str, object]) -> None:
        rotation = summary.get("rotation")
        if isinstance(rotation, dict):
            self.rotation = dict(rotation)

    # -- the index and the snapshot -------------------------------------------

    def _refresh(self, provider: str, board_token: str) -> CompanyChange:
        try:
            change = refresh_company(
                self._index,
                self._cache,
                ats=provider,
                slug=board_token,
                company=self._companies.get((provider, board_token)),
            )
        except Exception as exc:  # noqa: BLE001 - one company's index write never fails the update
            print(f"scout sources update: could not index {provider}:{board_token} ({type(exc).__name__})", file=sys.stderr)
            return CompanyChange(provider, board_token, "unreadable", code=type(exc).__name__.lower())
        if self._stores is not None:
            self._stores.company_written(change)
        return change

    def _robots_requests(self) -> int:
        return int(getattr(self.robots, "value", 0) or 0)

    def _partial_boards(self) -> list[dict[str, object]]:
        keys = list(self.backoff.partial_boards) if self.backoff is not None else []
        found = []
        for key in keys:
            provider, _, token = key.partition(":")
            found.append({"board": key, "company": self._companies.get((provider, token)) or token, "list_pages": WORKDAY_MAX_LIST_PAGES})
        return found

    def snapshot(self) -> dict[str, object]:
        totals = self.totals
        return {
            **self.state,
            "updated_at": index_stamp(),
            "elapsed_seconds": round(time.monotonic() - self._started, 3),
            "boards": {
                "total": self.total,
                "done": self.done,
                "checked": self.checked,
                **self.counts,
                "never_checked": self.never_checked,
                "up_to_date": self.up_to_date,
            },
            "full_refresh": self.full_refresh,
            "trigger": self.trigger,
            "tick": self.tick,
            "cancelled": self.cancelled,
            # 0110-029, and a manual update too since 0.1.11.8: the providers left alone after a ``429``
            # (``None``: none pushed back). ``skipped`` there counts the boards not asked (``rate_limited``).
            "backoff": self.backoff.to_json() if self.backoff is not None else None,
            # Why boards did not answer, by code (`http_429` is a provider
            # pushing back, `http_404` a board that is gone); `boards` names
            # the first few.
            "failures": {
                "total": sum(self.failure_codes.values()),
                "codes": dict(sorted(self.failure_codes.items())),
                "boards": list(self.failed_boards),
                # 0.1.11.8: the same counts split by system, present once a board has failed (``gigai scout sources
                # status`` names who is waiting and why).
                **(
                    {"by_provider": {provider: dict(sorted(codes.items())) for provider, codes in sorted(self.failure_by_provider.items())}}
                    if self.failure_by_provider
                    else {}
                ),
            },
            "companies": {
                "checked": totals.companies,
                "indexed": totals.indexed,
                "updated": totals.updated,
                "untouched": totals.untouched,
                "unreadable": totals.unreadable + totals.missing,
                "with_new": totals.companies_with_new,
                "with_changes": totals.companies_with_changes,
            },
            "postings": {"new": totals.new, "changed": totals.changed, "removed": totals.removed, "live": totals.live},
            # 0.1.11.8: every board's requests plus the robots.txt requests made before them (``robots_requests``).
            "requests": self.requests + self._robots_requests(),
            "robots_requests": self._robots_requests(),
            # 0110-8-03: the boards that made more than their one list request (they asked for descriptions), most first, at most
            # ``FAILED_BOARDS_LISTED``; the sum of every board's requests and ``robots_requests`` is ``requests``.
            "requests_by_board": dict(sorted(self.board_requests.items(), key=lambda item: (-item[1], item[0]))[:FAILED_BOARDS_LISTED]),
            # What this update has not reached: while it runs, every board
            # not asked yet; at the end, the boards the budget left. They
            # lead the next update (`boards.never_checked` is the backlog
            # that only ever shrinks).
            "remaining": (
                self.counts.get("skipped", 0)
                if self.state["status"] != STATUS_RUNNING
                else max(0, self.total - self.checked)
            ),
            "rotation": self.rotation,
            "watchlist_seed": self.watchlist_seed,
            # 0.1.11.12: the boards GigAI does not read (``excluded_boards``: terms or robots.txt), so a status reader
            # can name them; and the boards whose list was cut at the Workday page cap this update (``partial_boards``).
            "excluded": excluded_boards_json(),
            "partial_boards": self._partial_boards(),
            # The tag store and the text index this update kept in step
            # (``None``: not asked to); a failure there is counted here.
            "stores": self._stores.to_json() if self._stores is not None else None,
            # 0110-028: the one-time catch-up of the tag store and the text
            # index, done after boards settle (never before the first request).
            "catch_up": self._stores.catch_up_json() if self._stores is not None else None,
            "summary": totals.summary_line(),
        }

    def publish(self, *, force: bool = False) -> dict[str, object] | None:
        with self._lock:
            now = time.monotonic()
            if not force and now - self._last_write < SNAPSHOT_INTERVAL_SECONDS:
                return None
            self._last_write = now
            value = self.snapshot()
            try:
                self._index.write_update_summary(value)
            except OSError as exc:
                print(f"scout sources update: could not write the status snapshot ({type(exc).__name__})", file=sys.stderr)
        if self._on_progress is not None:
            self._on_progress(value)
        return value

    def beat(self) -> None:
        """The heartbeat: rewrite the snapshot when nothing has for a while (and the update still runs)."""

        with self._lock:
            if self.state["status"] != STATUS_RUNNING or time.monotonic() - self._last_write < HEARTBEAT_INTERVAL_SECONDS:
                return
            self.publish(force=True)


def update_sources(
    boards: Sequence[WatchlistEntry],
    *,
    cache: BoardCache,
    index: CompanyIndex,
    client: Any,
    config: FindJobsConfig | None = None,
    limits: AcquireLimits | None = None,
    ats: Any = None,
    on_progress: Callable[[dict[str, object]], None] | None = None,
    update_id: str | None = None,
    catalog_counts: Mapping[tuple[str, str], int] | None = None,
    watchlist_seed: Mapping[str, object] | None = None,
    force: bool = False,
    full_refresh: bool = False,
    stale_after_hours: float = DEFAULT_STALE_AFTER_HOURS,
    now: datetime | None = None,
    stop: threading.Event | None = None,
    home_root: Path | None = None,
) -> SourcesUpdateResult:
    """Refresh ``boards`` through the rotation and bring the company index in step.

    ``config`` only decides which Greenhouse postings get their description
    fetched now (the titles its roles match, as in acquire); every listed
    posting of every board is indexed whatever the roles are. Raises
    :class:`SourcesUpdateRunningError` when another update is live (its
    snapshot was rewritten in the last :data:`HEARTBEAT_TIMEOUT_SECONDS`)
    unless ``force``.

    Incremental: a board already checked within ``stale_after_hours`` (its
    rotation stamp) whose company file is in the index is left alone, so an
    update right after an update asks ~0 boards. ``full_refresh`` asks every
    board anyway. (``force`` is a different thing: it overrides a live
    snapshot.)

    ``stop``: once set, no further board is asked; the update ends
    ``partial`` with ``cancelled: true`` and every board it reached indexed.

    ``home_root``: the GigAI home whose tag store and text index follow the
    company files this update writes (``None``: neither is touched).
    """

    if not force and snapshot_is_live(index.read_update_summary()):
        raise SourcesUpdateRunningError()
    all_boards = boards
    if not full_refresh:
        boards = _stale_boards(boards, cache, index, stale_after_hours=stale_after_hours, now=now)
    return _run_update(
        boards,
        all_boards=all_boards,
        cache=cache,
        index=index,
        client=client,
        config=config,
        limits=limits,
        ats=ats,
        on_progress=on_progress,
        update_id=update_id,
        catalog_counts=catalog_counts,
        watchlist_seed=watchlist_seed,
        full_refresh=full_refresh,
        stop=stop,
        home_root=home_root,
    )


class _FillingClients:
    """The update's view of the real ``ATSBoardClients``: it also fills Greenhouse descriptions (0110-026d)."""

    def __init__(self, inner: ATSBoardClients, title_filter: Callable[[str], bool] | None = None) -> None:
        self._inner = inner
        self._title_filter = title_filter

    @property
    def robots(self) -> Any:
        return self._inner.robots

    def list_board(self, *args: Any, **kwargs: Any) -> Any:
        return self._inner.list_board(*args, **kwargs)

    def fetch_board(self, client: Any, provider: str, board_token: str, config: FindJobsConfig, *, cache: BoardCache | None = None) -> Any:
        return self._inner.fetch_board(client, provider, board_token, config, cache=cache, descriptions=True, title_filter=self._title_filter)


def _with_fill(ats: Any, title_filter: Callable[[str], bool] | None = None) -> Any:
    """Only the real clients fill; a test's fake is called exactly as before."""

    return _FillingClients(ats, title_filter) if isinstance(ats, ATSBoardClients) else ats


class _BackoffClients:
    """An update's view of the board clients: a provider that answers ``429`` is left alone for a while.

    0110-029 for a background check; 0.1.11.8 for a manual update too. The pause is per provider and is taken
    inside that provider's workers, before the next board is asked. Its length is the ``429``'s ``Retry-After``
    (seconds or an HTTP date, read by the throttled client; at most ``RETRY_AFTER_MAX_SECONDS``); a ``429``
    without one pauses :data:`CHECK_BACKOFF_SECONDS`, doubling with each refusal that follows a pause, up to
    :data:`CHECK_BACKOFF_MAX_SECONDS`; an answered request ends the streak.

    ``deadline`` (the pass's budget, on ``clock``): a pause that would end after it is not waited out. The
    provider is done for this pass: every board of it not asked yet is skipped with ``rate_limited``
    (``_ProviderRateLimited``), keeps its old stamp and leads the next pass. Nothing more is sent to that
    provider, bar a request already on the wire.

    A provider whose ONE shared host's robots.txt cannot be read (Workable: ``apply.workable.com``; a board
    fails ``robots_unknown`` and the host is not asked again for an hour) is handled the same way, without the
    wait: when the refusal names a ``Retry-After`` (a ``429`` on robots.txt) that ends inside the budget, the provider
    pauses for it and the guard asks again; otherwise (no ``Retry-After``, a 5xx, a timeout, or a wait past the
    budget) its other boards are skipped at once, ``robots_unknown`` (no ``Retry-After``) or ``rate_limited``
    (one that is too long). A provider whose boards each have their own host (``<token>.recruitee.com``) keeps
    failing board by board: one tenant's robots.txt says nothing about the next.

    A stop set during a pause leaves the board unasked (``cancelled``, so it
    leads the next check). ``clock`` and ``wait`` are seams for tests.
    """

    def __init__(
        self,
        inner: Any,
        stop: threading.Event | None,
        *,
        deadline: float | None = None,
        clock: Callable[[], float] = time.monotonic,
        wait: Callable[[float], object] | None = None,
    ) -> None:
        self._inner = inner
        self._stop = stop if stop is not None else threading.Event()
        self._deadline = deadline
        self._clock = clock
        self._wait = wait if wait is not None else self._stop.wait
        self._lock = threading.Lock()
        self._until: dict[str, float] = {}
        self._streak: dict[str, int] = {}
        self._given_up: dict[str, str] = {}
        self.pauses: dict[str, int] = {}
        self.paused_seconds: dict[str, float] = {}
        self.skipped: dict[str, int] = {}
        #: 0.1.11.12: ``provider:token`` of the boards whose list was cut at its page cap (``BoardFetchStats.partial``).
        self.partial_boards: list[str] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def _hold(self, provider: str) -> None:
        while True:
            if self._stop.is_set():
                raise _PassCancelled()
            with self._lock:
                if provider in self._given_up:
                    self.skipped[provider] = self.skipped.get(provider, 0) + 1
                    raise _ProviderRateLimited(self._given_up[provider])
                left = self._until.get(provider, 0.0) - self._clock()
            if left <= 0:
                return
            self._wait(left)

    def _note(self, provider: str, failure: str | None, retry_after: float | None = None) -> None:
        with self._lock:
            if failure != "http_429":
                if failure is None:
                    self._streak[provider] = 0
                return
            now = self._clock()
            if now < self._until.get(provider, 0.0) or provider in self._given_up:
                return  # a request already on the wire when the pause began: one refusal, one pause
            streak = self._streak.get(provider, 0) + 1
            self._streak[provider] = streak
            if retry_after is not None:
                pause = min(RETRY_AFTER_MAX_SECONDS, max(0.0, retry_after))
            else:
                pause = min(CHECK_BACKOFF_MAX_SECONDS, CHECK_BACKOFF_SECONDS * 2 ** (streak - 1))
            self.pauses[provider] = self.pauses.get(provider, 0) + 1
            if self._deadline is not None and now + pause >= self._deadline:
                self._given_up[provider] = RATE_LIMITED_CODE  # the wait is longer than the pass: its other boards are not asked
                return
            self._until[provider] = now + pause
            self.paused_seconds[provider] = self.paused_seconds.get(provider, 0.0) + pause

    def _robots_unknown(self, provider: str, board_token: str, error: BaseException) -> bool:
        """A board failed ``robots_unknown``: hold its provider when the unreadable robots.txt is its one shared host's.

        ``True`` when the failure was taken here (the provider is paused or given up on).
        """

        host = str(getattr(error, "host", "") or "")
        if not host or board_token.lower() in host:
            return False  # the board's own host: it says nothing about the provider's other boards
        retry_in = getattr(error, "retry_in", None)
        with self._lock:
            if provider in self._given_up:
                return True
            now = self._clock()
            if retry_in is None:
                self._given_up[provider] = ROBOTS_UNKNOWN_SKIP_CODE  # waiting out the hour is not this pass's job
                return True
            if self._deadline is not None and now + retry_in >= self._deadline:
                self._given_up[provider] = RATE_LIMITED_CODE
                return True
            if now >= self._until.get(provider, 0.0):  # one refusal, one pause
                self._until[provider] = now + retry_in
                self.pauses[provider] = self.pauses.get(provider, 0) + 1
                self.paused_seconds[provider] = self.paused_seconds.get(provider, 0.0) + retry_in
            return True

    def fetch_board(self, client: Any, provider: str, board_token: str, config: FindJobsConfig, **kwargs: Any) -> Any:
        self._hold(provider)
        failure: str | None = "error"
        retry_after: float | None = None
        try:
            result = self._inner.fetch_board(client, provider, board_token, config, **kwargs)
            failure = None
            if getattr(getattr(result, "stats", None), "partial", False):
                with self._lock:
                    self.partial_boards.append(f"{provider}:{board_token}")
            return result
        except Exception as exc:  # noqa: BLE001 - nothing is swallowed: the failure code is noted for the back-off, then re-raised
            if getattr(exc, "code", None) == ROBOTS_UNKNOWN_SKIP_CODE and self._robots_unknown(provider, board_token, exc):
                failure = ROBOTS_UNKNOWN_SKIP_CODE  # taken above: not read again as the 429 that left robots.txt unread
            else:
                seen = getattr(client, "last_failure", None)
                failure = seen() if callable(seen) else "error"
                asked = getattr(client, "last_retry_after", None)
                retry_after = asked() if callable(asked) else None
            raise
        finally:
            self._note(provider, failure, retry_after)

    def to_json(self) -> dict[str, object] | None:
        """``{provider: {"pauses", "paused_seconds"}}`` for the providers that pushed back; ``None`` when none did.

        A provider given up on for this pass also carries ``"skipped"`` (its boards not asked) and ``"code"``
        (``rate_limited``, or ``robots_unknown`` for a shared host whose robots.txt could not be read).
        """

        with self._lock:
            if not self.pauses and not self._given_up:
                return None
            found: dict[str, object] = {}
            for provider in sorted({*self.pauses, *self._given_up}):
                entry: dict[str, object] = {
                    "pauses": self.pauses.get(provider, 0),
                    "paused_seconds": round(self.paused_seconds.get(provider, 0.0), 1),
                }
                if provider in self._given_up:
                    entry["skipped"] = self.skipped.get(provider, 0)
                    entry["code"] = self._given_up[provider]
                found[provider] = entry
            return found


def _run_update(
    boards: Sequence[WatchlistEntry],
    *,
    all_boards: Sequence[WatchlistEntry],
    cache: BoardCache,
    index: CompanyIndex,
    client: Any,
    config: FindJobsConfig | None,
    limits: AcquireLimits | None,
    ats: Any,
    on_progress: Callable[[dict[str, object]], None] | None,
    update_id: str | None,
    catalog_counts: Mapping[tuple[str, str], int] | None,
    watchlist_seed: Mapping[str, object] | None,
    full_refresh: bool,
    stop: threading.Event | None,
    trigger: str = TRIGGER_MANUAL,
    tick: Mapping[str, object] | None = None,
    home_root: Path | None = None,
) -> SourcesUpdateResult:
    """Ask exactly ``boards`` (already chosen out of ``all_boards``) and write the snapshot."""

    up_to_date = len(all_boards) - len(boards)
    config = config if config is not None else listing_config()
    limits = limits if limits is not None else AcquireLimits.from_environment()
    stores = _PostingStores(home_root, index=index, cache=cache) if home_root is not None else None
    listener = _Listener(
        update_id=update_id or new_update_id(),
        index=index,
        cache=cache,
        companies={(board.provider.value, board.board_token): board.company for board in boards},
        limits=limits,
        roles=config.roles,
        on_progress=on_progress,
        stores=stores,
    )
    if watchlist_seed is not None:
        listener.watchlist_seeded(watchlist_seed)
    listener.up_to_date = up_to_date
    listener.full_refresh = full_refresh
    listener.trigger = trigger
    listener.tick = dict(tick) if tick is not None else None
    listener.never_checked = _never_checked(cache, all_boards)
    listener.publish(force=True)
    beating = threading.Event()

    def heartbeat() -> None:
        while not beating.wait(HEARTBEAT_INTERVAL_SECONDS / 2):
            listener.beat()

    beater = threading.Thread(target=heartbeat, name="scout-sources-heartbeat", daemon=True)
    beater.start()
    try:
        if stores is not None:
            stores.begin()
        if full_refresh:
            for board in boards:  # a Full refresh redoes the one-time Greenhouse description fill
                cache.clear_content_filled(board.provider.value, board.board_token)
        if ats is None:
            # 0.1.11.8: the product's update asks each board host's robots.txt once a day before its list
            # (``None`` when GIGAI_SCOUT_ROBOTS=0: the test suite's default).
            from .robots_guard import shared_guard

            ats = ATSBoardClients(robots=shared_guard(cache.root))
        listener.robots = getattr(ats, "robots_tally", None)
        clients = _with_fill(ats, _description_gate(config.roles, home_root))
        if callable(getattr(clients, "fetch_board", None)):
            # 0.1.11.8: a manual update backs off like a background check (it used to keep asking at full pace).
            budget = limits.time_budget_seconds
            deadline = time.monotonic() + budget if budget is not None and budget > 0 else None
            clients = listener.backoff = _BackoffClients(clients, stop, deadline=deadline)
        _rows, _failures, summary = _fetch_boards(
            boards,
            ats=clients,
            client=client,
            config=config,
            limits=limits,
            cache=cache,
            progress=listener,  # type: ignore[arg-type]
            started_at=time.monotonic(),
            catalog_counts=catalog_counts,
            stop=stop,
        )
        listener.boards_finished(summary)
        listener.never_checked = _never_checked(cache, all_boards)
        if stores is not None and trigger == TRIGGER_MANUAL:
            watched = {(board.provider.value, board.board_token) for board in all_boards}
            stores.boards_dropped([company_key(ats, slug) for ats, slug in index.keys() if (ats, slug) not in watched])
        if stores is not None:
            # Still ``running`` and the heartbeat still beating: the rest of the catch-up, the deferred text build.
            stores.finish(stop=stop, progress=listener.publish)
        attempted = listener.checked
        if boards and attempted > 0 and up_to_date == 0 and listener.counts.get("failed", 0) == attempted:
            listener.state["status"] = STATUS_FAILED
            listener.state["error"] = {"code": "every_board_failed", "message": "no board could be fetched"}
        elif listener.counts.get("skipped", 0):
            listener.state["status"] = STATUS_PARTIAL
        else:
            listener.state["status"] = STATUS_SUCCEEDED
    except Exception as exc:  # noqa: BLE001 - recorded in the snapshot, then re-raised
        listener.state["status"] = STATUS_FAILED
        listener.state["error"] = {"code": type(exc).__name__.lower(), "message": "the sources update stopped early"}
        listener.state["finished_at"] = index_stamp()
        beating.set()
        if stores is not None:
            stores.finish(work=False)  # only closes this thread's connections (a second call is harmless)
        listener.publish(force=True)
        raise
    finally:
        beating.set()
    listener.state["finished_at"] = index_stamp()
    final = listener.publish(force=True) or listener.snapshot()
    return SourcesUpdateResult(final)


def _stale_boards(
    boards: Sequence[WatchlistEntry],
    cache: BoardCache,
    index: CompanyIndex,
    *,
    stale_after_hours: float,
    now: datetime | None,
) -> list[WatchlistEntry]:
    """The boards an incremental update still has to ask: never checked, checked long ago, or not in the index."""

    moment = datetime.now(timezone.utc) if now is None else now
    cutoff = timedelta(hours=stale_after_hours)
    stamps = cache.load_fetch_index().boards
    indexed = set(index.keys())
    due: list[WatchlistEntry] = []
    for board in boards:
        checked = _parse(stamps.get(f"{board.provider.value}:{board.board_token}"))
        fresh = checked is not None and moment - checked <= cutoff and (board.provider.value, board.board_token) in indexed
        if not fresh:
            due.append(board)
    return due


def _never_checked(cache: BoardCache, boards: Sequence[WatchlistEntry]) -> int:
    """Watchlist boards no update or run has ever asked (no stamp in the rotation index)."""

    stamped = cache.load_fetch_index().boards
    return sum(1 for board in boards if f"{board.provider.value}:{board.board_token}" not in stamped)


def run_sources_update(
    *,
    home_root: Path,
    target: Path,
    client: Any,
    config: FindJobsConfig | None = None,
    limits: AcquireLimits | None = None,
    ats: Any = None,
    on_progress: Callable[[dict[str, object]], None] | None = None,
    update_id: str | None = None,
    force: bool = False,
    full_refresh: bool = False,
    stop: threading.Event | None = None,
) -> SourcesUpdateResult:
    """The whole command for one Scout project: seed, list the watchlist, update.

    Seeds the watchlist from the bundled catalog exactly as an acquire pass
    does (nothing when no setup preferences are saved yet, and nothing new
    when the catalog and the prefs are unchanged), then refreshes every
    active board.
    """

    from ...workpad import resolve_workpad
    from .watchlist import list_active

    home = Path(home_root)
    index = CompanyIndex.for_home(home)
    if not force and snapshot_is_live(index.read_update_summary()):
        raise SourcesUpdateRunningError()
    _import_shipped_snapshot(home, target)
    resolved = resolve_workpad(home_root=home, requested_target=target, gig_id=None, allow_semantic_state=True)
    seed = _Seed()
    _seed_watchlist(resolved, home_root=home, target=target, progress=seed)  # type: ignore[arg-type]
    boards = list_active(home, target, resolved.gig_id)
    return update_sources(
        boards,
        cache=board_cache_for_home(home),
        index=index,
        client=client,
        config=config,
        limits=limits,
        ats=ats,
        on_progress=on_progress,
        update_id=update_id,
        catalog_counts=_catalog_us_counts(),
        watchlist_seed=seed.payload,
        force=force,
        full_refresh=full_refresh,
        stop=stop,
        home_root=home,
    )


def _import_shipped_snapshot(home: Path, target: Path) -> None:
    """First run / stale index: take the shipped metadata snapshot before listing boards (0110-026e).

    Quiet by design: offline, opted out, not published or any failure leaves the update exactly as it was.
    """

    try:
        from .snapshot import maybe_import_snapshot

        maybe_import_snapshot(home, target=target)
    except Exception:  # noqa: BLE001 - the snapshot is an optimisation, never a reason for an update to fail
        return


def read_board_facts(index: CompanyIndex, boards: Sequence[WatchlistEntry]) -> dict[str, BoardFacts]:
    """What the company index says about each of ``boards`` (one file read per indexed board).

    Keyed like the rotation stamps (``"<provider>:<board token>"``); a
    board with no readable index file has no entry.
    """

    indexed = set(index.keys())
    facts: dict[str, BoardFacts] = {}
    for board in boards:
        ats, slug = board.provider.value, board.board_token
        if (ats, slug) not in indexed:
            continue
        entry = index.read(ats, slug)
        if entry is None:
            continue
        live = sum(1 for posting in entry.postings.values() if not posting.removed)
        facts[_board_key(board)] = BoardFacts(live=live, checked_at=entry.checked_at, changed_at=entry.changed_at)
    return facts


def _board_key(board: WatchlistEntry) -> str:
    return f"{board.provider.value}:{board.board_token}"


def plan_refresh_tick(
    boards: Sequence[WatchlistEntry],
    *,
    cache: BoardCache,
    index: CompanyIndex,
    now: datetime | None = None,
) -> tuple[RefreshPlan, list[WatchlistEntry]]:
    """The tick plan for ``boards`` (the whole watchlist) and the boards it asks, busy first."""

    moment = datetime.now(timezone.utc) if now is None else now
    by_key = {_board_key(board): board for board in boards}
    plan = plan_tick(
        list(by_key),
        facts=read_board_facts(index, boards),
        stamps=cache.load_fetch_index().boards,
        now=moment,
        # 0110-029: a quiet board about twice a day, a quarter of them per check.
        slices=CHECK_QUIET_SLICES,
        tick_interval_seconds=CHECK_QUIET_PERIOD_SECONDS / CHECK_QUIET_SLICES,
    )
    return plan, [by_key[key] for key in plan.keys]


def tick_limits(environ: Mapping[str, str] | None = None) -> AcquireLimits:
    """The limits of a background check: a moderate fixed rate and its own budget (0110-029).

    Concurrency is a manual update's (:meth:`AcquireLimits.from_environment`).
    The pace is one request every :data:`CHECK_MIN_INTERVAL_SECONDS` to each
    provider, unless the environment names the polite interval itself
    (``GIGAI_SCOUT_ATS_MIN_INTERVAL_SECONDS``: that value is used) or a
    spread (:data:`TICK_SPREAD_ENV`: the requests are spread over that long,
    ``0`` for the polite maximum).
    """

    env = os.environ if environ is None else environ
    base = AcquireLimits.from_environment(env)
    raw = env.get(TICK_SPREAD_ENV)
    if raw is not None and raw.strip():
        try:
            spread: float | None = float(raw)
        except ValueError:
            spread = None
        else:
            if spread <= 0:
                return replace(base, spread_seconds=None, time_budget_seconds=TICK_BUDGET_SECONDS)
            return replace(base, spread_seconds=spread, time_budget_seconds=TICK_BUDGET_SECONDS)
    interval = base.min_request_interval_seconds if (env.get(ATS_MIN_INTERVAL_ENV) or "").strip() else CHECK_MIN_INTERVAL_SECONDS
    return replace(base, min_request_interval_seconds=interval, spread_seconds=None, time_budget_seconds=CHECK_BUDGET_SECONDS)


def run_refresh_tick(
    home_root: Path,
    target: Path,
    *,
    client: Any,
    now: datetime | None = None,
    stop_event: threading.Event | None = None,
    config: FindJobsConfig | None = None,
    limits: AcquireLimits | None = None,
    ats: Any = None,
    on_progress: Callable[[dict[str, object]], None] | None = None,
    update_id: str | None = None,
) -> SourcesUpdateResult:
    """Plan and run ONE background refresh tick, on the calling thread.

    Seeds and lists the watchlist as a manual update does, picks this
    tick's boards (``refresh_plan.plan_tick``: every busy board and one
    slice of the quiet ones), and asks them spread over the tick
    (:func:`tick_limits` unless ``limits`` is given). The snapshot is the
    same file a manual update writes, with ``trigger: "auto"`` and the plan
    in ``tick``; ``boards.up_to_date`` counts the watchlist boards this tick
    left alone.

    One update at a time: raises :class:`SourcesUpdateRunningError` when an
    update (manual or a tick) is live, and claims the snapshot under the
    same lock :func:`start_background_update` uses, so a manual start and a
    tick can never both begin. Setting ``stop_event`` ends the tick between
    boards: ``partial``, ``cancelled: true``. A manual Full refresh started
    in this process sets it too (:func:`start_background_update`). No thread
    is started here.
    """

    home = Path(home_root)
    index = CompanyIndex.for_home(home)
    update_id = update_id or new_update_id()
    stop_event = stop_event if stop_event is not None else threading.Event()
    live = _LiveTick(stop_event)
    with _START_LOCK:
        if snapshot_is_live(index.read_update_summary()):
            raise SourcesUpdateRunningError()
        index.write_update_summary({**_blank_snapshot(update_id, STATUS_RUNNING), "trigger": TRIGGER_AUTO})
        _LIVE_TICKS[index.root] = live
    try:
        return _run_claimed_tick(
            home,
            target,
            index=index,
            client=client,
            now=now,
            stop_event=stop_event,
            config=config,
            limits=limits,
            ats=ats,
            on_progress=on_progress,
            update_id=update_id,
        )
    finally:
        if _LIVE_TICKS.get(index.root) is live:
            del _LIVE_TICKS[index.root]
        live.settled.set()


def _run_claimed_tick(
    home: Path,
    target: Path,
    *,
    index: CompanyIndex,
    client: Any,
    now: datetime | None,
    stop_event: threading.Event,
    config: FindJobsConfig | None,
    limits: AcquireLimits | None,
    ats: Any,
    on_progress: Callable[[dict[str, object]], None] | None,
    update_id: str,
) -> SourcesUpdateResult:
    """The tick itself, once :func:`run_refresh_tick` holds the snapshot."""

    from ...workpad import resolve_workpad
    from .watchlist import list_active

    try:
        resolved = resolve_workpad(home_root=home, requested_target=target, gig_id=None, allow_semantic_state=True)
        seed = _Seed()
        _seed_watchlist(resolved, home_root=home, target=target, progress=seed)  # type: ignore[arg-type]
        watchlist = list_active(home, target, resolved.gig_id)
        cache = board_cache_for_home(home)
        plan, boards = plan_refresh_tick(watchlist, cache=cache, index=index, now=now)
    except Exception as exc:  # noqa: BLE001 - release the claimed snapshot, then re-raise
        failed = _blank_snapshot(
            update_id,
            STATUS_FAILED,
            error={"code": getattr(exc, "code", type(exc).__name__.lower()), "message": "the sources refresh could not run"},
        )
        try:
            index.write_update_summary({**failed, "trigger": TRIGGER_AUTO})
        except OSError:
            pass
        raise
    return _run_update(
        boards,
        all_boards=watchlist,
        cache=cache,
        index=index,
        client=client,
        config=config,
        limits=limits if limits is not None else tick_limits(),
        ats=ats,
        on_progress=on_progress,
        update_id=update_id,
        catalog_counts=_catalog_us_counts(),
        watchlist_seed=seed.payload,
        full_refresh=False,
        stop=stop_event,
        trigger=TRIGGER_AUTO,
        tick=plan.to_json(),
        home_root=home,
    )


class _Seed:
    """Catches what ``_seed_watchlist`` reports (it writes to a run's progress otherwise)."""

    def __init__(self) -> None:
        self.payload: dict[str, object] | None = None

    def watchlist_seeded(self, payload: Mapping[str, object]) -> None:
        self.payload = dict(payload)


def _blank_snapshot(update_id: str, status: str, *, error: Mapping[str, object] | None = None) -> dict[str, object]:
    stamp = index_stamp()
    return {
        "update_id": update_id,
        "status": status,
        "started_at": stamp,
        "finished_at": None if status == STATUS_RUNNING else stamp,
        "updated_at": stamp,
        "pid": os.getpid(),
        "roles": [],
        "limits": None,
        "error": dict(error) if error is not None else None,
        "elapsed_seconds": 0.0,
        "boards": {"total": 0, "done": 0, "checked": 0, "fetched": 0, "cached": 0, "failed": 0, "skipped": 0, "never_checked": None, "up_to_date": 0},
        "full_refresh": False,
        "trigger": TRIGGER_MANUAL,
        "tick": None,
        "cancelled": False,
        "backoff": None,
        "failures": {"total": 0, "codes": {}, "boards": []},
        "companies": {"checked": 0, "indexed": 0, "updated": 0, "untouched": 0, "unreadable": 0, "with_new": 0, "with_changes": 0},
        "postings": {"new": 0, "changed": 0, "removed": 0, "live": 0},
        "requests": 0,
        "requests_by_board": {},
        "remaining": 0,
        "rotation": None,
        "watchlist_seed": None,
        "stores": None,
        "catch_up": None,
        "summary": UpdateTotals().summary_line(),
    }


_START_LOCK = threading.Lock()


class _LiveTick:
    """A tick running in this process: how to stop it, and when it has settled its snapshot."""

    def __init__(self, stop: threading.Event) -> None:
        self.stop = stop
        self.settled = threading.Event()


#: The tick this process is running, by company-index root (one per home).
_LIVE_TICKS: dict[Path, _LiveTick] = {}


def _yield_tick(index: CompanyIndex) -> bool:
    """Stop the tick this process runs on ``index`` and wait for its final snapshot; ``False`` if none did."""

    live = _LIVE_TICKS.get(index.root)
    if live is None:
        return False
    live.stop.set()
    return live.settled.wait(TICK_YIELD_TIMEOUT_SECONDS)


def start_background_update(
    *,
    home_root: Path,
    target: Path,
    client_factory: Callable[[], Any],
    config: FindJobsConfig | None = None,
    limits: AcquireLimits | None = None,
    force: bool = False,
    full_refresh: bool = False,
    on_finished: Callable[[dict[str, object]], None] | None = None,
) -> str:
    """Start :func:`run_sources_update` on a daemon thread; return its ``update_id``.

    The same shape as the API's discovery run: the caller gets an id at
    once and polls :func:`read_status`. The ``running`` snapshot is written
    before this returns, so a status read straight after the start already
    sees it. Raises :class:`SourcesUpdateRunningError` when an update is
    live, unless ``force``.

    A Full refresh wins over a background tick: when the live update is a
    tick this process runs, the tick is stopped (it ends ``partial``,
    ``cancelled``) and this update starts once it has settled. A plain
    (incremental) start is still refused while a tick runs: the tick is
    already doing that work, and its progress is what the status shows.
    """

    home = Path(home_root)
    index = CompanyIndex.for_home(home)
    update_id = new_update_id()
    with _START_LOCK:
        if not force and snapshot_is_live(index.read_update_summary()):
            if not (full_refresh and _yield_tick(index)) or snapshot_is_live(index.read_update_summary()):
                raise SourcesUpdateRunningError()
        index.write_update_summary(_blank_snapshot(update_id, STATUS_RUNNING))

    def run() -> None:
        final: dict[str, object]
        try:
            client = client_factory()
            try:
                result = run_sources_update(
                    home_root=home,
                    target=target,
                    client=client,
                    config=config,
                    limits=limits,
                    update_id=update_id,
                    force=True,  # the live snapshot is this update's own
                    full_refresh=full_refresh,
                )
            finally:
                close = getattr(client, "close", None)
                if callable(close):
                    close()
            final = result.to_json()
        except Exception as exc:  # noqa: BLE001 - nothing else observes this thread: record the failure
            print(f"scout sources update: failed ({type(exc).__name__})", file=sys.stderr)
            current = index.read_update_summary()
            if current is not None and current.get("update_id") == update_id and current.get("status") == STATUS_FAILED:
                final = dict(current)
            else:
                final = _blank_snapshot(
                    update_id,
                    STATUS_FAILED,
                    error={"code": getattr(exc, "code", type(exc).__name__.lower()), "message": "the sources update could not run"},
                )
                try:
                    index.write_update_summary(final)
                except OSError:
                    pass
        if on_finished is not None:
            on_finished(final)

    threading.Thread(target=run, name="scout-sources-update", daemon=True).start()
    return update_id


def read_status(home_root: Path, *, now: datetime | None = None) -> dict[str, object]:
    """``{"running", "update", "index", "excluded"}``: what ``GET /api/sources/update`` and the CLI report."""

    index = CompanyIndex.for_home(Path(home_root))
    snapshot = index.read_update_summary()
    update = settled_snapshot(snapshot, now=now)
    return {
        "schema_version": SOURCES_UPDATE_STATUS_SCHEMA,
        "running": snapshot_is_live(snapshot, now=now),
        "update": update,
        "index": index_summary(index, snapshot, now=now),
        # 0.1.11.12: the boards GigAI does not read (``excluded_boards``), as the last update saw the list, or the
        # shipped list before any update has run: ``sources status`` names them either way.
        "excluded": update["excluded"] if isinstance(update, dict) and isinstance(update.get("excluded"), list) else excluded_boards_json(),
    }


__all__ = [
    "CATCH_UP_COMPANIES_PER_BOARD",
    "CHECK_BACKOFF_MAX_SECONDS",
    "CHECK_BACKOFF_SECONDS",
    "CHECK_BUDGET_SECONDS",
    "CHECK_MIN_INTERVAL_SECONDS",
    "HEARTBEAT_INTERVAL_SECONDS",
    "HEARTBEAT_TIMEOUT_SECONDS",
    "SNAPSHOT_INTERVAL_SECONDS",
    "SOURCES_UPDATE_STATUS_SCHEMA",
    "STATUS_FAILED",
    "STATUS_INTERRUPTED",
    "STATUS_PARTIAL",
    "STATUS_RUNNING",
    "STATUS_SUCCEEDED",
    "TICK_BUDGET_SECONDS",
    "TICK_INTERVAL_SECONDS",
    "TICK_SPREAD_ENV",
    "TICK_SPREAD_SECONDS",
    "TICK_YIELD_TIMEOUT_SECONDS",
    "TRIGGER_AUTO",
    "TRIGGER_MANUAL",
    "SourcesUpdateError",
    "SourcesUpdateResult",
    "SourcesUpdateRunningError",
    "board_cache_for_home",
    "default_http_client",
    "index_summary",
    "listing_config",
    "load_effective_config",
    "new_update_id",
    "plan_refresh_tick",
    "read_board_facts",
    "read_status",
    "run_refresh_tick",
    "run_sources_update",
    "settled_snapshot",
    "snapshot_is_live",
    "start_background_update",
    "tick_limits",
    "update_sources",
]
