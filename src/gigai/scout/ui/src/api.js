// All Scout find-jobs API calls live here. Routes and DTO shapes are frozen
// in src/gigai/scout/find_jobs/contracts.py (ROUTES, API_BIND, RunRequest,
// UIConsentEnvelope, RunStatusResponse, RunResultsResponse). This module
// does not invent fields; it mirrors that contract exactly.

import { rememberCompanyNames } from "./display.js";

const STATUS_MESSAGES = {
  400: "The run request was malformed. Reload and try again.",
  403: "This action was refused: consent was missing, stale, or the target isn't allowed from this UI.",
  409: "The configuration changed since it was loaded. Reload the config and try again.",
  422: "The server rejected this request as invalid. Reload and try again.",
  503: "This feature is not available yet.",
  504: "The server timed out handling this request. It may still be running; try checking status again shortly.",
};

// uat-bug-006-r2: a 404 is only "that run could not be found" for a
// run-scoped route (/api/runs/{id}[/...]) -- every 404 IS "not_found"
// server-side (present_api.py's server.py uses that one code for both a
// route that doesn't exist at all, "no such route", and a run id that
// doesn't exist, "run not found"), so the code alone can't tell them apart.
// A stale/pre-upgrade Scout server serving an older route table 404s on
// routes like /api/profiles or /api/runs itself (not a specific run) --
// showing "That run could not be found." there is actively misleading (the
// operator's actual repro: a same-version reinstall left an old server
// running, and the UI told them a run was missing when no run was ever
// requested). A generic route-level 404 shows the server's own message, or
// a hint to restart Scout when the server has none.
const RUN_SCOPED_PATH = /^\/api\/runs\/[^/]+(\/|$)/;

function messageFor404(path, detail) {
  if (RUN_SCOPED_PATH.test(path)) {
    return "That run could not be found.";
  }
  return detail || "The Scout server is out of date: run `gigai scout run` to restart it.";
}

// Error codes whose backend message is specific enough to show as-is,
// instead of the generic per-status text above. config_missing in
// particular used to fall through to the 404 default ("That run could not
// be found."), which is wrong: no run is missing, the config file is.
// prefs_missing/discovery_unavailable/discovery_running are the S2-B setup/
// discover routes' own named error codes, same reasoning.
// posting_requirements_unreadable (uat-bug-029, POST /api/assess 422): "Couldn't
// read this posting's requirements", which the pages show as a note, not an
// error (rankModel.isRequirementsUnreadable).
const CODES_WITH_OWN_MESSAGE = new Set([
  "config_missing",
  "prefs_missing",
  "discovery_unavailable",
  "discovery_running",
  "posting_requirements_unreadable",
  // 0.1.11.10 Part B (G6): POST /api/learning/pathways' own refusals, shown plainly on the form/dialog.
  "learning_running",
  "personal_info_refused",
  // 0.1.11.10 shipped lessons (slices 4b/5b): POST /api/learning/shipped/<role key>/pathway's own refusals, shown on
  // the row or in the dialog (learning_running is above).
  "master_unreadable",
  "invalid_shipped",
  // 0.3.4 (gigai-9j8): the assess family's "no posting text here" refusals name the reason and the way out (POST /api/assess
  // 422/502; the job page's re-assess through POST /api/answers answers `reassess_unavailable` with the same reason, where
  // the generic text hid it). assessModel.jobTextError turns their CLI tail ("pass --job-text") into the page's own paste words.
  "job_text_unavailable",
  "job_fetch_failed",
  "reassess_unavailable",
  // POST /api/postings/assess 409: "an assess batch is already running; wait for it to finish".
  "assess_batch_running",
  // DELETE /api/profiles/{id} and POST .../archive 409s: each says which profile rule refused and what to do
  // ("the only profile cannot be deleted; add another one first"), where the generic 409 text read as a stale config.
  "scout_profile_default_delete",
  "scout_profile_last_active",
  "profile_archive_requires_replacement",
  "scout_profile_archived",
  "scout_profile_deleted",
]);

class ApiError extends Error {
  // `extra` carries any additional error-body fields beyond code/message --
  // PUT /api/setup's `field_errors` and GET /api/setup's 404 `prefill`, so
  // callers don't have to re-parse the response body to reach them.
  constructor(status, message, code, extra) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    Object.assign(this, extra || {});
  }
}

// 0.1.11.4 R1b: POST /api/assess answers 409 `posting_closed` for a posting its board no longer lists (no model call).
export const POSTING_CLOSED_MESSAGE = "This job is closed: nothing to apply to. Skip it.";

function messageForStatus(path, status, code, detail) {
  if (code === "posting_closed") {
    return POSTING_CLOSED_MESSAGE;
  }
  if (code && CODES_WITH_OWN_MESSAGE.has(code) && detail) {
    return detail;
  }
  if (status === 404) {
    return messageFor404(path, detail);
  }
  return STATUS_MESSAGES[status] || detail || `Request failed with status ${status}.`;
}

// 0110-9-01: `options.signal` (an AbortController's) cancels the request; a
// cancelled one rejects with code "aborted", which its caller ignores.
async function request(method, path, body, options) {
  const signal = options && options.signal ? options.signal : undefined;
  let response;
  try {
    response = await fetch(path, {
      method,
      // A DELETE carries no body but is a write: the server's CSRF check
      // wants the JSON content type on every write.
      headers: body || method === "DELETE" ? { "Content-Type": "application/json" } : undefined,
      body: body ? JSON.stringify(body) : undefined,
      signal,
    });
  } catch (networkError) {
    if (signal && signal.aborted) {
      throw new ApiError(0, "The request was cancelled.", "aborted");
    }
    throw new ApiError(0, "Could not reach the local API. Is the server running on 127.0.0.1:8765?");
  }

  let payload = null;
  let text;
  try {
    text = await response.text();
  } catch (readError) {
    if (signal && signal.aborted) {
      throw new ApiError(0, "The request was cancelled.", "aborted");
    }
    throw readError;
  }
  if (text) {
    try {
      payload = JSON.parse(text);
    } catch {
      payload = null;
    }
  }

  if (!response.ok) {
    const errorBody = payload && typeof payload.error === "object" ? payload.error : null;
    const code = errorBody && typeof errorBody.code === "string" ? errorBody.code : undefined;
    const detail = errorBody && typeof errorBody.message === "string" ? errorBody.message : undefined;
    const { code: _code, message: _message, ...extra } = errorBody || {};
    // Q4b-ui: `detail` is the server's own message verbatim, for callers
    // that render it (the job resume panel: a refused change names the
    // line) instead of the per-status text above.
    throw new ApiError(response.status, messageForStatus(path, response.status, code, detail), code, { ...extra, detail });
  }

  // 0110-8-11: the company names this response carries (display.js).
  return rememberCompanyNames(payload);
}

export function getConfig() {
  return request("GET", "/api/config");
}

export function startRun(runRequest) {
  return request("POST", "/api/run", runRequest);
}

export function getRunStatus(runId) {
  return request("GET", `/api/runs/${encodeURIComponent(runId)}`);
}

// run-reads-fast (uat-bug-022): a run's results are read a page at a time
// (find_jobs/api/run_reads.py). A page is the no-query response's shape for
// `limit` rows from `offset`, in the grid's own order, plus `total` /
// `limit` / `offset`, the run's `counts` and `created_at`. No posting
// carries its `text` (getRunPosting reads one posting whole), and each row
// has `rank_score` (the score stored for it, RankScore) and `rank` (the
// model's line: score, reasons, blockers), each null when there is none.
// The read never calls a model.
//
// The server sends `carried_forward_assessments` beside `payload`, and the
// cards are built from `payload` alone (boardRows.rowsFromResults reads
// `payload.carried_forward_assessments`): a page is answered with the list
// in both places, so a posting a run found unchanged shows the assessment
// it carried forward.
export const RESULTS_PAGE_SIZE = 100;

export async function getRunResultsPage(runId, { limit = RESULTS_PAGE_SIZE, offset = 0 } = {}) {
  const query = new URLSearchParams({ limit: String(limit), offset: String(offset) });
  const response = await request("GET", `/api/runs/${encodeURIComponent(runId)}/results?${query}`);
  const carried = response.carried_forward_assessments || [];
  return { ...response, carried_forward_assessments: carried, payload: { ...response.payload, carried_forward_assessments: carried } };
}

// Two pages of one run as one response: the later page's rows, assessments,
// not-assessed rows and carried-forward assessments after the earlier one's.
export function mergeRunResultsPages(earlier, later) {
  const carried = earlier.carried_forward_assessments.concat(later.carried_forward_assessments);
  return {
    ...earlier,
    payload: {
      ...earlier.payload,
      rows: earlier.payload.rows.concat(later.payload.rows),
      assessments: earlier.payload.assessments.concat(later.payload.assessments),
      not_assessed: earlier.payload.not_assessed.concat(later.payload.not_assessed),
      carried_forward_assessments: carried,
    },
    carried_forward_assessments: carried,
  };
}

// Every page of a run's results, merged. `onPage(response)` is called after
// each page with everything read so far, so a caller can draw the first page
// (the top of the grid) while the rest loads; returning false from it stops
// the read (the caller moved to another run).
export async function getRunResults(runId, { pageSize = RESULTS_PAGE_SIZE, onPage } = {}) {
  let merged = await getRunResultsPage(runId, { limit: pageSize, offset: 0 });
  let wanted = !onPage || onPage(merged) !== false;
  while (wanted && merged.payload.rows.length < merged.total) {
    const page = await getRunResultsPage(runId, { limit: pageSize, offset: merged.payload.rows.length });
    if (page.payload.rows.length === 0) {
      break; // the run has fewer rows than the first page said: never loop on an empty page
    }
    merged = mergeRunResultsPages(merged, page);
    wanted = !onPage || onPage(merged) !== false;
  }
  return merged;
}

// N33: the Jobs page's own reader. It asks for `pageSize` rows at a time,
// only when the page wants them: `ensure(count)` reads pages until `count`
// rows (or the run's `total`) are in, each page from where the last ended,
// so earlier pages are never asked for again. Calls queue, so two waiting
// for rows never read the same page twice. `onPage(response)` gets everything
// read so far after each page (the merged response); returning false stops
// reading (another run is shown). `ensure` answers the merged response.
export const JOBS_PAGE_ROWS = 50;

export function createResultsPager(runId, { pageSize = JOBS_PAGE_ROWS, fetchPage = getRunResultsPage, onPage } = {}) {
  let merged = null;
  let stopped = false;
  let queue = Promise.resolve();
  const loaded = () => (merged ? merged.payload.rows.length : 0);

  async function read(count) {
    while (!stopped && (merged === null || (loaded() < count && loaded() < merged.total))) {
      const page = await fetchPage(runId, { limit: pageSize, offset: loaded() });
      if (stopped) {
        break;
      }
      if (merged === null) {
        merged = page;
      } else if (page.payload.rows.length === 0) {
        break; // the run has fewer rows than it said: never loop on an empty page
      } else {
        merged = mergeRunResultsPages(merged, page);
      }
      if (onPage && onPage(merged) === false) {
        stopped = true;
      }
    }
    return merged;
  }

  return {
    ensure(count) {
      const result = queue.then(() => read(count));
      queue = result.catch(() => {});
      return result;
    },
    stop() {
      stopped = true;
    },
    loaded,
    total: () => (merged ? merged.total : null),
  };
}

// The stored scores of a results response, in POST /rank's `scores` shape
// (jobModel.buildJobs' `rankScores`). An older response whose rows carry
// no `rank_score` (or no rows) reads as none.
export function storedRankScores(response) {
  const rows = (response && response.payload && response.payload.rows) || [];
  return rows.map((row) => row && row.rank_score).filter(Boolean);
}

// One posting of a run, complete: {row: {posting (with its text), outcome,
// rank_score, h1b?, job_state?}, assessment, not_assessed_reason,
// carried_forward}. `normalizedUrl` is the posting's normalized_url.
export function getRunPosting(runId, normalizedUrl) {
  const query = new URLSearchParams({ url: normalizedUrl });
  return request("GET", `/api/runs/${encodeURIComponent(runId)}/posting?${query}`);
}

// B4: the non-authoritative live-progress view (steps + postings +
// assessments as they happen). Never the final-results authority -- see
// present_api.py's run_progress docstring -- but lets the UI render cards
// well before the sealed outputs exist. run-reads-fast: read as its summary,
// which has no posting text and no list of skipped boards.
export function getRunProgress(runId) {
  return request("GET", `/api/runs/${encodeURIComponent(runId)}/progress?summary=1`);
}

// Builds the fixed-shape consent envelope (D5). Every field except the two
// generated IDs is a frozen constant from UIConsentEnvelope.
export function buildConsentEnvelope() {
  return {
    schema_version: "1.0",
    kind: "operator_run_consent",
    action: "run",
    actor: { kind: "operator", id: "local-user" },
    source: "direct_local_ui_confirm",
    invocation_id: crypto.randomUUID(),
    occurrence_id: crypto.randomUUID(),
  };
}

// Builds the RunRequest body exactly per the frozen schema.
export function buildRunRequest({ configDigest, selectionCap, modelTarget }) {
  return {
    schema_version: "scout-find-jobs-run-request:1",
    consent: buildConsentEnvelope(),
    config_digest: configDigest,
    selection_cap: selectionCap,
    selection_rule: "new_or_edited_role_match",
    model_target: modelTarget,
  };
}

// S2-B: the setup interview + "Discover companies" panel routes
// (present_api.py's GET/PUT /api/setup, POST /api/discover, GET
// /api/discover/latest). A 404 from getSetup carries `prefill` on the
// thrown ApiError (see present_api.py's _handle_get_setup); a 400 from
// putSetup carries `field_errors`, one message per invalid field.
export function getSetup() {
  return request("GET", "/api/setup");
}

export function putSetup(prefsFields) {
  return request("PUT", "/api/setup", prefsFields);
}

// uat-bug-033: {exa: bool} -> {sources: {exa}}. Only the optional Exa source
// changes in find-jobs.json.
export function putConfigSources(fields) {
  return request("PUT", "/api/config/sources", fields);
}

// {keys: {exa, openrouter, openai: true|false}}: whether each key is set.
export function getSecretsStatus() {
  return request("GET", "/api/secrets/status");
}

export function startDiscovery() {
  return request("POST", "/api/discover", {});
}

export function getDiscoverLatest() {
  return request("GET", "/api/discover/latest");
}

// F1: profiles (S25). GET lists every profile + which one is selected;
// POST creates one; PUT edits one; archive/selection are their own routes
// (see find_jobs/api/profiles.py -- this module mirrors that contract).
export function getProfiles() {
  return request("GET", "/api/profiles");
}

export function createProfile(fields) {
  return request("POST", "/api/profiles", fields);
}

export function updateProfile(profileId, fields) {
  return request("PUT", `/api/profiles/${encodeURIComponent(profileId)}`, fields);
}

export function archiveProfile(profileId, replacementProfileId) {
  return request("POST", `/api/profiles/${encodeURIComponent(profileId)}/archive`, {
    ...(replacementProfileId ? { replacement_profile_id: replacementProfileId } : {}),
  });
}

// 0110-047: archive a profile as `deleted`; the answer carries the selection after the delete.
export function deleteProfile(profileId) {
  return request("DELETE", `/api/profiles/${encodeURIComponent(profileId)}`);
}

export function selectProfile(profileId) {
  return request("POST", "/api/profiles/selection", { profile_id: profileId });
}

// P5: one standalone ("quick") assessment -- URL or pasted text, a profile
// or a pasted resume. Synchronous: the handler blocks for the model call
// (present_api's docstring); a 504 assess_timeout surfaces through ApiError
// like any other error code.
export function postAssess(request_) {
  return request("POST", "/api/assess", request_);
}

// 0110-10-14: one job by its link (GET /api/jobs?url=): everything the server holds for it. The job page reads it
// for the posting's dates (`posting.published_at`, `published_kind`, `first_seen_at`) when it was not opened from the
// Jobs list, whose row carries them. A read: no model call, nothing written.
export function getJob(url) {
  return request("GET", `/api/jobs?url=${encodeURIComponent(url)}`);
}

export function getAssessments(params) {
  const query = new URLSearchParams();
  if (params && params.profileId) {
    query.set("profile_id", params.profileId);
  }
  if (params && params.verdict) {
    query.set("verdict", params.verdict);
  }
  // gigai-1i2: "quick_assess" for the Assessments page's own list (assess_contracts.ASSESS_ORIGINS).
  if (params && params.origin) {
    query.set("origin", params.origin);
  }
  const qs = query.toString();
  return request("GET", `/api/assessments${qs ? `?${qs}` : ""}`);
}

// P3: the Q&A loop. POST upserts one answered question and optionally
// re-assesses the named job (by job_identity) with every answered question
// applied; GET lists every answered question recorded so far.
export function postAnswer(fields) {
  return request("POST", "/api/answers", fields);
}

// 0.1.10.7 C: the user's answers and stories (find_jobs/api/answers.py,
// api/story_bank.py). They belong to the user, not to a profile. Local, no
// model call. The UI only reads and deletes them (the Answers and stories
// page) and saves an answer from a job page's question box. `revision` on a
// delete is the value this page read: a stale one answers 409
// revision_conflict with the current `answer` / `story` (ApiError.answer /
// ApiError.story), written since by the agent or another window.
const bankQuery = (fields) => {
  const pairs = Object.entries(fields).filter(([, value]) => value !== undefined && value !== null && value !== "");
  return pairs.length ? `?${pairs.map(([key, value]) => `${key}=${encodeURIComponent(value)}`).join("&")}` : "";
};

export function getAnswers() {
  return request("GET", "/api/answers");
}

export function getAnswerMatch({ questionId, question }) {
  return request("GET", `/api/answers/match${bankQuery({ question_id: questionId, question })}`);
}

export function deleteAnswer(questionId, revision) {
  return request("DELETE", `/api/answers/${encodeURIComponent(questionId)}${bankQuery({ revision })}`);
}

export function getStories() {
  return request("GET", "/api/stories");
}

export function deleteStory(storyId, revision) {
  return request("DELETE", `/api/stories/${encodeURIComponent(storyId)}${bankQuery({ revision })}`);
}

// SCOPE-ADD-3: the ranking pass for one run's postings, by the run's own
// model target (rankModel.createRankPass). `{}` only READS (the scores so
// far, `rank_status` and `rank_record`); `{start: true}` is the Rank /
// Re-rank click (starts a pass, or joins the one running); `{cancel: true}`
// stops it. An older server's answer may carry a `usage` block or no
// `rank_record`: both are ignored.
export function postRank(runId, fields) {
  return request("POST", `/api/runs/${encodeURIComponent(runId)}/rank`, fields || {});
}

// uat-bug-042: "Assess all new" for one run: {} reads the plan, the newest job
// and the run's live counts; {start: true} starts or joins; {cancel: true}
// stops (what finished is kept). See assessAllModel.js.
export function postAssessAll(runId, fields) {
  return request("POST", `/api/runs/${encodeURIComponent(runId)}/assess-all`, fields || {});
}

// 0110-019: the run's posted window: {} reads what was searched (run_days,
// searched_days); {days: N} searches the stored boards for the postings of
// the last N days the run does not hold, adds them, and ranks and assesses
// only those. See postedWindowModel.js.
export function postPostedWindow(runId, fields) {
  return request("POST", `/api/runs/${encodeURIComponent(runId)}/posted-window`, fields || {});
}

// P9c: every find-jobs run for this target (newest first), with per-run
// counts (found/new/assessed/matched) -- the dashboard's "last run"/"new
// since last run", the Profiles run-history table, and the Find-jobs
// past-run picker. Optionally scoped to one profile. run-reads-fast:
// `status` keeps the runs with that status and `limit` the newest N, so
// {profileId, status: "succeeded", limit: 1} is the run the Jobs page opens
// on, read without the history behind it.
export function getRuns(params) {
  const query = new URLSearchParams();
  if (params && params.profileId) {
    query.set("profile_id", params.profileId);
  }
  if (params && params.status) {
    query.set("status", params.status);
  }
  if (params && params.limit) {
    query.set("limit", String(params.limit));
  }
  const qs = query.toString();
  return request("GET", `/api/runs${qs ? `?${qs}` : ""}`);
}

// P9c: the application pipeline + needs-action panels, and the posting
// card's "Mark applied" action. GET lists every recorded application event
// (incl. `linked_posting`, A1's find-jobs join, `null` when unmatched);
// POST records one via external_ref = the posting's normalized_url.
export function getApplications() {
  return request("GET", "/api/applications");
}

export function postApplication(fields) {
  return request("POST", "/api/applications", fields);
}

// The job resume store (find_jobs/api/tailored_resumes.py). 0.1.11: no model
// writes a resume. The resume for a job is picked from the master when the
// job is assessed; the store, its files and these routes keep the paths they
// had ("renaming seven routes buys nothing in a patch release", SPEC 4.4).
// GET lists the stored ones, newest first, optionally filtered by profile_id
// and/or job_identity. POST /api/tailored-resumes (the tailor call) is gone
// from the UI: the server answers it 410 tailoring_removed.
export function getTailoredResumes(params) {
  const query = new URLSearchParams();
  if (params && params.profileId) {
    query.set("profile_id", params.profileId);
  }
  if (params && params.jobIdentity) {
    query.set("job_identity", params.jobIdentity);
  }
  const qs = query.toString();
  return request("GET", `/api/tailored-resumes${qs ? `?${qs}` : ""}`);
}

// 0110-006: show the original or the changed wording of one line (PUT
// /api/tailored-resumes/lines). `updatedAt` is the updated_at of the resume
// the caller is looking at; a newer stored resume answers 409
// tailored_resume_changed. Answers the updated TailorResponse.
// 0.1.11.5 (b): `use: "custom"` with `text` shows the person's own words on the line (the points list).
export function putTailoredResumeLine({ profileId, jobIdentity, updatedAt, lineId, use, text }) {
  return request("PUT", "/api/tailored-resumes/lines", {
    profile_id: profileId,
    job_identity: jobIdentity,
    updated_at: updatedAt,
    line_id: lineId,
    use,
    ...(use === "custom" ? { text } : {}),
  });
}

// 0110-10-05 C: put back what a job's resume left out for length (use:
// "restore"), or leave it out again (use: "cut"): PUT
// /api/tailored-resumes/length. Same revision check as a line choice.
// Answers the updated TailorResponse.
export function putTailoredResumeLength({ profileId, jobIdentity, updatedAt, use }) {
  return request("PUT", "/api/tailored-resumes/length", {
    profile_id: profileId,
    job_identity: jobIdentity,
    updated_at: updatedAt,
    use,
  });
}

// 0.1.10.9 master P5: Add or Remove one master line on a job's resume
// (PUT /api/tailored-resumes/selection). `fit` answers an Add that
// pushes the resume over 2 pages: "ask" (the default) stores nothing and
// names what would be cut, "cut" makes room, "keep" keeps both. Answers the
// TailorResponse plus `selection_change`.
export function putTailoredResumeSelection({ profileId, jobIdentity, updatedAt, use, itemId, fit }) {
  return request("PUT", "/api/tailored-resumes/selection", {
    profile_id: profileId,
    job_identity: jobIdentity,
    updated_at: updatedAt,
    use,
    item_id: itemId,
    ...(fit ? { fit } : {}),
  });
}

// 0.1.11 N6: the suggestions of one job, the code-only pick and the agent's brief (find_jobs/api/suggestions.py,
// N5; SPEC 2.1, 2.4, 4.4). Opening a job recomputes nothing and writes nothing.
//
//   GET  /api/jobs/suggestions?url=&profile_id=   {gate: {decision, ready, reasons}, counts, suggestions: [...]}.
//        404 suggestions_not_found for a job assessed before 0.1.11 (it has no record): the page asks only for a job
//        whose stored assessment carries a `resume_gate` (`expect`), so a legacy job asks nothing
//   POST /api/jobs/suggestions {job_url, profile_id, action: "resolve" | "dismiss" | "add", suggestion_id, how, ...}
//   POST /api/job-resumes/pick {job_url, profile_id, action: "refresh" | "draft" | "use_proposed" | "dismiss_proposed"}
//        ("shorten" is retired in 0.1.11.5: the server answers 409 shorten_retired, and no page sends it)
//        ALWAYS needs an action, and every action is a step: there is no read-only form. The answer is the job's stored
//        view after it: {gate, stale: [...], resume, picked, conflicts, proposed, selection_error}. No model call
//   GET  /api/jobs/brief?url=&part=yours|posting&profile_id=   the agent's brief, two parts, never one response
export function getJobSuggestions({ jobIdentity, profileId, expect = false }) {
  if (!expect) {
    return Promise.resolve(null);
  }
  const query = new URLSearchParams({ url: jobIdentity, profile_id: profileId });
  return request("GET", `/api/jobs/suggestions?${query}`);
}

// Done (`action: "resolve"`, with `how`), Dismiss (`action: "dismiss"`). Written as the operator: this is the page.
// 0.3.2: Add to my master (`action: "add_line"`, optional `text`): a master_line suggestion's drafted line.
export function postJobSuggestion({ jobUrl, profileId, action, id, how, text }) {
  return request("POST", "/api/jobs/suggestions", { job_url: jobUrl, profile_id: profileId, actor: "operator", action, suggestion_id: id, ...(how ? { how } : {}), ...(text ? { text } : {}) });
}

export function postJobResumePick({ jobUrl, profileId, action }) {
  return request("POST", "/api/job-resumes/pick", { job_url: jobUrl, profile_id: profileId, action });
}

export function getJobBrief({ jobUrl, profileId, part }) {
  const query = new URLSearchParams({ url: jobUrl, part, ...(profileId ? { profile_id: profileId } : {}) });
  return request("GET", `/api/jobs/brief?${query}`);
}

// 0.1.10.9 master P5: the master resume (find_jobs/api/master.py). The reads
// answer 200 with `master: null` when there is none yet. Every write sends
// the `revision` the page read; a 409 revision_conflict carries `current`
// (the revision the master is at now) on the error.
export function getMaster(revision) {
  return request("GET", `/api/master${revision ? `?revision=${encodeURIComponent(revision)}` : ""}`);
}

export function getMasterHistory() {
  return request("GET", "/api/master/history");
}

export function postMasterLine({ revision, entryId, section, text, force }) {
  return request("POST", "/api/master/lines", { revision, text, ...(entryId ? { entry_id: entryId } : { section }), ...(force ? { force: true } : {}) });
}

// use: "edit" (with text and/or note), "retire" or "restore". 0.1.11 (SPEC
// 5.4): `note` is the line's note, guidance for choosing lines and never text
// of a resume; "" removes it. An edit sends only what it changes.
export function putMasterLine({ revision, id, use = "edit", text, note }) {
  const fields = use === "edit" ? { ...(text === undefined ? {} : { text }), ...(note === undefined ? {} : { note }) } : {};
  return request("PUT", "/api/master/lines", { revision, id, use, ...fields });
}

export function postMasterEntry({ revision, section, heading, sublines }) {
  return request("POST", "/api/master/entries", { revision, section, heading, sublines });
}

export function putMasterEntry({ revision, id, use = "edit", heading, sublines, note }) {
  const fields = use === "edit" ? { ...(heading === undefined ? {} : { heading, sublines }), ...(note === undefined ? {} : { note }) } : {};
  return request("PUT", "/api/master/entries", { revision, id, use, ...fields });
}

export function getMasterMigration() {
  return request("GET", "/api/master/migration");
}

export function postMasterMigration(answers) {
  return request("POST", "/api/master/migration", { answers: answers || {} });
}

// 0.1.10.9 master P8: import master.md from the resumes folder (or write it
// when it is missing). `revision` only to import a file the master has
// moved on from (the 409 / 422 carries `current`).
export function postMasterSync({ revision } = {}) {
  return request("POST", "/api/master/sync", revision ? { revision } : {});
}

export function getMasterSelection() {
  return request("GET", "/api/master/selection");
}

export function postMasterSelection({ profileId, use }) {
  return request("POST", "/api/master/selection", { profile_id: profileId, use });
}

// 0.1.10-003 / 0110-046: the per-profile title and the layout of a resume PDF
// (find_jobs/api/resume_display.py). GET carries `saved`, the values and,
// while this profile has no title, a local `suggested` title; PUT saves
// (per-profile `titles` merge). GigAI stores no name or contact details.
export function getResumeDisplay(profileId) {
  const qs = profileId ? `?profile_id=${encodeURIComponent(profileId)}` : "";
  return request("GET", `/api/resume-display${qs}`);
}

export function putResumeDisplay(body) {
  return request("PUT", "/api/resume-display", body);
}

// 0110-10-05 A: the resumes folder (find_jobs/api/resumes_folder.py): where
// it is ({path, shown, source, default, exists}) and, with a profile and a
// job, the names of that job's files there (`files`). PUT {path} chooses
// another folder; an empty path is the default.
export function getResumesFolder({ profileId, jobIdentity } = {}) {
  const params = new URLSearchParams();
  if (profileId && jobIdentity) {
    params.set("profile_id", profileId);
    params.set("job_identity", jobIdentity);
  }
  const qs = params.toString();
  return request("GET", `/api/resumes-folder${qs ? `?${qs}` : ""}`);
}

export function putResumesFolder(body) {
  return request("PUT", "/api/resumes-folder", body);
}

// 0.1.11.4 J3: the jobs folder (find_jobs/api/jobs_folder.py): one folder per application. Same shape as the
// resumes folder; with a profile and a job, `job` is that job's own folder ({shown, relative, files: {resume}}) or null.
export function getJobsFolder({ profileId, jobIdentity } = {}) {
  const params = new URLSearchParams();
  if (profileId && jobIdentity) {
    params.set("profile_id", profileId);
    params.set("job_identity", jobIdentity);
  }
  const qs = params.toString();
  return request("GET", `/api/jobs-folder${qs ? `?${qs}` : ""}`);
}

export function putJobsFolder(body) {
  return request("PUT", "/api/jobs-folder", body);
}

// "Open folder": the server finds the folder itself (a job's, or the jobs folder with no argument) and asks the
// computer to show it. The page never sends a path. -> {opened, shown, message}; opened false = copy the path.
export function openJobsFolder({ profileId, jobIdentity } = {}) {
  return request("POST", "/api/jobs-folder/open", profileId && jobIdentity ? { profile_id: profileId, job_identity: jobIdentity } : {});
}

// 0110-046: the one-time contact cleanup's report (find_jobs/api/
// privacy_cleanup.py). GET runs the cleanup when it has not run yet; PUT
// records that the UI showed the report.
export function getPrivacyCleanup() {
  return request("GET", "/api/privacy/cleanup");
}

export function putPrivacyCleanupShown() {
  return request("PUT", "/api/privacy/cleanup", { shown: true });
}

// The PDF routes answer bytes: the blob and the Content-Disposition file name
// come back for a download. `header` is the Generate PDF form's values
// (generatePdfModel.headerBody): sent in this one request body, never stored
// by the server, never kept here.
async function postPdf(path, body) {
  let response;
  try {
    response = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  } catch (networkError) {
    throw new ApiError(0, "Could not reach the local API. Is the server running on 127.0.0.1:8765?");
  }
  if (!response.ok) {
    let detail;
    let code;
    try {
      const payload = JSON.parse(await response.text());
      detail = payload && payload.error && payload.error.message;
      code = payload && payload.error && payload.error.code;
    } catch {
      /* not JSON: fall back to the status text */
    }
    throw new ApiError(response.status, detail || `Request failed with status ${response.status}.`, code, { detail });
  }
  // X-GigAI-Fit-Note (0.1.11.3): the server's own sentence when the resume does not fit its page limit.
  // X-GigAI-Posting-Note (0.1.11.4 R1): "This posting looks closed: check it before you apply"; the PDF is made all the same.
  const notes = [response.headers.get("X-GigAI-Fit-Note"), response.headers.get("X-GigAI-Posting-Note")].filter(Boolean);
  return { blob: await response.blob(), fileName: pdfFileName(response.headers.get("Content-Disposition")), note: notes.join(" ") || null };
}

// 0.1.11.3 item 13: the person's own header file, read by the server for the
// Generate PDF form only (POST /api/pdf-header answers Scout's own page and
// nobody else). The answer goes into the form's state and nowhere else; a
// failure of any kind is "no file" (null): the form is then typed as before.
export async function postPdfHeader() {
  try {
    const response = await fetch("/api/pdf-header", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}", cache: "no-store" });
    return response.ok ? await response.json() : null;
  } catch {
    return null;
  }
}

// 0.1.11.3 item 14: "Save these details to <path>" in the Generate PDF form.
// One request per click (a second, with replace, only after the person said
// yes to "Replace the existing header.json?"). The server writes the person's
// own header file and nothing else; the answer is {state: saved | exists |
// not_writable, shown, message} and holds none of the values.
export function postPdfHeaderSave(details, { replace = false } = {}) {
  return request("POST", "/api/pdf-header/save", replace ? { ...details, replace: true } : details);
}

// 0.1.11.5: `spacingScale` is the job page's slider as it stands (the preview's spacing): this PDF is rendered at it.
export function postTailoredResumePdf({ profileId, jobIdentity, header, spacingScale = null }) {
  const body = { profile_id: profileId, job_identity: jobIdentity };
  if (header) {
    body.header = header;
  }
  if (typeof spacingScale === "number") {
    body.spacing_scale = spacingScale;
  }
  return postPdf("/api/tailored-resumes/pdf", body);
}

// 0.1.11.5 (a): the job's resume as it will print, one picture a page (the
// PDF's own render; no model call). `spacingScale` (the slider) is SAVED by
// the server as this job's spacing. `header` is used for the pictures only.
export function postResumePreview({ profileId, jobIdentity, header = null, spacingScale = null, signal } = {}) {
  const body = { profile_id: profileId, job_identity: jobIdentity };
  if (header) {
    body.header = header;
  }
  if (typeof spacingScale === "number") {
    body.spacing_scale = spacingScale;
  }
  return request("POST", "/api/tailored-resumes/preview", body, { signal });
}

export function postResumePdf({ markdown, profileId, header }) {
  const body = { markdown };
  if (profileId) {
    body.profile_id = profileId;
  }
  if (header) {
    body.header = header;
  }
  return postPdf("/api/resume/pdf", body);
}

// The file name in `attachment; filename="<name>"`, or a plain fallback (the
// server names it <company>-<role>-<YYYY-MM-DD>.pdf, never after the user).
export function pdfFileName(disposition) {
  const match = /filename="([^"]+)"/.exec(disposition || "");
  return match ? match[1] : "resume.pdf";
}

// uat-batch2 (N11-C): "Update sources" (find_jobs/api/sources.py). POST
// starts a background update and answers 202 {update_id, status: "running"}
// at once (409 sources_update_running while one runs, 404
// target_unavailable with no target); GET is polled for its progress and
// carries `index`, what the Jobs page needs to know about the stored
// postings. `force` starts over a stuck update.
// 0110-020: `fullRefresh` asks every board; the default update is
// incremental (boards checked within the stale window are left alone).
export function startSourcesUpdate({ force = false, fullRefresh = false } = {}) {
  const body = {};
  if (force) {
    body.force = true;
  }
  if (fullRefresh) {
    body.full_refresh = true;
  }
  return request("POST", "/api/sources/update", body);
}

export function getSourcesUpdate() {
  return request("GET", "/api/sources/update");
}

// 0110-024 P4 / 0110-025 R4 / 0110-026 S3: the per-project background
// settings (find_jobs/background_settings.py). PUT takes only the keys to
// change and answers the same body as GET; 422 wrong_type / unknown_key /
// bad_enum / invalid_value, 404 target_unavailable, 409 settings_unreadable
// (the stored file cannot be read and is never overwritten).
export function getBackgroundSettings() {
  return request("GET", "/api/settings/background");
}

export function putBackgroundSettings(patch) {
  return request("PUT", "/api/settings/background", patch);
}

// 0.1.10.7 E: GET /api/metrics -> {schema_version, kind, model, aggregates,
// comparison}: the averages of the recorded model calls (tokens, seconds,
// cost, error rate), per (kind, model_target, model) and per (kind,
// model_target). {kind, model} narrow it. Numbers only; no model is called.
export function getMetrics({ kind, model } = {}) {
  const query = new URLSearchParams();
  if (kind) {
    query.set("kind", kind);
  }
  if (model) {
    query.set("model", model);
  }
  const text = query.toString();
  return request("GET", text ? `/api/metrics?${text}` : "/api/metrics");
}

// 0.1.10.7 M4b: the Jobs page by posting, with no run.
//
// GET /api/postings (posting_search.search_postings) is the live search over
// the stored postings, across the active profiles: `query` is the string
// postingsModel.postingsQuery builds. It never moves the "new since" anchor.
// GET /api/new is the PEEK the "New since last check (N)" chip counts from
// (a GET never moves the anchor); POST /api/new/seen is "Mark all seen" (it
// moves the anchor to now). POST /api/postings/assess is "Assess these":
// without `approve: true` it answers `status: "ask"` (count and estimate)
// and assesses nothing.
//
// 0110-9-01: while the server prepares the stored postings for the first time
// (once after an upgrade), GET /api/postings and GET /api/new answer 202 with
// `status: "preparing"` and the percent instead of rows; GET
// /api/postings/status says how far it is, at once. postingsStore.js is the
// one caller that waits on it.
export function getPostings(query, options) {
  return request("GET", `/api/postings${query ? `?${query}` : ""}`, undefined, options);
}

// 0.1.11.7 FS2: GET /api/search, the free search over EVERY stored posting ("Search all jobs"). `query` is
// freeSearchModel.searchQuery's: typed titles, company and location words, `all=1`, `limit`, `offset`, `count=1`.
// It takes no profile. A read: no request to a board, no model call, nothing written.
export function getFreeSearch(query, options) {
  return request("GET", `/api/search?${query}`, undefined, options);
}

export function getNewPeek(options) {
  return request("GET", "/api/new?peek=1", undefined, options);
}

export function getPostingsStatus(options) {
  return request("GET", "/api/postings/status", undefined, options);
}

// 0.1.11.3: GET /api/postings/ranking, the ranking block and the rank job alone (two counts on the server): what the
// Jobs page reads while a rank it did not start runs.
export function getPostingsRanking(options) {
  return request("GET", "/api/postings/ranking", undefined, options);
}

export function postMarkAllSeen() {
  return request("POST", "/api/new/seen", {});
}

// 0.1.11.5: `background` (with an approving body): the server starts the batch and answers 202 at once.
export function postAssessThese(sent, { background = false } = {}) {
  const body = background ? { ...sent, background: true } : sent;
  return request("POST", "/api/postings/assess", body);
}

// 0.1.11.5 (ASSESS-01): the assess batch. GET .../status is the light read a page polls while a batch runs (the
// batch's marker file on the server: flat cost); POST .../cancel starts no further model call (the calls in flight
// finish, what finished is kept). An approval with `background: true` answers 202 with the same object.
export function getAssessBatchStatus(options) {
  return request("GET", "/api/postings/assess/status", undefined, options);
}

export function postAssessBatchCancel() {
  return request("POST", "/api/postings/assess/cancel", {});
}

// 0.1.11.2 RANKUI: POST /api/postings/rank. {} reads the state; {mode} asks (the calls: no model call);
// {mode, approve: true} starts the rank job (202, it never waits for the model). mode: "unranked" | "latest".
export function postPostingsRank(body) {
  return request("POST", "/api/postings/rank", body || {});
}

// 0.1.10.7 M4b: the background pipeline (find_jobs/api/pipeline.py).
// GET /api/pipeline is its status (lanes, today's counters against their
// caps, approvals, last errors); GET /api/pipeline/job one job's steps with
// their numbers, the Scout ATS breakdown and the Scout label. An approval is decided with
// {approve: true|false}; "process now" queues one assessed job and never
// waits for a model (202).
export function getPipeline() {
  return request("GET", "/api/pipeline");
}

export function getPipelineJob({ jobIdentity, profileId }) {
  const query = new URLSearchParams({ job_identity: jobIdentity, profile_id: profileId });
  return request("GET", `/api/pipeline/job?${query}`);
}

export function postPipelineApproval(approvalId, body) {
  return request("POST", `/api/pipeline/approvals/${encodeURIComponent(approvalId)}`, body);
}

export function postPipelineProcess(body) {
  return request("POST", "/api/pipeline/process", body);
}

// 0.1.11.10 Part A slice 1: the learning-pathway routes (find_jobs/api/learning.py).
export function getLearningPathways() {
  return request("GET", "/api/learning/pathways");
}

export function getLearningPathway(pathwayId) {
  return request("GET", `/api/learning/pathways/${encodeURIComponent(pathwayId)}`);
}

// 0.1.11.10 Part B (G5/G6): without `approve` this is the estimate only, nothing started (learning_job.ask_response);
// with `{role_text, approve: true}` it stores the request and starts the job (202).
export function postLearningPathways(body) {
  return request("POST", "/api/learning/pathways", body);
}

export function postLearningPathwayCancel(pathwayId) {
  return request("POST", `/api/learning/pathways/${encodeURIComponent(pathwayId)}/cancel`, {});
}

export function postLearningPathwayResume(pathwayId) {
  return request("POST", `/api/learning/pathways/${encodeURIComponent(pathwayId)}/resume`, {});
}

// 0.1.11.10 shipped lessons (slices 4b/5b): the user's own pathway page of a shipped course. Without `approve` this
// is what building it takes and sends, nothing sent (learning_pathway_build.ask_response); with `{approve: true}`
// the build starts (202) and the answer is the course's row ({schema_version, pathway}).
export function postLearningShippedPathway(roleKey, body) {
  return request("POST", `/api/learning/shipped/${encodeURIComponent(roleKey)}/pathway`, body || {});
}

export { ApiError };
