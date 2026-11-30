"""0110-007: the routes an agent uses to find its way around -- ``GET /api``, ``GET /api/openapi.json``,
``GET /llms.txt`` -- and ``GET /api/jobs?url=``, one job with everything known about it.

The first three answer from ``openapi.py``'s route table. ``GET /api/jobs`` is read only: it calls
no model and no network, only the stores the UI's job page already reads, and it takes one
posting URL (raw or normalized; a pasted job's ``text:sha256:...`` identity works too). It joins:

* the newest run that acquired the posting (its row: posting with text, rank, work-mode fit,
  H-1B) and the ids of every run that did;
* every assessment of the job -- the run's own, the one carried forward, the JOB's one stored
  assessment and a pasted resume's -- with the requirement matrix and questions;
* ``open_questions``: the questions the job's assessment asks that no stored answer covers yet;
* the stored tailored resumes (ids and links, not their text);
* ``job_state`` with the events it accepts next, and the job's application events;
* ``links``: the calls that act on the job (assess, pick, the agent's brief, suggestions, PDF, mark applied).

0.1.11.9 (one job, one assessment): a role is a TAG. ``tags`` lists the active roles whose saved
search found the job, best first, each with its own rank score. The top-level ``job_state``,
``rank`` and ``open_questions`` are the JOB's: from its one stored assessment (the run's own only
while nothing is stored), ``rank`` the best tag's score. No link carries a ``profile_id`` (a pasted
resume's keep ``ephemeral``, which is not a role). Until 0.1.11.9 they were the newest assessment's
role's, the questions were the union across roles, and following ``links.pick`` / ``brief`` /
``suggestions`` guessed a role. ``ambiguous_applied_resume`` is ``null``, or (a job the stores
migration found applied with a stored resume under more than one role, so the PDF that was sent
cannot be told) ``{"resumes": N, "text": "..."}``: every one of those resumes is kept.

0110-039: each ``source: "quick"`` assessment carries ``basis_stale`` (true | false) and, when
true, ``basis_stale_reason``: whether it was made with what its profile would be assessed with
now (``assessment_basis``); ``job_state.assessment_stale`` carries the same reason when that
assessment gives the state. Derived on read; a run's own assessments carry neither.

0110-10-03 (d): a job no run acquired is joined to its INDEX posting by its identity alone (the
posting's URL, whatever host it is on: a Greenhouse board embedded in a company's own site has
``https://www.<company>/jobs?gh_jid=<id>``). ``posting`` then has the index's location, work mode
and stated pay, ``rank`` the stored rank score, ``work_mode_fit`` and ``h1b`` what a run's row
has, and ``index_posting`` is the Jobs grid's own row for it (``GET /api/postings``). Each
assessment also says its ``minor_gaps`` and ``rows_not_shown`` (``requirement_weights``).

``404 not_found`` when no run, quick assessment, tailored resume, application event or index
posting names the job; ``422`` for a missing/blank/unparseable ``url`` or an unknown query key (naming the allowed one).
"""

from __future__ import annotations

from http import HTTPStatus
import logging
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from gigai_core.canonical import parse_json_bytes
from ... import story_bank
from ...question_ids import normalize_question_id
from ...quick_assess import QuickAssessError
from ...red_flags import red_flags_json, stored_declared
from ...requirement_weights import minor_gap_text, minor_gaps
from ..contracts import AcquireOutput, FindJobsContractError
from ..job_state import JobStateSources, is_text_identity, normalize_job_identity
from . import openapi

JOB_RESPONSE_SCHEMA = "scout-job-response:1"
_logger = logging.getLogger("gigai.scout.server")


def _has_profiles(resolved) -> bool:
    from ... import profile_records

    try:
        return bool(profile_records.list_profiles(resolved))
    except Exception:  # noqa: BLE001 - unreadable profiles: treat the gig as profile-less
        return False


def _link(method: str, path: str, body: dict[str, object] | None = None) -> dict[str, object]:
    link: dict[str, object] = {"method": method, "path": path}
    if body is not None:
        link["body"] = body
    return link


def _weights(result: dict[str, object], declared: frozenset[str]) -> dict[str, object]:
    """0110-10-03: what an assessment's rows weigh, derived on read: the minor gaps (named, and as one line), the rows not shown,
    and (dossier-C) up to three red flags beside the fit: location, a language the resume lacks, level."""

    matrix = result.get("matrix")
    gaps = minor_gaps(matrix) if isinstance(matrix, list) else []
    flags = red_flags_json(matrix, declared) if isinstance(matrix, list) else []
    return {"minor_gaps": gaps, "minor_gap_text": minor_gap_text(gaps), "rows_not_shown": result.get("rows_not_shown", 0), "red_flags": flags}


def _run_assessment_entry(run_id: str, source: str, profile_id: str | None, assessment: dict[str, object], declared: frozenset[str]) -> dict[str, object]:
    body = {key: value for key, value in assessment.items() if key != "posting"}
    return {"source": source, "run_id": run_id, "profile_id": profile_id, **body, **_weights(body, declared)}


def _index_join(home_root: Path, target: Path, identity: str, *, profile_id: str | None, basis) -> dict[str, object] | None:
    """What the index holds for a job no run acquired (0110-10-03 d): its posting, rank score, work-mode fit and H-1B.

    The same facts a run's row carries, read from the posting read model and
    the index by the job identity. Display only: any part that cannot be read
    is left out, and ``None`` means the index does not hold the job.
    ``basis`` is the request's ``assessment_basis.BasisCheck``: the profile's
    work mode and area come from its kept settings read (the one an
    assessment's ``basis_stale`` uses), not from another read of the profiles.
    """

    from ..contracts import ATSProvider, WorkMode, WorkModePreference
    from ...scout_new import posting_dates
    from ..job_source import index_job
    from ..work_mode import derive_work_mode, work_mode_fit

    del profile_id  # 0.1.11.9: a role selects nothing; the row is the job's best tag's
    found = index_job(home_root, target, identity)
    if found is None:
        return None
    row, text = found.row, found.text
    posting: dict[str, object] = {
        "job_identity": identity, "normalized_url": identity, "source_url": identity, "fetch_kind": "ats_board",
        "provider": found.provider, "board_token": found.board_token,
        "first_seen": row.first_seen, "removed_at": row.removed_at,  # type: ignore[attr-defined]
        **posting_dates(row, text),  # 0110-10-14: the board's dates, what they mean, and when Scout first stored the posting
    }
    fit: dict[str, object] | None = None
    if text is not None:
        posting.update({
            "source_url": text.url, "title": text.title, "company": text.company, "location": text.location,  # type: ignore[attr-defined]
            "work_mode": text.work_mode, "salary": text.salary, "text": text.text,  # type: ignore[attr-defined]
        })
        try:
            current = basis.current(row.profile_id)  # type: ignore[attr-defined]
            if current is not None:
                # The board's own field when the mode is not what the location text and the posting body alone say.
                stated = text.work_mode  # type: ignore[attr-defined]
                board = WorkMode(stated) if derive_work_mode(text.location, None, text.text).mode != stated and stated in {mode.value for mode in WorkMode} else None  # type: ignore[attr-defined]
                shaped = type("_Posting", (), {"location": text.location, "work_mode": board, "text": text.text})()  # type: ignore[attr-defined]
                wanted = type("_Wanted", (), {"effective_work_mode": WorkModePreference(current.work_mode or "any"), "location": current.location})()
                fit = work_mode_fit(shaped, wanted).to_json()  # type: ignore[arg-type]
        except Exception:  # noqa: BLE001 - display-only: no fit beats a failed read
            _logger.exception("job %s: work-mode fit could not be derived from the index", identity)
    h1b: dict[str, object] | None = None
    try:
        from .runs import _catalog_h1b_index

        aggregate = _catalog_h1b_index().get((ATSProvider(found.provider), found.board_token.lower()))
        h1b = None if aggregate is None else aggregate.to_json()
    except Exception:  # noqa: BLE001 - display-only: the catalog join never breaks the read
        h1b = None
    score = row.rank_score  # type: ignore[attr-defined]
    return {
        "posting": posting,
        # The read model keeps the score alone (its reasons are the rank cache's): said as such, never as a run's rank line.
        "rank": None if score is None else {"normalized_url": identity, "score": score, "profile_id": row.profile_id, "source": "posting_index"},  # type: ignore[attr-defined]
        "work_mode_fit": fit,
        "h1b": h1b,
        "index_posting": found.grid,
        "rows": found.rows,
    }


AMBIGUOUS_RESUME_TEXT = (
    "You applied to this job when it had a resume under more than one role, so Scout cannot tell which PDF you sent: "
    "all of them are kept, and the one shown is the last stored before you applied."
)


def ambiguous_applied_resume(home_root: Path, target: Path, identity: str) -> dict[str, object] | None:
    """0.1.11.9: what the stores migration recorded for an applied job whose sent PDF cannot be told, or ``None``.

    Read from ``<home>/scout/job-stores-migration.json`` (``job_store_migration``'s record) when it is there: one
    small file, no store is scanned. A home that was not migrated has no record and answers ``None``. Display only:
    never raises. The answer holds a count and one fixed sentence, never a path.
    """

    import json

    from ...job_store_layout import job_digest
    from ...job_store_migration import RECORD_SCHEMA, record_path
    from ..discovery.storage import project_id

    try:
        path = record_path(Path(home_root))
        if path.is_symlink() or not path.is_file():
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or raw.get("schema_version") != RECORD_SCHEMA:
            return None
        entry = raw["projects"][project_id(Path(home_root), Path(target))]["jobs"][job_digest(identity)]["ambiguous_applied_resume"]
        resumes = entry["resumes"]
    except Exception:  # noqa: BLE001 - display only: no record, another project's, or a shape this build does not know
        return None
    if not isinstance(resumes, list) or len(resumes) < 2:
        return None
    return {"resumes": len(resumes), "text": AMBIGUOUS_RESUME_TEXT}


def job_tags(resolved, rows) -> list[dict[str, object]]:  # noqa: ANN001 - the gig, and the read model's rows of one job
    """0.1.11.9: the roles that tag a job (``scout_new.tags_json``) with their names. Display only: ids when the
    roles cannot be read."""

    from ... import profile_records
    from ...scout_new import tags_json

    try:
        labels = {record.profile_id: record.label for record in profile_records.list_profiles(resolved)}
    except Exception:  # noqa: BLE001 - the tags still say which roles, by id
        labels = {}
    return tags_json(list(rows), labels)


def job_quick_assessments(home_root: Path, target: Path, identity: str) -> list:
    """What is stored for this one job, newest first: the JOB's assessment (0.1.11.9: one, whichever role asked) and a
    pasted resume's.  The store's own two file reads (``quick_assess.job_quick_assessments``); until 0.1.11.9 every
    folder of the store was one resume identity's and each was looked in."""

    from ...quick_assess import job_quick_assessments as stored

    try:
        return list(stored(Path(home_root), Path(target), identity))
    except QuickAssessError:
        raise
    except Exception as exc:  # noqa: BLE001 - any failure to name the project's folder is "not bound", as the listing says it
        raise QuickAssessError("target_unavailable", "this folder is not bound to a GigAI project") from exc


def job_tailored_resumes(home_root: Path, target: Path, identity: str) -> list:
    """The stored tailored resume for this one job (and a pasted resume's): ``list_tailored_resumes(job_identity=...)``'s answer."""

    from ...tailored_resume import list_tailored_resumes

    return list(list_tailored_resumes(Path(home_root), Path(target), job_identity=identity))


def _quick_entry(item, basis, declared: frozenset[str]) -> dict[str, object]:
    note = {} if item.requirements_note is None else {"requirements_note": item.requirements_note}  # GUARDFIX
    return {
        "source": "quick",
        "run_id": None,
        "profile_id": item.resume.profile_id or "ephemeral",
        "created_at": item.created_at,
        "updated_at": item.updated_at or item.created_at,
        **basis.served(item),
        **note,
        **item.result.to_json(),
        **_weights(item.result.to_json(), declared),
    }


class AgentRoutesMixin:
    """``Handler`` mixin: ``GET /api``, ``GET /api/openapi.json``, ``GET /llms.txt``, ``GET /api/jobs``."""

    def _handle_get_api_index(self) -> None:
        self._write_json(HTTPStatus.OK, openapi.index_document())

    def _handle_get_openapi(self) -> None:
        from .server import _gigai_version

        self._write_json(HTTPStatus.OK, openapi.openapi_document(version=_gigai_version()))

    def _handle_get_llms(self) -> None:
        self._write_bytes(HTTPStatus.OK, "text/plain; charset=utf-8", openapi.llms_text().encode("utf-8"))

    # ------------------------------------------------------------------ GET /api/jobs

    def _runs_with_posting(self, resolved, identity: str) -> list[tuple[str, str]]:
        """``(run_id, outcome)`` of every run whose sealed acquire output holds the posting, newest first."""

        from ....journal import JournalArtifactMissingError, read_committed_artifact
        from .runs_list import _run_ids_newest_first

        found: list[tuple[str, str]] = []
        for run_id in _run_ids_newest_first(resolved):
            try:
                raw, _commit = read_committed_artifact(
                    workpad=resolved.path,
                    project_id=resolved.project_id,
                    gig_id=resolved.gig_id,
                    path=f"runs/{run_id}/outputs/acquire.json",
                )
                output = AcquireOutput.from_json(parse_json_bytes(raw))
            except (JournalArtifactMissingError, ValueError, FindJobsContractError):
                continue
            for row in output.rows:
                if identity in (row.posting.normalized_url, row.posting.url):
                    found.append((run_id, row.outcome.value))
                    break
        return found

    def _handle_get_job(self) -> None:
        query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        unknown = set(query) - {"url"}
        if unknown:
            self._error(HTTPStatus.UNPROCESSABLE_ENTITY, "unknown_key", f"unknown query field(s): {sorted(unknown)}")
            return
        raw_url = (query.get("url") or [""])[-1].strip()
        if not raw_url:
            self._error(HTTPStatus.UNPROCESSABLE_ENTITY, "invalid_value", "url must be the posting URL (raw or normalized)")
            return
        try:
            identity = normalize_job_identity(raw_url)
        except FindJobsContractError:
            self._error(HTTPStatus.UNPROCESSABLE_ENTITY, "invalid_value", "url must be a posting URL")
            return
        backend = self._backend
        target = getattr(backend, "target", None)
        if target is None:
            self._error(HTTPStatus.NOT_FOUND, "target_unavailable", "a target path is required")
            return
        home_root = backend.home_root

        # 0.1.11.4 R1: is the posting still open? One request at most (none for a row already removed, none within the
        # hour); a closed one is marked removed before the job is read, so the read below serves it as removed.
        # 7b: an open posting stored under the company's own URL is asked once more, at that URL (`company_page`).
        from ..posting_live import CLOSED, JobLiveness, job_liveness

        live = job_liveness(home_root, target, identity, company_page=True)
        try:
            body = self._job_aggregate(identity, home_root=home_root, target=target)
        except QuickAssessError as exc:
            self._error(HTTPStatus.NOT_FOUND if exc.code == "target_unavailable" else HTTPStatus.CONFLICT, exc.code, str(exc))
            return
        if body is None:
            self._error(HTTPStatus.NOT_FOUND, "not_found", "no run, assessment or tailored resume names that job")
            return
        removed_at = (body.get("posting") or {}).get("removed_at")  # type: ignore[union-attr]
        if removed_at and not live.closed and not body.get("index_posting"):
            # FB1: a posting the company index marks removed is closed whatever one request said (the read model's own
            # rows are marked by ``job_liveness`` itself).
            live = JobLiveness(CLOSED, closed_at=removed_at)  # type: ignore[arg-type]
        body["liveness"] = live.to_json()
        self._write_json(HTTPStatus.OK, body)

    def _job_tags(self, identity: str, resolved, *, home_root: Path, target: Path) -> list[dict[str, object]]:  # noqa: ANN001
        """The roles that tag a job a run also acquired (no index join was made for it): the stored rows, read only."""

        from ..job_source import index_job

        if is_text_identity(identity):
            return []
        found = index_job(home_root, target, identity)
        return [] if found is None else job_tags(resolved, found.rows)

    def _job_aggregate(self, identity: str, *, home_root: Path, target: Path) -> dict[str, object] | None:
        from ....workpad import resolve_workpad

        try:
            resolved = resolve_workpad(home_root=home_root, requested_target=target, gig_id=None, allow_semantic_state=True)
        except Exception:  # noqa: BLE001 - an unbound folder simply has no runs; the stores below say the rest
            resolved = None

        run_hits = self._runs_with_posting(resolved, identity) if resolved is not None else []
        # 0.1.10.11 S4: this job's one file per resume identity, by its key; never a listing of every stored file.
        quick_items = job_quick_assessments(home_root, target, identity)
        tailored_items = job_tailored_resumes(home_root, target, identity)
        # dossier-C: the master's declared languages, read once a request (``stored_master`` keeps it per journal head).
        declared = stored_declared(home_root, target) if (run_hits or quick_items) else frozenset()

        posting: dict[str, object] | None = None
        row: dict[str, object] = {}
        run_assessments: list[dict[str, object]] = []
        joins = None
        if run_hits:
            try:
                latest_run = run_hits[0][0]
                run_resolved, view, joins = self._run_view(latest_run)
                from .run_reads import posting_detail, posting_rows, run_profile_id as profile_of_run

                url = next(
                    (
                        entry.posting.normalized_url
                        for entry in view.rows
                        if identity in (entry.posting.normalized_url, entry.posting.url)
                    ),
                    identity,
                )
                # 0110-037: the run's own profile, not the one selected now. Its
                # assessments' questions are answered and matched below from THAT
                # profile's story bank (sharing rules unchanged).
                run_profile_id = profile_of_run(view.evidence, run_resolved)
                rows = posting_rows(view, url)
                if rows is not None:
                    self._join_row_fields(rows, resolved=run_resolved, view=view, joins=joins)
                    detail = posting_detail(latest_run, rows)
                    row = detail["row"]  # type: ignore[assignment]
                    posting = row.get("posting")  # type: ignore[assignment]
                    if detail["assessment"] is not None:
                        run_assessments.append(_run_assessment_entry(latest_run, "run", run_profile_id, detail["assessment"], declared))  # type: ignore[arg-type]
                    if detail["carried_forward"] is not None:
                        carried = detail["carried_forward"]
                        result = carried.get("result") if isinstance(carried, dict) else None  # type: ignore[union-attr]
                        if isinstance(result, dict):
                            run_assessments.append(_run_assessment_entry(latest_run, "carried_forward", run_profile_id, result, declared))
            except Exception:  # noqa: BLE001 - a run that cannot be read must not hide the stores below
                _logger.exception("job %s: the newest run could not be read", identity)

        if posting is None and quick_items:
            job = quick_items[0].job.to_json()
            job.pop("text", None)
            job["text"] = quick_items[0].posting_text
            posting = job

        sources = JobStateSources(
            home_root=home_root, target=target, resolved=resolved, events=getattr(joins, "events", None)
        )
        # 0110-10-03 (d): no run row -> the index posting, by the job identity (a company-site URL too).
        index: dict[str, object] | None = None
        if not row and not is_text_identity(identity):
            index = _index_join(home_root, target, identity, basis=sources.basis, profile_id=None)
        if index is not None:
            held: dict[str, object] = index["posting"]  # type: ignore[assignment]
            if posting is None:
                posting = held
            else:
                # The assessment's own posting stays; the index fills what it lacks (a page scrape has no location or pay).
                posting = {**posting, **{key: value for key, value in held.items() if posting.get(key) in (None, "") and value not in (None, "")}}
            row = {key: index[key] for key in ("rank", "work_mode_fit", "h1b") if index[key] is not None}

        # FB1: a posting no profile holds (and no run, assessment or index join named) is still in the company index:
        # a job page opened by its address always resolves. Its description is not stored (``text`` is null).
        if posting is None and not is_text_identity(identity):
            from ..job_source import company_index_job

            posting = company_index_job(home_root, identity)

        events = [dict(item) for item in sources.events_for(identity)] if resolved is not None else []
        if posting is None and not run_hits and not quick_items and not tailored_items and not events:
            return None

        # 0.1.11.9: the JOB's one stored assessment (a pasted resume's has no role and is not the job's).
        job_item = next((item for item in quick_items if item.resume.profile_id), None)
        quick_entries = [(item, _quick_entry(item, sources.basis, declared)) for item in quick_items]
        job_entry = next((entry for item, entry in quick_entries if item is job_item), None) if job_item is not None else None
        assessments = [*run_assessments, *(entry for _item, entry in quick_entries)]
        # 0.1.10.7 C: every assessment's questions are answered by the USER's
        # answers, whichever profile asked (one read, only when there is a question).
        entries: tuple[story_bank.BankEntry, ...] | None = None
        answers: dict[str, object] = {}
        open_questions: list[dict[str, object]] = []
        answered: dict[str, dict[str, object]] = {}
        bank_suggestions: list[dict[str, object]] = []
        seen: set[str] = set()
        for entry in assessments:
            if entries is None and entry.get("structured_questions"):
                try:
                    entries = story_bank.read_bank(home_root=home_root, target=target, with_jobs=False)
                except Exception:  # noqa: BLE001 - an unreadable bank answers nothing
                    entries = ()
                answers = {item.question_id: item for item in entries}
            for question in entry.get("structured_questions") or []:  # type: ignore[union-attr]
                normalized = normalize_question_id(str(question["question_id"]))  # type: ignore[index]
                prior = answers.get(normalized)
                if prior is not None:
                    text = getattr(prior, "question", None) or getattr(prior, "prompt", "")
                    answered[normalized] = {"question_id": normalized, "prompt": text, "answer": prior.answer}  # type: ignore[attr-defined]
                elif normalized not in seen and (job_entry is None or entry is job_entry):
                    # 0.1.11.9: what is OPEN is what the job's one assessment asks (a run's own only while nothing is stored).
                    seen.add(normalized)
                    open_questions.append(dict(question))  # type: ignore[arg-type]
                    bank_suggestions.extend(story_bank.suggestions_for([question], entries or ()))  # type: ignore[list-item]

        # 0.1.11.9: the state is the JOB's, from its one stored assessment; the role on it is recorded, not chosen.
        profile_id = job_item.resume.profile_id if job_item is not None else getattr(getattr(joins, "profile", None), "profile_id", None)
        # (A run's row carries the state already: the run's joins read the same one stored assessment, with the run's posting text.)
        state = row.get("job_state") if isinstance(row.get("job_state"), dict) else None
        if state is None:
            try:
                state = sources.state_for(identity, profile_id=profile_id, quick=job_item).to_json()
            except Exception:  # noqa: BLE001 - display-only: no state beats a failed read
                _logger.exception("job %s: state could not be derived", identity)
                state = None

        def named(item) -> dict[str, object]:  # noqa: ANN001 - a stored resume
            """What names a stored resume in a link: the job alone (0.1.11.9); ``ephemeral`` too for a pasted resume's."""

            pasted = {} if item.resume.profile_id else {"profile_id": "ephemeral"}
            return {**pasted, "job_identity": item.job.job_identity}

        tailored = [
            {
                "profile_id": item.resume.profile_id or "ephemeral",
                "job_identity": item.job.job_identity,
                "company": item.job.company,
                "title": item.job.title,
                "created_at": item.created_at,
                "updated_at": item.updated_at,
                "links": {
                    "pdf": _link("POST", "/api/tailored-resumes/pdf", named(item)),
                    "line": _link("PUT", "/api/tailored-resumes/lines", {**named(item), "updated_at": item.updated_at, "line_id": "<L id from the resume>", "use": "original"}),
                    "resume": _link("GET", "/api/tailored-resumes?" + ("" if item.resume.profile_id else "profile_id=ephemeral&") + f"job_identity={quote(item.job.job_identity, safe='')}"),
                },
            }
            for item in tailored_items
        ]
        tags = job_tags(resolved, index["rows"]) if index is not None else self._job_tags(identity, resolved, home_root=home_root, target=target)  # type: ignore[arg-type]
        if index is not None and isinstance(index["index_posting"], dict):
            index["index_posting"]["tags"] = tags  # the grid's own row, with the roles' names

        source_url = identity if not is_text_identity(identity) else None
        assess_job = {"job_url": source_url} if source_url else {"text": "<the pasted posting text>"}
        next_events = list(state["next_events"]) if isinstance(state, dict) else []  # type: ignore[index]
        links: dict[str, object] = {
            "self": _link("GET", f"/api/jobs?url={quote(identity, safe='')}"),
            "assess": _link("POST", "/api/assess", {"job": assess_job}),
            # 0.1.11 N5 (SPEC 4.4): no model rewrites a resume. The job's resume is picked; an agent reads the brief (two parts) and the suggestions.
            "pick": _link("POST", "/api/job-resumes/pick", {"job_url": identity, "action": "refresh"}),
            "brief": _link("GET", f"/api/jobs/brief?url={quote(identity, safe='')}&part=yours"),
            "brief_posting": _link("GET", f"/api/jobs/brief?url={quote(identity, safe='')}&part=posting"),
            "suggestions": _link("GET", f"/api/jobs/suggestions?url={quote(identity, safe='')}"),
            "pdf": tailored[0]["links"]["pdf"] if tailored else None,  # type: ignore[index]
            "mark_applied": _link("POST", "/api/applications", {"normalized_url" if source_url else "job_identity": identity, "event_kind": "applied"})
            if "applied" in next_events
            else None,
            "run_posting": _link("GET", "/api/runs/" + run_hits[0][0] + "/posting?url=" + quote(identity, safe="")) if run_hits else None,
        }
        return {
            "schema_version": JOB_RESPONSE_SCHEMA,
            "job_identity": identity,
            "posting": posting,
            "runs": [{"run_id": run_id, "outcome": outcome} for run_id, outcome in run_hits],
            "rank": row.get("rank"),
            "rank_score": row.get("rank_score"),
            "work_mode_fit": row.get("work_mode_fit"),
            "h1b": row.get("h1b"),
            "index_posting": None if index is None else index["index_posting"],
            "tags": tags,
            "ambiguous_applied_resume": ambiguous_applied_resume(home_root, target, identity) if not is_text_identity(identity) else None,
            "assessments": assessments,
            "open_questions": open_questions,
            "bank_suggestions": bank_suggestions,
            "answers": [answered[key] for key in sorted(answered)],
            "tailored_resumes": tailored,
            "job_state": state,
            "application_events": events,
            "links": links,
        }


__all__ = ["JOB_RESPONSE_SCHEMA", "AgentRoutesMixin"]
