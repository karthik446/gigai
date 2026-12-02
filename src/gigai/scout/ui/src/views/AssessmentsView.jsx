import JobsGrid from "../components/JobsGrid.jsx";
import { olderSettingsCount, olderSettingsLine } from "../jobStateModel.js";
import { ASSESS_HASH } from "../routing.js";

// uat-bug-016 (operator UAT N21): Assessments (#/assessments). Every
// on-demand assessment for the selected profile, newest first, as the same
// card the Jobs grid shows; each opens the same job page
// (#/assessments/<id>). "+ Assess a job" lives here; Jobs shows search
// (run) results only.
//
// uat-batch2-r1: on demand ONLY. A posting a search found stays under Jobs
// when it is assessed or re-assessed from its job page; it is never a card
// here too. assess-origin-field: the store item's `origin` says which it is
// ("quick_assess" is listed here); see jobModel.isRunPosting.
//
// `jobs` is jobModel.assessmentJobs() over the quick-assess store
// (GET /api/assessments?profile_id=…&origin=quick_assess, plus the pasted
// resume's ?profile_id=ephemeral), built by FindJobsView, which owns the
// store's state so a new assessment shows here at once.
//
// gigai-1i2: while that read is on its way (`loading`) the page says so
// and shows no cards and no count, even with the pasted-resume cards in
// hand: a count of a list not yet read is wrong. When it fails (`error`)
// the page says so, with a Retry (`onRetry` reads the store again), never
// an empty state or a count.
//
// 0110-039: an assessment made with older settings is marked on its card
// ("Older settings") and counted in the header; its page re-assesses it.
export default function AssessmentsView({ jobs, loading, error, onRetry, profileLabel, visaRequired }) {
  const ready = !loading && !error;
  const olderSettings = ready ? olderSettingsLine(olderSettingsCount(jobs)) : null;
  return (
    <div>
      <section className="panel jobs-header">
        <div className="jobs-header-row">
          <h2>
            Assessments <span className="muted">{profileLabel}</span>
          </h2>
          <div className="jobs-header-actions">
            <a className="button" href={ASSESS_HASH} data-action="assess">
              + Assess a job
            </a>
          </div>
        </div>
        <div className="jobs-header-meta">
          <p className="muted" style={{ margin: 0 }}>
            Postings you assessed on demand with "+ Assess a job", newest first. A posting a search found stays under Jobs, with every
            assessment you run from its page.
          </p>
          {olderSettings && (
            <p className="muted small" style={{ margin: "6px 0 0" }} data-role="assessments-older-settings">
              {olderSettings}
            </p>
          )}
        </div>
      </section>

      {loading && (
        <div className="panel" data-role="assessments-loading">
          <p className="muted" style={{ margin: 0 }}>
            Loading assessments…
          </p>
        </div>
      )}

      {!loading && error && (
        <div className="panel" data-role="assessments-error">
          <div className="callout danger">
            Your assessments could not be loaded.{" "}
            <button className="button small secondary" onClick={onRetry} data-action="assessments-retry">
              Retry
            </button>
          </div>
        </div>
      )}

      {ready && jobs.length === 0 && (
        <div className="panel" data-role="assessments-empty">
          <p className="muted" style={{ margin: 0 }}>
            No assessments yet for this profile. Paste a posting's address or its text under <a href={ASSESS_HASH}>+ Assess a job</a>.
          </p>
        </div>
      )}

      {ready && jobs.length > 0 && <JobsGrid jobs={jobs} visaRequired={visaRequired} from="assessments" emptyMessage="No assessments yet." />}
    </div>
  );
}
