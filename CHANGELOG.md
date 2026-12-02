# GigAI Changelog

This is the external, capability-focused history of GigAI. It describes what
an operator can do, not how the implementation works. The internal technical
history is kept in the maintainers' local notes, outside this repo.

Goal labels are milestone references, not package-version numbers. Goal order,
phase order, and release order are deliberately different; release notes must
not be inferred from a Goal number.

## Unreleased capability milestones

Backfill from the accepted Goal completion audits is intentionally tracked in
the internal changelog first. Entries added here must describe only a verified,
operator-visible capability and must link to the relevant release or evidence.

### Added

<!--
External entry shape:

#### GNN — Capability name

- What an operator can now do.
- Important user-visible boundary or limitation.

Do not include commit IDs, schema field names, test counts, or implementation
mechanics here. Those belong in the internal changelog.
-->

## Released versions

### 0.4.1

A patch release: fixes to Scout's Assessments page, to assessing a job link, to the resume PDF's Scout link and to the points editor. It changes no stored data, and your points and their words are untouched; it makes no new model call.

#### Fixed (Scout)

- **The Assessments page no longer shows a count it has not finished reading.** While its list loads it says "Loading assessments…", not "1 of 1 assessments" next to one card; if the list cannot be loaded it says so with a Retry button, and Retry shows every card. The page asks Scout only for its own list now (`GET /api/assessments` takes an optional `origin`: `quick_assess` or `job_page`; any other value is refused with `bad_enum`). A first load on any page still shows the "needs your answers" count in the top bar, and coming back to the Assessments page keeps the cards in view while it re-reads.
- **A job link whose page is only a page shell is no longer assessed as an empty posting.** Some careers pages (Avalara's, for one) hand a plain fetch only the page's frame: a title, a language picker, footer links and a cookie notice, with the posting drawn by JavaScript. Scout assessed that and stored a match with one row, "No stated requirements". It now reads the posting from the page's own job data when the page has it, and otherwise says the posting text is not available and asks you to pass the posting text (`--job-text`). A page that shows its posting in full is read as before.
- **The resume PDF's Scout link shows only a Scout that runs.** `gigai scout resume pdf` for a resume without your name and contact details printed a link to port 8765 when no Scout of the project was running (or when only another project's was), a link that opens nothing or the wrong server. The link is now this project's running Scout on the address it really runs at; with no Scout running `finish_url` is null, `scout_running` is false, and the text says to start Scout first.
- **The points editor accepts what Scout stores.** A summary line or a Skills line can be up to 1000 characters, as Scout has always stored them; the editor and the tailor instructions said 400, and the error for a too-long line now names the right limit for its kind (400 for a bullet, 1000 for a summary or Skills line).

### 0.4.0

A minor release: gigai now builds on the new gigai-core 0.1 package for its eval records, canonical hashing, statistics, model-provider contract and ledger types. Eval results, scores, digests and exit codes are the same as in 0.3.6. It changes no stored data and makes no new model call.

#### Changed

- **gigai depends on gigai-core 0.1.** gigai-core provides the eval records, canonical hashing, statistics, model-provider contract and ledger types; installing or upgrading gigai installs it (`gigai-core>=0.1,<0.2`).
- **Eval statistics come from gigai-core.** `gigai <gig> eval compare`, `gate`, `report`, `base`, `ablate` and the judge's agreement figures use gigai-core's statistics. Every number and every line they print is the same as in 0.3.6.
- **Scorers and judge prompts run on gigai-core's graders.** Exact, includes and pattern matching, and judge prompts and their scores, give the same values, answers, stored explanations and judge-prompt digest as in 0.3.6. gigai no longer ships its own copy of the vendored scorer templates; it uses gigai-core's.
- **Gigs can declare gigai up to 0.4.x.** The gigai range in a gig made with `gigai gig new` (its manifest's `core` and its `pyproject.toml` dependency) and in Scout's manifest now ends at `<0.5` (it was `<0.4`).
- **`gigai.canonical` still works for installed gigs.** It is kept as a compatibility module over gigai-core's canonical hashing, so gig content that imports it keeps working and its digests do not change.
- **A broken package elsewhere no longer stops gigai from starting.** gigai sets `PYDANTIC_DISABLE_PLUGINS` when you have not set it, so pydantic does not scan the entry points of every installed package, where one malformed package could take gigai down.

#### Added (for gig authors)

- **`InvocationResult.finish_reason`**: why the model stopped, when the provider says. Every model adapter sets it except Codex; otherwise it is `None`.
- **`gigai.evals.ledger`**: read, write and recover a gig's eval ledger (`evals.sqlite`) as gigai-core run records. Existing ledgers are read as they are; there is no migration.
- **`gig_scorer` and `core_grader`** in `gigai.evals.contracts`: turn a gigai-core grader into a gig scorer, and a gig scorer into a gigai-core grader.

### 0.3.7

A patch release: the resume PDF prints every skill. It changes no stored data, and your points and their words are untouched; it makes no new model call.

#### Fixed (Scout)

- **Every skill prints.** Since 0.1.11.5 the PDF set the Skills list on at most four lines and dropped the skills past them without a word: a 51-skill list printed 24 of its names. Now every skill prints, in the order it is stored: a list too long for four lines at the body's size is set a step smaller first (down to 8 pt, as before), and a list too long even then takes as many lines as it needs. The page count beside the slider and Auto fit count those lines, so the count is the count the PDF will have.
- **A Skills or Summary line of a tailored resume may be up to 1,000 characters, as in the master.** `gigai scout resume store` and the API's custom edit (`PUT /api/tailored-resumes/lines`) refused such a line past 400 characters while the master takes 1,000 (`gigai scout resume master edit`); the two now agree. A bullet is still at most 400 characters. The points editor in the browser still stops at 400 for every point; this release does not change it.
- **A pull-request check no longer fails when a push changes only browser tests.** "Tests of the files this push changed" (`make test-changed`) treated pytest's "no tests collected" as a failure when every changed test file belongs to the browser lane; it now prints "test-changed: the selected files hold no test this lane runs" and passes. A real test failure still fails it.

### 0.3.6

A patch release: fixes to the resume PDF and its page count. It changes no stored data, and your points and their words are untouched; it makes no new model call.

#### Fixed (Scout)

- **A two-page resume prints on two pages again, as it did in 0.3.4.** 0.3.5's fixed gap between points and its higher line-height floor pushed many two-page resumes onto a third page. The gaps tighten with the spacing slider again and the line height goes down to 11.5 pt at the tightest spacing, as in 0.3.4. The body keeps 0.3.5's Regular weight and darker ink, set a hair tighter so the same words fit; the cover letter is set the same hair tighter, so the two documents still match. A resume picked under 0.3.5 that printed on three pages usually prints on two again without a Re-pick; the page count beside the slider is always the count the PDF will have.
- **Auto fit aims at the resume's page limit.** When even the tightest spacing cannot bring a resume onto its page limit, auto fit now uses the tightest spacing, so the resume is as close to the limit as spacing can bring it. Before, it used the loosest spacing, so the extra page was as long as it could be.
- **When a resume does not fit, the message says how much to leave out.** If even the tightest spacing prints too many pages, Generate PDF and `gigai scout resume pdf` now say about how many lines to leave out on the job's page to reach the limit, instead of "remove a point or two".
- **The page count beside the slider only points to the slider when the slider can help.** "Move the slider left to reach 2 pages." now shows only when a tighter spacing really reaches 2 pages. Otherwise it says what the tightest spacing prints and about how many lines to leave out, for example "Even the tightest spacing prints 3 pages. Leave out about 4 lines to reach 2 pages."

#### Added (Scout)

- **Scout says when your contact line wraps.** A contact line that runs onto a second line takes a line the resume could use. The job page's preview and `gigai scout resume pdf` now say so in counts only, for example "Your contact line runs onto 2 lines (8 items). Each extra line costs one line of the resume; drop an item to win it back." The message never shows a value from your header and is never printed in the PDF.

### 0.3.5

A patch release: one change to how the resume PDF looks. It changes no stored data, and your points and their words are untouched; it makes no new model call.

#### Changed (Scout)

- **The resume PDF reads as separate points, not as one grey block.** Every point now has a clear gap of 4 pt below it at every spacing, the body is set in Regular weight and a darker ink, and the line height never goes below 12.5 pt (it was as low as 11.5 pt at the tightest spacing). Moving the spacing slider now changes the space between roles and sections; the gap between points stays. The employer is set in capitals, the role line reads `Title | Jun 2022 - Present` on one line with the dates after a bar, and the Summary sits under your header with no title of its own. The cover letter PDF uses the same Regular weight and darker ink, so the two documents still match.
- **A resume now holds fewer points on a page.** The room the old layout won by squeezing the gaps and the line height is given back: about a quarter fewer points fit on two pages at the tightest spacing. A tailored resume picked for two pages may now be cut a little shorter, and one you picked before may print on three pages until you Re-pick it. The page count beside the slider is always the count the PDF will have.
- **The Skills list is set down to 8 pt before any skill is cut.** The Regular body is wider than the Light one was, so a long Skills list that fitted its four lines before would have lost its last names; it is now set a step smaller (8 pt, the size of the contact line) first. A list too long even then is cut from the end, as before.
- **Scout's own ATS check reads the new layout as it should.** A role line with a bar between title and dates counts as one line, and a Summary printed right under the header counts as the Summary heading; every other heading must still be printed.

### 0.3.4

A patch release: two fixes to assessing a job by its URL. It changes nothing in the data you already have and makes no new model call.

#### Fixed (Scout)

- **A job page that only draws its text with a script can now be assessed by its URL.** Some job pages (a Workable listing, a micro1 post) show almost no text until a script runs, so Scout stopped with "the page carries no posting text" even though the page holds the full posting for search engines. Scout now reads that posting (title, company, location, description and a stated salary) from the page it already fetched; no second request is made. A page with no such posting, or with a posting too short to assess, still stops with the same message and still accepts pasted text. (gigai-9j8)
- **The assess form now says why a URL could not be read.** It used to show "The server rejected this request as invalid. Reload and try again." for a page with no posting text. It now shows the reason and a "Paste the posting text" button that opens the paste box; the job page's re-assess and a few other refusals (an assess batch already running, the profile rules on delete and archive) show their own reason the same way. (gigai-9j8)

### 0.3.3

A patch release: one fix to the resume PDF. It changes no stored data and no model call.

#### Fixed (Scout)

- **A resume PDF no longer leaves the page before the last a third empty.** The last project, the Skills and Education used to move together to a new page whenever they missed the room left by a few points. Now they break where the page ends: a page before the last is short by at most one bullet or heading, the Skills break between lines, and the last page can hold only Education. (gigai-0rs)

### 0.3.2

This release fixes what the first live `eval base` run showed about how the run picks the sets it gates and how it
reports noise. The fixes are in a new pre-registration, ladder v2; ladder v1 is kept as it was. It changes no stored
data.

#### Fixed (Scout)

- **An answer to a must-have no longer holds the resume, and the question is not asked again.** Before, a
  must-have you answered stayed "unclear" in the strict read when the model also cited a line of your master, so the
  same question came back after every paid re-assess, and an answered must-have held the resume with nothing to do
  about it. Now an answered must-have reads "You said yes", the resume is suggested, and the question is not asked
  again on a re-assess. (gigai-gyl)
- **A line drafted from your answer, added in one step.** Each answered must-have gets a suggestion with a resume line
  made from your own words (no model call). `gigai scout suggestions add-line` (and `POST /api/jobs/suggestions`
  with `action: "add_line"`, and the "Add to my master" button) adds it to your master the same way
  `resume master add` does, with the answer as its backing, checks the rows again in code, and picks the resume again.
  It makes no model call and writes an entry in the assessment's history. A retry never adds a second line, and
  `--ref LINE` settles the row on a line your master already has. An answer that says no is a gap (it draws no line
  and holds nothing back by guesswork), an answer that says both stays unclear and is not asked again. (gigai-gyl)
- **A must-have row reads "Required", not "Nice to have: Answered".** The requirements table and the job page now say
  which row the resume waits for and what to do. (gigai-83r)
- **A resume draft Scout picks by its own rules fits `max_pages` at the default spacing.** The draft is cut,
  lowest-scored line first, before it is stored, and the cut lines are listed under "Cut for length" with Restore.
  A draft that already fits is not changed. The fit leaves room for a header whose contact line wraps, so a draft
  close to the limit can lose one more line than it needs to. A draft stored by an earlier version is cut the next
  time it is picked again (Re-pick or `resume pick --refresh`). Scout's wording for a role's lines now says how many lines the role shows
  (the 11-versus-9 lines was the posting-specific cap, not a miscount). (gigai-39o)

#### Changed

- **Ladder v2: the deterministic rung no longer decides what is gated.** The deterministic rung answers each item's
  canned completion, which is the gold answer on four of the six gate-tier sets. In 0.3.1 that marked those four sets
  "saturated, not gated", so the order check (gate a) ranked four rungs on one set (ifeval) and the noise check
  (gate b) had 11 scored items instead of 100. In v2 only model rungs count when a set is tested for saturation, the
  noise items are drawn from the sets that are gated (after scoring), and the order check ranks the model rungs only.
  The deterministic rung is still run and shown; the report lists it as unranked, with the reason. The saturation line
  (97%), the limits, the number of repeats and items, the canaries and every price are unchanged. jsonschemabench was
  correctly marked saturated in the 0.3.1 run: the deterministic rung scored 34 there, but `claude-haiku` scored
  exactly 97.0, the line.
- **Ladder v1 is kept, and a gig picks its ladder by the hash it registered.** `src/gigai/evals/ladder.toml` (v1) is
  byte for byte what 0.3.0 and 0.3.1 shipped, with the same hash and the same behaviour, so a gig that pins it
  keeps working and the 0.3.1 base-run report stays valid. `ladder-v2.toml` ships beside it. A gig that pins neither
  hash is refused, naming both. A gig with no pin runs v2. v2 was registered on 2026-11-12, after the first live run,
  and says so in its header. The report and `--json` show `ladder_version` and the rules that applied.
- **Gate (b) is `measured`, not pass or fail, when the noise rung cannot fix a seed or a temperature.** This is a
  reporting rule, not a loosened limit, and it applies under both ladders. The noise rung of the shipped ladder is
  `claude-haiku`, which runs through the claude CLI. That CLI takes no seed and no temperature, so its repeats differ
  by design and gate (b) failed for it every time (0.3.1 live run: sd 5.25 at n=11, 3.06 at n=50, against a limit of
  2.0). The limits are unchanged: at most 2.0 points of sd and 10% of items flipping. The report now shows them next
  to the numbers and says which of them the numbers are over, as a fact and not a verdict. A rung that can fix a seed
  or a temperature (`gemini-flash-lite`, `gemma`), and a `--deterministic` run, keep the pass or fail rule exactly as
  before.
- **A `measured` gate (b) says how big a difference between two rungs the data can tell apart.** The smallest such
  difference is 1.96 times the square root of 2 times the noise sd, about 2.77 sd. Two rungs' suite scores can be told
  apart only if they differ by more than that. It assumes every rung is as noisy as the noise rung, and the sd comes
  from only three repeats, so it is rough. `eval base` prints it in the text report and the markdown table, and
  `--json` carries `gates.b` with `rule` (`limit` or `measured`), `reason`, `limits`, `over_limits`,
  `min_detectable_difference` and the sentence that explains it.
- **`gigai gig list` describes Scout by what it does.** The description read "Install and configure the Scout gig for
  this project.", which looks like an instruction. It now reads "Find job postings, assess them against your resume,
  and draft applications." (the same line is the help of `gigai scout`).

#### Upgrade notes

- No migration and no `config.toml` change. Rollback is `uv tool install --reinstall gigai==0.3.1`.
- A gig that registered the v1 hash keeps running under v1 rules, including the saturation and noise behaviour
  described above as fixed. To get the fixes, register the v2 hash (`ladder_sha256` in the gig's release gate).
- A job that 0.3.1 held only because you had answered a must-have has no resume yet. Run `gigai scout resume pick
  --job-url URL --refresh` for it (code only, free), or press "Pick it again" on the job page. It decides the job
  again under the new rule and adds the drafted-line suggestion.
- Installing GigAI again with `uv tool install` removes gigs installed into the tool environment; install them again.

### 0.3.1

This release fixes three problems found by the first live run of `eval base` on 0.3.0. It changes no stored data.

#### Fixed

- **One failed model call no longer ends an `eval base` run.** When a model or provider fails on a single item (for
  example a local Ollama server answering HTTP 500 for one prompt), the item is stored as a failed call with its error
  class and no score, counted per rung in the report (`failed_calls` and `failures` in `--json`), and the run goes on.
  The run still stops at the first missing key, refused request, changed local model or unrecognised error, and when
  more than 10% of one rung's planned calls have failed, naming the rung, so a dead provider cannot produce a result.
  A non-JSON reply to a schema request, or a provider refusing the schema with HTTP 400, now counts as a wrong
  answer (score 0), not a failure.
- **`eval base` now works after a plain `uv tool install gigai`.** `pyarrow`, which reads the parquet files of five
  eval sets, is now installed with GigAI (about 125 MB larger install). Before, the run stopped with "needs pyarrow".
- **The JSON Schema set now shows the model its schema.** In 0.3.0 the `jsonschemabench` requests of `eval base` did
  not carry the schema, so models could only guess and the set's scores were noise. Results of that set from a 0.3.0
  base run are invalid; rerun them.

#### Upgrade notes

- No migration and no `config.toml` change. Rollback is `uv tool install --reinstall gigai==0.3.0`.
- Installing GigAI again with `uv tool install` removes gigs installed into the tool environment; install them again.

### 0.3.0

This release adds spending limits in US dollars and two more tools for measuring a gig's model steps. It is
additive: nothing in your data changes.

#### Added

- **Dollar limits per gig, key and call.** A gig lists the keys it uses in its manifest and can give each key an
  alias and a daily limit in calls or dollars. `gigai <gig> status --json` now prints a `budget` object (what was
  spent today and what is left) and the key aliases, and a call over a limit is refused before anything is sent.
  Spending is kept in the gig's own folder (`<home>/gigs/<gig>/spend.json`), never in `config.toml`. The key for an
  alias is read from the environment variable `<NAME>_<ALIAS>`; a provider-side limit on OpenRouter keys is
  supported by the code but not yet checked against the live service.
- **A limit per click.** `gigai <gig> steps set <step> --cap-usd 0.05` caps what one call of a step may cost. GigAI
  estimates the cost from a price table kept at `<home>/prices.json` (fetched from OpenRouter's model list the first
  time it is needed and flagged as stale after seven days) and refuses a call whose estimate is over the cap, saying
  `estimated $0.06 > cap $0.05` and making no call. The cap is kept in `<home>/gigs/<gig>/caps.toml`, beside
  `steps.toml`, which keeps only the model targets. A stored call now carries its cost when the provider reports
  it, or `unavailable` with the estimate for a command-line model.
- **Ablations.** `gigai <gig> eval ablate --axis temperature --design ofat --prereg <file>` runs one factor at a time
  (or `--design l9`, nine runs for four three-level factors) over a model's settings, prompt variants, few-shot
  examples, model and judge model, and prints a table with Holm-adjusted p-values and the smallest effect the data
  could have shown. The pre-registration file is hashed before the first run and the command stops with
  "pre-registration changed" if it is edited afterwards. An axis the model target cannot move is refused up front, so
  a null result is never reported for a setting that did not change. `--max-calls` caps paid calls only.
- **Check a judge before you trust it.** `gigai <gig> eval validate-judge --step <judge> --against <labels.jsonl>`
  measures how well a judge agrees with human labels (Cohen's kappa with an interval, plus a position-swap check) and
  records the result. A judge used as a scorer is refused, naming it, until a validation passes (kappa 0.6 or more
  over at least 126 labelled items, and swap consistency 0.90 or more when measured). `--against judgebench` and
  `--against mtbench_human` run the same check on public sets; those results are recorded but do not unlock a judge.
  The nine autoevals templates and two openevals prompts the check uses ship with GigAI under their licences.

#### Changed

- `eval list` shows whether a judge is validated.
- `eval run` refuses a capped step whose output alone would exceed its cap, before the first call.
- **Gigs made by `gigai gig new`, the `baseline-behavior` gig and Scout accept GigAI 0.3.** Their declared range was
  `>=0.2,<0.3`, which refused them on this release; it is now `>=0.2,<0.4`. A gig you made earlier with that range
  needs the same one-line change in its `gig.toml` and `pyproject.toml`.

#### Upgrade notes

- Additive: no database migration and no `config.toml` change. A gig with no `alias` or `spend_cap` behaves as
  before. Rollback is `uv tool install --reinstall gigai==0.2.0`; spend files, `caps.toml` and stored prices stay in
  place and are ignored by the older version, and `steps` and `ctx.model` keep working.
- Three axes (`reasoning_effort`, `max_output_tokens`, `timeout`) cannot be ablated yet; they need request fields the
  model port does not carry.
- The existing `gigai gigs`, `gigai gig use` and top-level Scout aliases keep their deprecation lines.

### 0.2.0

This is the first stable release of GigAI 2. It adds the commands to make, install and update gigs, and two example
gigs. Everything the earlier 0.2.0 pre-releases added is included.

#### Added

- **Make a gig.** `gigai gig new <name>` writes a working gig into a folder of its own (a `gig.toml`, a command
  group, a docs page, a command manual and tests) that `gigai gig check` accepts as it stands. `--server process`
  starts you from a gig that runs a small local server.
- **Install, update and remove a gig.** `gigai gig install <wheel, sdist, project folder or name>` adds a gig to
  GigAI's own tool environment, `gigai gig update <name>` moves it to a newer release, and `gigai gig uninstall
  <name>` takes it out again (its folder and data are kept); each takes `--dry-run` and prints the exact commands it
  would run. A gig that needs a newer GigAI than the one installed is refused before anything changes. A gig is
  installed only into a GigAI that was itself installed with `uv tool install`; with pipx the command stops and says
  why.
- **`baseline-behavior`, a second gig.** It records what a web page or API returns today, records it again later and
  shows what changed. It lives in `gigs/baseline-behavior/` of the repository and is not part of the `gigai`
  package; install it from a checkout with `gigai gig install ./gigs/baseline-behavior`.
- **The eval book as a gig.** `gigai eval-book run` serves the book's lessons on your own machine behind a one-time
  token (`gigai eval-book url` prints the address), and the lessons' live panels run on the model target you bind to
  each step instead of asking for a key in the page. It ships with the book, outside this repository
  (`gigai gig install <book folder>/gigai-eval-book`).

#### Fixed

- **A step name like `1.2/judge` can be traced.** A step name that a gig's manifest declares with dots and slashes
  was refused when its first call was stored; it is now stored as declared. Names that could climb out of the gig
  folder or are empty are still refused.

#### Changed

- **The gig checker and the lint job cover `gigs/`.** The pull-request test selector runs a gig's conformance test
  when only that gig's files changed.

#### Upgrade notes

- `gigai gigs` and `gigai gig use` still work and print one deprecation line; use `gigai workpad list` and
  `gigai workpad use`.
- The ten top-level Scout command groups (`external`, `capability`, `application`, `scout-report`,
  `scout-documents`, `scout-answer`, `scout-acquisition`, `scout-import`, `scout-interview`, `scout-transfer`) are
  hidden aliases that print a deprecation line; they are removed at 0.4.0 or later. `gigai scout --help` lists the
  same commands.
- Additive: nothing in your data changes, and rollback is `uv tool install gigai==0.1.11.13`.

### 0.2.0a2

This is the second pre-release of GigAI 2. Install it by name: `uv tool install gigai==0.2.0a2`
(a plain `uv tool upgrade gigai` stays on the last stable release unless you pass `--prerelease allow`).

#### Added

- **Evaluations for gigs.** A gig that declares its steps can now measure them. `gigai <gig> eval list` shows the
  steps and their suites, `eval run` runs a step on a dataset and stores every call, `eval rescore` scores stored
  answers again with no model call, `eval compare` compares two runs (paired tests, confidence intervals and the
  smallest difference the data could have shown), and `eval gate` checks a run against the gig's gates (`ci`,
  `release`, `upgrade`) and exits 1 naming the row that failed. A paid run is refused unless it has a call cap.
  The results live in the gig folder (`<home>/gigs/<gig>/evals.sqlite`) next to the gig's own data; nothing else moves.
- **Blind labelling.** `eval label` shows one stored answer at a time without the model or the arm, records
  met / not met / unknown with a critique, and moves batches to and from files (`--export`, `--from`) so a person
  or another gig can label them. Labels are stored with who, when and the rubric used.
- **Reports.** `eval report` summarises a run with intervals and gate verdicts (`--json` for another tool; inputs are
  left out unless you ask for them). `eval report --export inspect` writes an Inspect log file you can browse with
  `inspect view`; Inspect is an optional extra (`uv tool install "gigai[inspect]==0.2.0a2"`) and is never loaded
  otherwise.
- **Public datasets.** Eleven small loaders for public evaluation sets, each with its licence and a tiny committed
  slice for offline checks; Concepts, "Eval datasets" lists what each one needs.
- **A base run.** `gigai <gig> eval base` assembles a fixed suite, runs it across a ladder of models from a free local
  one to paid ones, and checks that the measurement itself behaves: the ladder orders models the way published
  leaderboards do, repeating a run barely moves the score, three deliberately broken setups are noticed, and a
  replay of stored answers gives the same numbers. `--plan` prints the calls and the estimated cost without making
  any call, and a run without a cap on its calls is refused.
- **One model per step.** A gig can bind each step to its own model target (`gigai <gig> steps`), and the gig's code
  asks for the model by step name.

#### Changed

- **The gig checker is stricter about datasets.** A dataset shipped inside a gig with a bare package-relative path
  (`dataset = "x.jsonl"`) now fails `gig check` with "no licence on a shipped dataset"; add a licence to the dataset
  entry.
- **Pre-releases are marked as pre-releases.** Publishing a version with letters (such as `0.2.0a2`) now marks the
  GitHub release as a pre-release.

#### Upgrade notes

- Nothing in your data changes: this release is additive and your existing home is read as it is. Evaluation files
  appear only under `<home>/gigs/<gig>/` of a gig that uses them.
- To go back: `uv tool install --reinstall gigai==0.2.0a1` or `uv tool install --reinstall gigai==0.1.11.13`.
- Reproduce the headline check offline with `gigai eval-fixture eval base --deterministic --tier gate --max-calls 0`
  from a source checkout; the live base run is a separate step that needs model access and a call cap.

### 0.2.0a1

This is a pre-release of GigAI 2. Install it by name: `uv tool install gigai==0.2.0a1`
(a plain `uv tool upgrade gigai` stays on the last stable release unless you pass `--prerelease allow`).

#### Added

- **Gigs are a first-class thing.** `gigai gig list`, `gigai gig info <name>` and `gigai gig check <name>` show the
  gigs installed next to GigAI, whether each works with this GigAI, and what is wrong when one does not. Scout is the
  first gig to ship this way: it is installed with GigAI and is described by its own `gig.toml`, and `gigai scout ...`
  behaves exactly as before.
- **Gigs get their own folder.** A gig that wants to keep state gets `<home>/gigs/<gig>/` with its own small
  database; a gig that never asks for it never gets a folder. Scout keeps using its existing folders.
- **Statistics for evaluations.** GigAI carries a small, dependency-free statistics module (paired tests, confidence
  intervals, cluster-aware intervals, multiple-comparison corrections, equivalence tests, minimum detectable effect).
  It is documented under Concepts, "Eval statistics".

#### Changed

- **A registered Gig workpad is now called a "workpad" in commands.** `gigai workpad list` and `gigai workpad use`
  replace `gigai gigs` and `gigai gig use` for listing and selecting; the old two names still work and say so.
- **The ten top-level Scout command groups** (`external`, `capability`, `application`, `scout-report`,
  `scout-documents`, `scout-answer`, `scout-acquisition`, `scout-import`, `scout-interview`, `scout-transfer`) are
  hidden from `gigai --help` and print one deprecation line when used; they behave as before otherwise, and they are
  removed at 0.4.0 or later. `gigai scout --help` lists the same commands as before.

#### Upgrade notes

- Nothing in your data changes: this release is additive and your existing home is read as it is.
- To go back: `uv tool install --reinstall gigai==0.1.11.13`.
- A script that parses stdout of the deprecated aliases with `--json` is unaffected (the deprecation line goes to
  stderr there); without `--json` the line is the first line of stdout.

### 0.1.11.13

#### Fixed

- **A requirement backed by a role or a school is no longer read as lost.** A years-of-experience or degree row that
  Scout settles from your roles or your school (for example "8+ years" met by 13 years across seven roles) showed
  "not in the resume" with "put back r-…" links, a "Needs attention" item and a "held" count that included it, even
  though the job resume shows those roles and the school. The final-selection check now counts a role, project or
  school the resume shows as kept evidence; a row is lost only when none of its sources, lines or entries, is shown.
  A put-back or "show … under Left out" link names a line only, never a role or a school. A job page assessed before
  this release is read with the same rule when it opens, so it needs no new assessment; nothing stored is changed.

### 0.1.11.12

#### Added

- **Workday boards.** Scout reads 49 Workday boards of large US employers (Adobe, Intel, Nvidia, Salesforce, Visa and
  others), on 41 tenants, as the tenth hiring system. A board is read one tenant at a time, at one request a second
  within each host's `robots.txt`: the list pages first, then one detail request per posting whose title matches your
  profiles, at most 200 detail requests per board in one update; the rest are read in a later update, so the first
  update after the upgrade can take more than one pass. A posting's date is the posting's own once its detail is
  read; until then a posting Workday lists as "30+ days ago" shows as undated.
- **Add a Workday board by URL.** **Add company** and `gigai scout watchlist add` take
  `https://<tenant>.wd<N>.myworkdayjobs.com/<site>` (a locale segment such as `/en-US/` is accepted); a
  `*.myworkday.com` address is refused, as it is never a public board. A pasted Workday job URL is assessed like any
  other, and a job page's "Open on the job board" link works for Workday postings.
- **Boards GigAI does not read.** Eight Workday employers are left out because their terms of use forbid automated
  reading (LexisNexis Risk Solutions; CVS Health, including Aetna and Caremark; Amgen; Mastercard) or their
  `robots.txt` disallows the public job path (Zoom, Equifax, Equinix, ASML US). `gigai scout sources status` prints
  one `skipped: <reason> - <company> (<evidence>)` line per board, before any update has run; adding such a board by
  URL, in the UI or with the CLI, is refused with the company, the reason and the evidence. `GET /api/sources/update`
  serves the same list as `excluded`.
- **Large Workday boards read as far as 100 list pages.** A board with more than 2,000 postings is stored as far as
  read, and `gigai scout sources status` prints `partial: <company> stopped at 100 list pages` for it.
- **A job's resume is checked against your master and the posting.** The job page and `gigai scout resume pick` list
  the words and numbers a stored resume states that neither your master resume nor the posting states (a tool, a
  place, a figure, a credential), each as "not in your resume or the posting". They are checks for you to read, not
  errors: nothing is rewritten, dropped or blocked, and saving, applying and the PDF are unchanged. No model call; a
  pasted job keeps no posting text, so it is checked against the master alone and the notice says so
  (`fact_checks_posting: false`); a profile without a master is not checked.

#### Changed

- **A requirement counts as met only with a cited resume line.** Scout checks every met must-have row of an assessment: a
  met row that cites no line of your resume reads as unclear, and a met row that rests only on one of your answers
  reads as **answered** ("you said yes; the resume shows no line for it"). A tool or skill needs a line that names it
  within the posting's years window; "N+ years" is summed from your roles' dates; a degree is judged against an
  education entry.
- **Fit is capped by the must-have rows.** The shown fit is at most 49 when a must-have is not met, and at most 69
  when a must-have is unclear or answered, or an askable one is not met. Every stored fit is counted again once
  after the upgrade.
- **A posting whose only requirement list is "Preferred" asks instead of blocking.** Its rows are read as askable, so
  a gap there leads to a question, not to "not a match". A posting's stored requirement list is read again on its
  next assessment.
- **Sponsorship decided case by case has its own label.** A posting that says sponsorship is "considered on a
  case-by-case basis" is recorded as `case_by_case`, neither a yes nor a no; like the other sponsorship labels it
  never filters or gates. The Jobs list marks such a posting with the label `case_by_case`.
- **Work mode is also read from the posting text.** A posting labelled remote or unknown whose text ties a count of
  days to the office ("three days a week in our office") is read as hybrid. In an assessment, a posting that only
  lists offices in several countries no longer has its country requirement met by the list: it is met when the
  posting says the role may be done from a country you search, else it is one question.
- **A posting from a job aggregator is assessed with its employer unknown.** A posting whose "company" is an
  aggregator site (Jobgether) is marked `employer_unknown`, and the assessment is told the posting came through the
  aggregator rather than that the aggregator is the employer. Nothing filters on it.
- **A posting the board no longer lists leaves the Jobs list as live.** When a job's page reads that the board has
  removed the posting, the Jobs list is read again on return and shows it as closed, instead of keeping it live for up
  to half a minute.
- **The network notice counts ten hiring systems** ("Greenhouse, Lever, Ashby and seven more hiring systems").
- **The H-1B figure beside a Workday posting** is the employer's certified H-1B LCA count for software occupations,
  FY2026 through Q3, from the public US Department of Labor data, not a USCIS approvals count, and it has no denials
  number.
- **A programming language you list is met whatever its recency.** A must-have row that asks only for a language
  (for example "Fluency in Go") is met when that language is on your resume's skills line or in a saved answer, even
  if your last role using it ended years ago. A row that adds a domain or a years figure is read as before, and a
  language you do not list stays unmet or unclear. A "remote-friendly" posting that lists offices in a country you
  search meets the location requirement instead of asking about it.
- **Up to three red flags sit beside a job's fit score.** From the assessment's own rows, a job shows a flag for a
  place or work mode that does not fit ("San Francisco, CA - Hybrid"), for a required language you do not list
  ("Asks for Java, Kotlin") and for a years or seniority ask you may not meet. They show on the job page, the Jobs
  list, `gigai scout assess` and in the JSON as `red_flags`. They are a warning only: the fit number, the verdict and
  the questions do not change, and nothing is stored.

### 0.1.11.11

- **Repeated assessments can reuse Claude's prompt cache.** CLI helpers now run in a fixed, isolated
  working folder for each GigAI home instead of a fresh temporary folder for every call. This lets repeated
  assessments reuse Claude's cached prompt for cheaper calls, without changing the assessment instructions
  or answer format. Codex uses the same per-home isolation with safe concurrent catalog handling.
- **Assessment stage timings in the log.** Each assessment writes one log line with its stage timings,
  making it easier to see where time went. This is log-only; saved answers do not change.
- **Sponsorship stays a label, not a ranking penalty.** Ranking no longer lowers a job's score for
  sponsorship, transfer-only or work-authorization flags. The rank prompt is now `rank-v3`.
  **Scores saved by earlier versions are dropped from the current ranking, not automatically recomputed
  as a whole-store backfill.** When enabled, the background rank lane ranks recent unranked jobs for active
  roles (posted in the last seven days, or first seen then if no posting date is available). **Rank now**
  uses that same recent-unranked window, not just the visible page. **Re-rank latest 100** instead re-ranks
  the newest jobs in that window, up to two calls of 50 across roles. These actions respect the ranking
  switch, daily allowance and other running work; older jobs can remain unranked.
- **Upgrading a pinned install is documented.** `uv tool upgrade gigai` keeps a `==` version or `@tag`
  pin. To drop the pin and install the latest published version, use `uv tool install gigai --force`.

### 0.1.11.10

Learning pathways. A new **Learning pathways** tab in Scout (and `gigai scout learning`) gives you a course for a
role: lessons grouped in modules, each with short subtopics, verified documentation links, diagrams and a
hands-on practice page. It is built from public documentation and from what your own stored postings ask for, and
it is plain files served by your own Scout under a locked-down page policy (nothing in a course can reach Scout's
API). **After you upgrade** (`uv tool upgrade gigai`) the tab shows the two courses that come with GigAI; nothing
else has to be done.

- **Two courses come with GigAI:** MLOps / ML platform engineer and AI forward deployed engineer. They hold no
  postings and nothing about you. Press **Build my pathway** (or run `gigai scout learning pathway ROLE_KEY`) and
  GigAI builds one page for you on your own computer: it reads your resume (contact lines removed) with one model
  call, asks first and tells you the estimate (about 1 call, about 32k tokens, about 90 seconds), marks each lesson as known, partly
  known or new with the resume line that shows it, and counts what your own stored postings ask for. When your
  resume changes the tab says so and you can build it again.
- **A course for any role you type.** Type any role (Product manager, Director of AI enablement, ...) in the tab,
  or run `gigai scout learning generate "ROLE"`. GigAI shows a cost warning with an estimate (a course takes about
  43 to 48 model calls, about 1 million tokens and about 2 to 2.5 hours of background work), asks first, and runs in the
  background with plain progress; you can stop it and resume it. A finished course appears in the tab.
  Lessons are teachable methods and tools, not traits.
  A course uses about 1 million tokens. On an entry-level plan (about $20 a month, such as Claude Pro or ChatGPT
  Plus) that can use up most or all of your weekly limit; use a higher plan, or one of the courses that come with
  GigAI.
- **Import a course you have** with `gigai scout learning import FOLDER --role "ROLE"`; it is checked whole first.
- **"H-1B transfer only" label.** A posting that cannot sponsor new visas but takes H-1B transfers is labelled
  "H-1B transfer only" instead of "No sponsorship". It is only a label: it never holds, asks or rejects. Ranking no
  longer reads such a posting as no sponsorship; scores that carried the old flag are ranked once again after the
  upgrade.
- **The assessment sees your whole master resume.** It used to see only the lines picked by words shared with the
  posting, so a line that proved a requirement could be cut. It now reads every line, must not say "no resume
  line states X" when one does, and the resume pick can take the line it quotes. A quote the assessment
  shortens or rewords is traced back to the one master line it comes from.
- **The resume store keeps the company.** Storing an edited resume for a job a company's board lists no longer
  files it under `company/`; a posting at a company's own careers address (jobs.<company>.com) is filed under that
  company. Already misfiled folders: `gigai scout jobs-folder repair` shows what it would move (nothing moves);
  `gigai scout jobs-folder repair --apply` moves them, never merging or overwriting.
- **For maintainers:** `make learning-link-check` re-verifies the links of the shipped courses before a release.

### 0.1.11.9

One job, one assessment. Until now Scout kept an assessment, a tailored resume and its suggestions once per
role, so a job two roles found could be assessed twice and show two different resumes. Now they belong to the
job. **After you upgrade** (`uv tool upgrade gigai`) nothing has to be done: Scout reads what each role's folder
holds until the job is next written. To copy everything over at once, run `gigai scout migrate-job-stores`
(below).

- **One job, one assessment, one resume.** A job has one assessment, one tailored resume (with its spacing and
  your edits) and one set of suggestions, whichever role you open it from. Assess, re-assess after an answer,
  the resume pick, line edits, length, spacing and suggestions all read and write that one record; a role named
  on a command or a request (`--profile`, `profile_id`) is recorded as the role that asked and selects nothing.
  An assessment reads your location and work mode from the setup settings, the same for every role; a role's own
  location, countries and work mode still filter its search.
- **A job you assessed that no role found stays in your list.** A posting you assess from the Search tab or by
  its address (`gigai scout jobs assess <URL>`) used to be findable again only by searching for the same title.
  It is now a row of the Jobs list and of `gigai scout jobs list`, with its state (needs your answers, matched,
  ...), once per job, counted like any row. It has no role tag: the row says "assessed from search" (the
  command: `[in no role: assessed from search]`). A role filter lists none of them. A posting no role found
  that you did not assess is not listed.
- **A role is a tag.** The Jobs list, `gigai scout jobs list`, `gigai scout new` and their API responses list a
  job once, with `tags`: each role that found it, with that role's own rank score, best first. `--profile` on
  `jobs list` and `jobs assess` keeps the jobs that role found; it no longer changes which assessment or state a
  row shows. A job is a weak fit by its best rank among its roles. `resume brief`, `resume pick`, `suggestions`
  and `GET /api/jobs?url=` answer from the job; the commands they print name no role.
- **The same job posted once per country is one job.** 0.1.11.8 listed it as one row; now it also has one
  assessment and one resume. Assess, the resume commands and the job page work from any copy's URL and reach the
  same record for a job a role found; for a job no role found, use the URL Search shows (the posting that stands
  for the job). The record is kept under one posting of the job: its US posting when it has one, else the earliest
  posted (a job that already has a record under another of its postings keeps it there). An application
  recorded on any copy shows on the job's row, and the row's tags are the roles that found any copy; a role
  filter keeps the row for a role that found only another copy. Two copies named to `gigai scout jobs assess` are
  one model call.
- **`gigai scout jobs assess <URL>` of a posting no role lists assesses the job.** The posting is found by its
  address in the stored index and assessed once; the question says it is in no role's list. It no longer says,
  or means, "as the default profile".
- **`gigai scout migrate-job-stores`.** Copies each job's assessment, resume and suggestions out of the roles'
  folders into the job's own. It is a dry run unless you add `--apply`: it prints how many files each store
  holds, how many are kept and how many are superseded, and writes nothing. Where two roles hold the same job, the
  kept records are those of the role whose resume went with an application, else the role whose resume you
  edited, else the only role with a resume, else the newest assessment. It only copies: every role's folder is
  left as it was, nothing is deleted, and a second run changes nothing. With `--apply` it writes what it kept and
  what it superseded, per job, to `scout/job-stores-migration.json` in the GigAI home. An applied job with a
  stored resume under more than one role cannot say which one was sent; the command lists those jobs, keeps every
  one of their resumes readable, and the job page says so.
- **`gigai scout new` shows one row per job.** `gigai scout new` and `GET /api/new` list the same job posted
  once per country (or city) as one row, as the Jobs list does: its US posting when it has one, else the earliest
  posted, with the other locations on the row. US only applies with the list's default (`--us-only` /
  `--no-us-only`, `us_only`): a job posted only outside the US is not new. Every count counts jobs, not copies:
  "N new jobs", the three questions and what a yes assesses.
- **The first Jobs list after the upgrade prepares once more**, so every row shows its job's assessment.
- Assess by URL no longer leaves a database connection open until garbage collection.

### 0.1.11.8

Six more hiring systems, and the boards Scout could find on them. **After you upgrade** (`uv tool upgrade gigai`),
run `gigai scout sources update`: the new boards join your watchlist on the first update and are checked like the
others.

- **Nine hiring systems.** Scout reads the public job feeds of Workable, Rippling, Gem, Recruitee, Pinpoint and
  Breezy beside Greenhouse, Lever and Ashby. The catalog ships the 10,616 boards found and verified on them
  (Workable 2,843, Rippling 1,647, Gem 801, Recruitee 2,287, Pinpoint 565, Breezy 2,473; 245,570 postings,
  115,883 in the US); a US setup adds the 4,441 of them that list two or more US postings and are not a staffing
  agency by name, so the watchlist grows from about 10,300 to about 14,800 boards and the first update after the
  upgrade can take more than one pass. A board with a single US posting stays in the catalog and joins once a later catalog
  counts two; a board you add yourself is always watched. **Add company** takes a board or job URL on any of the nine. A Pinpoint posting has no date; a
  Rippling posting's date and description are fetched at the update for the titles your profiles search, as
  Greenhouse descriptions are; a Breezy posting's description is fetched when it is assessed.
- **Requests say who is asking.** Every request to a job board carries the `User-Agent`
  `GigAI/<version> (+https://github.com/karthik446/gigai)`: the update, the check that a posting is still open, a
  description lookup, discovery and the Exa search. Before the first request of the day to a board's host, Scout
  reads that host's `robots.txt` (wildcards and `$` included) and does not ask for an address the host disallows,
  a list or a single posting; a host whose `robots.txt` cannot be read is left alone for an hour (`robots_unknown`),
  and a `Crawl-delay` there is that host's pace, up to 10 seconds. `gigai scout sources status` prints one line per
  system that still has boards waiting or skipped from the last update (`robots_disallowed`, `robots_unknown`,
  `rate_limited`), and the same counts are in `--json`. Workable is asked at most once every two seconds (its host refuses a faster reader), whatever
  `GIGAI_SCOUT_ATS_MIN_INTERVAL_SECONDS` says: that setting can slow Scout down, never speed it past a system's
  own limit. A system that answers 429 is left alone for as long as its `Retry-After` says (up to 10 minutes), on a
  manual update too; when that is longer than the update has left, or when a system's one shared host cannot be
  read (`robots_unknown`), the rest of that system's boards wait for the next update at once instead of the
  update sitting idle (`rate_limited`, `robots_unknown`).
- **US only, and one row per job.** Search all jobs and the Jobs list have a **US only** switch (`--us-only/--no-us-only`,
  `us_only=1|0`), on by default for a US setup. It hides only postings clearly outside the US; a posting whose
  place it cannot read ("Remote" alone, no location) stays listed and says "unclear location". The same job posted
  once per country with the same description is one row listing its locations ("Remote: Estonia, Lithuania,
  Latvia +4"); **Assess** and **Mark applied** act on one posting of it, a US one if there is one (`--no-collapse`,
  `collapse=0` list every posting). The search index is rebuilt by the next `gigai scout sources update`; until
  then a search reads every company file and is slower.
- **The first `scout new` after the upgrade can list a backlog of the new boards.** Every matching posting on the
  new boards is new to you once, and a Pinpoint posting (no date) reads as posted on the day it was first seen, so it
  stays inside "last 30 days" for 30 days.
- **Assess any job Search lists, by its link.** `gigai scout jobs assess <job URL>` now assesses a posting that is
  in no profile's list (a job `gigai scout jobs search` finds whose title none of your profiles search): it is
  assessed as your default profile, or `--profile`, and the question says so before any model call. The link can be
  the job page's own address on any of the systems Scout reads. The command exits with code 1 when every link you named
  was not found or could not be assessed.

### 0.1.11.7

Search every stored posting, not only the ones your profiles hold. **After you upgrade** (`uv tool upgrade gigai`),
run `gigai scout sources update` once so the search index is built.

- **Search all jobs.** The Jobs page has a **Search all jobs** box, and `gigai scout jobs search "Senior Systems
  Engineer, Staff Systems Engineer"` does the same from a terminal (`--company`, `--location`, `--all`, `--limit`,
  `--offset`, `--json`; `GET /api/search`). It looks through every stored posting, newest first. Every word you
  type has to be in the title, seniority included; company and location words are whole words. It keeps the
  default profile's remote, US and 30-day filters until you choose **Show all** (`--all`). Results are not ranked.
  The page of results comes first and the count after it. **Save this search as a profile** ranks and assesses
  it. **Assess** on a result assesses it as the default profile (one model call, and Scout asks first), and
  **Mark applied** works too. A search stores nothing and makes no model call.
- **A local search index.** `cache/scout/search.sqlite` is built at the end of `gigai scout sources update` and
  kept current. It is a cache: delete it and the search reads every company file instead, slower.
- **A job page for any posting.** A posting that no profile holds, found by search, opens by its link and
  survives a reload. Its description is not stored, so Assess fetches the page.
- **Interview rehearsal per job.** `gigai scout story prep --job-url URL` lists, for one assessed job, the
  questions to rehearse: open questions, a "Tell me about" for each of your lines a met requirement cites, and
  the stories and answers it cites, marking what nothing answers yet. Read-only, no model call; `--profile`
  when two profiles assessed the job.
- **Personal-lab lines.** `gigai scout resume master add --lab --when "Oct 2026"` adds something you built to
  learn. It is labelled "(personal lab, Oct 2026)", refused if it says operated, owned, production, at scale,
  led, managed, years, a team size or customers, never settles a requirement as met by itself, and shows with a
  lab mark in `gigai scout resume brief`.

### 0.1.11.6

Two fixes for a job that two of your profiles hold (and one for jobs far down the list). Nothing to do after
you upgrade (`uv tool upgrade gigai`).

- **A job you applied to always opens.** After **Mark applied**, a job page opened from its address, or from the
  Applications page, could say "We have no stored posting at this address" when the profile on the page had not
  assessed the job, and you could not record Interview, Offer, Rejected or Withdrawn. The page now reads the one
  posting by its address, so an applied job, a weak fit, a closed one, and a job past the first 200 rows all
  open. The Jobs list still leaves applied jobs out unless you choose the **Applied** filter.
- **Answering a question re-assesses the profile you are on.** Answering an open question on one profile's page
  could re-assess the job for your other profile, and the page kept showing the old assessment. The re-assessment
  now runs for the profile on the page and the page shows it. `gigai scout answer --reassess` takes
  `--profile`; with no profile on a job two profiles hold, it asks which one instead of guessing, and nothing is
  saved. "Assess these" on the Jobs page with one profile chip on now assesses for that profile, and the tailor
  step reads the requirement rows of the profile it works for.

### 0.1.11.5

**After you upgrade** (`uv tool upgrade gigai`): the first read matches your stored postings once more against the
new title rules, so the first Jobs page can take a little longer. Resumes you picked before this version keep their
lines and are shown as they are; use "Re-pick · no model call" on a job (it is under "Stale: Scout's rules for
picking changed after this resume was picked"), or `gigai scout resume pick --job-url URL --refresh`, to get the new
pick of up to 20 points, and open the job page to set the spacing yourself. If the job's assessment is old, re-assess
it instead ("Re-assess · 1 model call", or `gigai scout jobs assess URL --again`). If you edited the resume, it is not
replaced: the new pick waits at the top of the card ("A new resume is ready for this job.", with Compare, Use it and
Dismiss). `resume pick --shorten` is retired and only says so.

- **The resume is a preview you can set.** On a job page the resume card shows the resume as the PDF
  prints it, one spacing slider beside it and a live page count ("2 pages", or "3 pages" with a hint to move the
  slider left). The slider's whole range changes how many points fit: below 1.0 it also tightens the line height
  (never the type size), so a 20-point resume that is 3 pages at 1.0 reaches 2 pages lower down. What you set is
  saved for that job (in a small `.layout` file in GigAI's own store, not in your jobs folder; older versions ignore it), the preview and
  the downloaded PDF are the same render, and nothing else is written.
  The preview shows a header too: yours, from `header.json`, when that file has your name (read for the
  pictures on your own page only, never stored), and otherwise a grey placeholder ("Your Name") of the same
  size, so the page count is the one your PDF will have. A PDF never contains the placeholder.
  "Show changes" and "Clean copy" are gone: a changed point is marked "Your words", and the Changed tab lists the
  changes with Restore.
- **Edit, remove or add a point beside the preview.** A list of the picked points: change a point's words, remove it,
  or add one from the lines your master left out. Each change is saved to this job's resume straight away, the
  preview re-renders, and the page count follows. Nothing reaches your master unless you ask: an edited point has
  "Save this wording to my master", which shows the old and the new words and changes that one master line after
  one confirm (other jobs take the new wording on their next pick). The button says how many lines are left out,
  "Add a left-out point (N)", or "Nothing left out".
- **A new resume waits, and a stale line is named.** When a new pick waits beside a resume you edited, the first line
  of the card says "A new resume is ready for this job." with Compare, Use it (it lists the edited points it would
  drop) and Dismiss. When your master retired or reworded a line the resume prints, the card names that line with
  "Remove it from this resume" or "Use the new wording"; neither calls a model.
- **The pick no longer counts pages.** It takes up to 20 points by score (must-cover lines first) and leaves the
  page to you and the slider, so picks are no longer stopped at 14 points "cut for length". "Shorten
  automatically" is gone (the slider and Remove a point replace it). Older roles with no point still appear as
  one line each.
- **A tighter page.** Education is one line per degree; "Earlier experience" has no title of its own when it lists
  three roles or fewer; Skills are at most four plain lines (the posting's terms first, no duplicates, a long list
  is cut at the end); the Summary is a paragraph. A project's tech line sits on its title line, no page holds only
  Education or Skills, and below 1.0 the gaps tighten faster, so a 20-point resume with every block reaches two
  pages around 0.85.
  A role or a project can now split across two pages (its heading stays with its first bullet, and a bullet of up to
  four lines stays whole), so a page no longer ends with a wide empty band before the next block.
- **Fit and rank at a glance.** The Jobs list shows a Fit chip ("Fit 92% · 19/22", green for a match) and a Rank
  chip ("Rank 92") under each title, and an assessed job page shows its fit and rank in the top-right box.
- **Assess all can be cancelled and shows progress.** The dialog closes when the batch starts; the page shows
  "12 of 50 assessed" and a Cancel ("Cancelling: finishing the N in flight": calls already running finish and are
  kept, nothing else starts). `gigai scout jobs assess --cancel` does the same from a terminal. Stopping Scout ends
  its own model calls. The button says what it will do ("Assess top 50 of 177"), and the dialog says the estimate and
  what the low-rank checkbox does ("Include the 105 low-ranked ones in the pool (still 50 per run)"). A row listed
  for another profile has a link, "Or assess as" and that profile's name.
- **Jobs you applied to leave the list.** After **Mark applied** a job (and the ones that moved on: interview, offer,
  rejected, withdrawn) is left out of the Jobs list, its counts and "Assess top 50", and out of `gigai scout jobs
  list` and `gigai scout new` (they say how many). The **Applied** chip shows the count ("Applied 7") and lists them;
  opening or assessing one by its address still works.
- **Fewer wrong titles.** A job title that names a broad family ("Forward Deployed Engineer", "Staff AI Engineer")
  or carries a qualifier ("Staff Software Engineer, AI Platform") now matches by its own words, not every posting
  of the same function.
- **Safer copies of a home.** A resume read from a copied GigAI home is now written back to that copy, not to the
  original.

### 0.1.11.4

**After you upgrade** (`uv tool upgrade gigai`): resumes you picked before this version keep their
lines; to get older roles listed and a layout that fits two pages with your header, pick them again
("Re-pick" on the job page, or `gigai scout resume pick --job-url URL --refresh`). New resumes are
saved in a jobs folder, one folder per role (see below); your old resumes folder is left as it is, and
`gigai scout jobs-folder migrate --dry-run` shows what would be copied. If you use the cover-letter
skill or any other agent skill file, write it again so it has the new text:
`gigai agent-skill --out FILE --force`.

- **A cover-letter skill for your agent.** `gigai agent-skill` now has a second section: your agent
  reads the job, the master line behind each requirement and your own letter, and writes a one-page
  letter in your voice beside the job's resume (`<jobs folder>/<company>/<role>/cover-letter.md`),
  with a claims file that traces every factual sentence to a master line. It never invents a skill or
  a number, lists what the master cannot prove, never sends anything, and never types your contact
  details. `gigai scout cover-letter brief --job-url URL` hands it the posting, the requirement rows
  and the master lines in one call; `gigai scout cover-letter pdf --in FILE --out FILE` makes a
  one-page PDF with your name and contact line from `header.json` (never written into the jobs or
  resumes folder).
- **One folder per role.** Each job's resume is `<jobs folder>/<company>/<role>/resume.md`
  (`~/Documents/GigAI/jobs` by default; `gigai scout jobs-folder` shows or changes it, and Settings has
  a Jobs folder panel). Two roles at one company are two folders, no name holds a date, a `resume.md`
  you edited is never replaced, and the job page shows the path with an "Open folder" button. The folder
  never holds a PDF, a name or contact details.
- **Old roles no longer vanish.** A role whose lines were all cut to fit two pages is now listed as one
  line (title, employer, dates) under "Earlier experience", so a 14-year career no longer reads as 8.
  The two-page fit counts those lines. The pick also keeps room for your header.
- **Your master says when it has no education.** `master show`, the Master page and the job's resume
  card say "Your master has no education" with an "Add education" action, and `master init --from FILE`
  tells you when lines of your file look like a degree but were not read as one.
- **Closed postings.** Opening a job, assessing it, making its PDF or marking it applied checks that the
  posting is still on its board (one polite request, remembered for an hour; only a "not found" answer
  counts as closed). A closed posting is marked Closed and left out of the list and out of batches, and
  nothing is assessed for it. When the company's own page for an open job is down, the job page says so
  and links the job board.
- **Your edit survives.** A suggested new pick is only applied over the resume it was made beside, an edit
  clears an old suggestion, an unreadable stored resume is left as it is, and a file made from an older
  version of a resume says so instead of failing on a line length. The Re-pick button says what it will do
  when you edited the resume.
- **Fewer pointless questions and untruthful suggestions.** More requirements your master already states
  are settled from your own line (a tool named anywhere in it, a question on a requirement the model
  already met, one track of an "X or Y"); a suggestion that calls your resume silent on something it
  contains, or "only in Skills" when a role says it, is dropped; so is one that names a city no text of
  the job mentions. Each stored assessment now records counts of what these checks did.
- **Safer fetches of addresses written by job boards.** A posting's own address is text a stranger wrote.
  When GigAI asks a company's page whether a job is still up, or fetches a stored posting's page for its
  text, it now looks the name up once, refuses anything that is not a public address (your own machine,
  your network, the cloud metadata address), connects to exactly the address it checked, and checks every
  redirect the same way; board names and job numbers must be plain names. An address you type yourself is
  fetched as before.
- **Smaller fixes.** The Jobs card shows "No sponsorship" or "Sponsors visas" whether or not there is an
  H-1B figure; the job page for a link written without the slash before the query finds its posting, and
  a link we do not know says so instead of returning to the list; the stored-resume preview shows the
  Other section; a job page for a closed posting says so and links the posting; the release screenshots
  build passes its privacy check again.

### 0.1.11.3

**After you upgrade** (`uv tool upgrade gigai`): the first read matches your stored postings once more
against the new country and title rules, so the first Jobs page after the upgrade can take a little
longer. Jobs you picked a resume for before this version keep that resume; to get the one that fits two
pages with a header, use "Pick it now" (or `gigai scout resume pick --job-url URL --refresh`) on them.

- **"Pick it now" works.** A job that was assessed but had no suggested resume could not be picked again:
  the button always failed. It now picks the resume from your master without a model call, keeps a resume
  you edited as a proposal, and says in plain words when it cannot (no master, a resume you put in by
  hand, an old assessment that needs a re-assess). `gigai scout resume pick --refresh | --draft` do the
  same.
- **The PDF fits the pages the pick says.** The picker now keeps room for the header, so a resume that
  fills two pages is no longer pushed to a third by the header. Generate PDF also tightens its spacing
  and compacts the skills before it gives up, and when a resume still cannot fit it says so and offers
  "Shorten automatically" (`gigai scout resume pick --shorten`), which leaves out the weakest lines and
  tells you which. The header is one line: your name, then location, work authorization, links, email
  and phone joined with " | "; links show without `https://` or `www.`.
- **Generate PDF is in the Suggested resume card**, next to the picked resume, with an optional **Work
  authorization** line (for example "VISA: H1B") that is filled from your sponsorship answer each time
  and printed in the PDF header only. It is not remembered and never written into your master or your
  resumes folder. The Suggestions card is collapsed to one line below it.
- **Your own header file.** Keep your contact details in `~/Documents/GigAI/header.json` (name, email,
  phone, location, work authorization, and `github`, `linkedin`, `website` as plain ids, or `links`).
  Generate PDF fills its form from it ("Filled from <path>") and `gigai scout resume pdf --header FILE`
  uses it; "Save these details" in the form writes it for you (only when you click it, readable by you
  only, and it asks before replacing). GigAI only reads it when it makes a PDF: it is never stored,
  logged, sent to a model or shown to your agent. Values that are empty or start with `REPLACE` are
  skipped, and a file with no name is refused with a plain message. The docs show an example with
  made-up values.
- **Country filter defaults to the US.** A location that names a region or country outside your
  countries (Europe, EU, Asia, "Remote (Germany)", "London / Remote") is not listed. A job that says
  only "Remote" or "Anywhere" counts as US. New profiles start on the US.
- **Titles to avoid works, and the title must match as a whole.** A posting whose title has a word you
  avoid is not listed. "Staff Training Engineer" no longer passes for "Staff Engineer"; titles that
  extend your role after a comma or dash ("Staff Engineer, Payments") still do. Sponsorship is a label
  and never hides a posting.
- **Jobs cards and the job page: the company's H-1B approvals** next to the sponsorship label ("Sponsorship
  not stated · 32 H-1B approvals"), shown only when there is a figure, and an **Applied badge**
  ("Applied · Oct 6", then Interview, Offer, Rejected or Withdrawn as the status moves on) with an
  Applied filter.
- **The Jobs page updates by itself** when ranking finishes: the ranking row, the counts and the list
  refresh without a reload. The requirement table says "Required" or "Nice to have" (no row ids), the
  "Weak fit" tooltip is in plain words, and the re-rank question counts the same 7-day window as the
  page.
- **Fewer pointless questions.** A requirement your master already states (a tool in your skills line,
  a skill named in a role, years that your dated roles add up to) is met from your own line and its
  question is not asked. A suggestion that says your resume is silent on something a master line
  contains is dropped, and a cited line is always one verbatim line of your master.

### 0.1.11.2

- **A posting with too few requirements is no longer a perfect match.** A match read from fewer than 4
  requirements says "thin posting, not enough requirements to score" in place of "Matched · fit 100%", on
  the Jobs list, the job page, in the terminal and in the API (each row says `thin_posting`, and its `fit` is empty: no percentage is shown or served for it anywhere). Thin
  postings are listed after the real matches: below every other assessed posting and every posting that
  is not assessed yet, in the Jobs list, `gigai scout jobs list` and `gigai scout new`; nothing is
  hidden. A match with no requirement about the job at all (none read, or only "No stated
  requirements") is not a match: it has its own state (`thin_posting`), is not counted or filtered as
  matched, and is listed last of all. Assessments already stored are covered; nothing is re-assessed.
- **Jobs are ordered by rank again; a low rank is listed last, never hidden.** The Jobs list, `gigai
  scout jobs list` and `gigai scout new` are ordered best fit first: assessed postings by fit, then the
  rest by rank, then the newest. A posting that is not assessed yet and ranked below 50 stays in the
  list, after the other ranked postings, under a plain "Ranked low (N)" divider: it can be opened,
  selected and assessed like any other (`--state ranked_low` lists only those; each row says
  `ranked_low` in the JSON). A posting that is not ranked yet comes after them and says "not ranked
  yet". Sponsorship stays a label and never hides a posting.
- **A changed master offers a re-rank.** A rank is made against your resume, so when your master (or the
  resume a profile uses) changed after the postings were ranked, the Jobs page says "Your master
  changed since these postings were ranked" with a "Re-rank" button. It opens the same "Re-rank latest
  100" question (the calls are shown first; nothing is ranked without your yes, and it stays inside the
  100 rank calls a day), so a posting ranked low for experience your master now has can move up. The
  API says it as `ranking.stale_resume`.
- **Assess the top 50 by rank.** The Jobs page shows "N not assessed" with an "Assess all" button. It
  asks first, as before: the top 50 by rank, the estimate, the model and how many are left after these
  50. `gigai scout new`, "Assess these" and the API take the same top 50 by rank instead of the newest
  50; postings you select or name are still the ones assessed. While ranking is still running, the page
  and the question say how many postings are ranked so far.
- **The Jobs page shows the ranking, and ranks from the page.** One row above the list is always there:
  "Ranked 52 of 57 (last 7 days) · 5 not ranked yet", with "Rank now" and "Re-rank latest 100". "Rank
  now" ranks the postings not ranked yet: the page shows "ranked X of Y" as it goes and refreshes the
  list. "Re-rank latest 100" ranks the newest 100 again, also the ones already ranked, in at most 2
  model calls; it shows the cost (the calls, and today's count) before anything runs, and nothing runs
  until you approve. Both stay inside the daily cap of 100 rank calls: a re-rank that today's calls do
  not cover is refused and makes no call. A button that cannot run is greyed and says why ("Rank now:
  nothing to rank" when everything is ranked; "ranking is off", and the line says how to turn it on).
  When the list cannot be read the row says "Ranking status unavailable". The API is
  `POST /api/postings/rank`.
- **A tab left open over an upgrade says so.** After an upgrade and a restart, a Scout tab that stayed
  open kept running the old page against the new server (it could miss what is new, such as the rank
  row). The page now notices when the server serves a newer page than the one it runs and shows "Scout
  was updated" with a "Reload" button. It never reloads by itself.

- **Ranking is back, on its own switch.** The background pipeline stays off and nothing is tailored, but
  ranking runs again: the Scout server ranks when it starts (so an upgrade ranks what is not ranked yet
  without waiting for a sources update) and whenever new postings arrive, with no approval. It ranks
  postings posted in the last 7 days (a posting with no date uses the day it was first seen), up to 50
  a call, within the same daily call cap as before; a ranked posting is not ranked again. `gigai scout
  pipeline status` shows "Ranking: on|off"; `rank.enabled` in the background settings turns it off.
- **The job page shows the whole posting.** The description is no longer cut to one short paragraph; a
  preview that is still cut says so, and an assessment of a posting longer than 12,000 characters says
  that only the first 12,000 were assessed.
- **Onboarding:** work mode starts on Remote-only for a new profile (a stored choice is kept), the
  sponsorship answer no longer says "hard filter" (it is a label, nothing is filtered), and the Companies
  step is gone (4 steps; company lists stay in Settings). The assess dialog says "Assessing N postings…"
  while it runs. A job address that differs only by a trailing slash before the query now finds its
  posting, and a job assessed from an address says so instead of "Job not found".
- **Docs:** the Install page pins the current version, the pipeline-off and picked-resume behaviour is
  described as it is, and "Start fresh" explains how to reset and start again from a resume file.

### 0.1.11.1

CI: one cut-down lane for the PR and the release pre-check (about 5 minutes). The full suite, the browser
tests, the 290k-posting gate and the macOS smoke move to a non-blocking full run, nightly and after each
release. No product change.

### 0.1.11

GigAI is now an alpha (it was labelled pre-alpha). Tailoring is switched off: the resume for a job is
picked from your master, word for word. The assessment picks the lines, and GigAI checks that the lines
it shows are lines you wrote. The removal of tailoring and the pipeline rework are in 0.1.11.1. There is
no migration and no schema change in this version. Read "After you upgrade", "Known limits" and "Not
proven".

#### What changed for you

- **The assessment lists what the posting asks for, and holds the verdict until you have answered.**
  Each requirement is a row marked required or optional. A required row your resume does not show and
  you have not answered is "Needs your answers"; a required row you have confirmed you do not meet is
  "Has a gap". Rows that are only examples ("such as Python, Go or Rust") and nice-to-haves never hold
  the verdict. A job with a gap gets no resume of its own until you ask for a draft.
  <!--V9--> Sponsorship and work authorization are shown as a label on the job. They never hold a
  verdict and never decide whether a resume is made. <!--/V9-->
- **The resume for a job is picked, not written.** The assessment names the master lines that answer
  each requirement, the code fits them to two pages, and a recent role always shows at least one line.
  A line a requirement cites is not cut for length while an uncited line stays. The job page shows what
  was Picked and what was Left out, and says why.
- **Suggestions.** Where your resume could say more (a word the posting uses for something you already
  did, a line to move up), the job has a suggestion with the line it concerns. You dismiss it, or
  resolve it by editing the resume (`resume store --resolves`). An answer goes into a role only when it names that role. Nothing is
  applied without you.
- **An agent can do the wording with you.** `gigai scout resume brief --job-url URL` gives your agent a
  two-part brief: your master with its line ids, and the job's requirements and suggestions.
  `gigai scout resume store --in FILE --job-url URL` hands the edited resume back and runs a check: a
  line must be a line from your master, a line reworded from one with the source named, or a claim an
  answer of yours states. A line that states something none of them state is refused, and the refusal
  says which line and why. The check is a rule on wording, not a judge of truth: it can refuse a true
  line and pass a loose one. (`gigai scout resume tailor` still exists in this release and is switched off by default.)
- **Line notes.** A line or an entry in your master can carry a private note
  (`gigai scout resume master edit ITEM --note "..."`, `--clear-note`). A note steers the pick and
  appears in the brief. It is never written into a resume or a PDF. It is sent to your model, once and
  labelled "private note", in the assessment.
- **`gigai scout resume pick --job-url URL`** shows the stored job resume: who picked it, Picked and
  Left out, the gate, what is out of date, conflicts. It makes no model call. `--refresh` picks again
  from the stored assessment, `--draft` makes the draft for a job that has a gap, `--use-proposed`
  takes a new selection that waited. A resume you edited is never replaced by itself; a new selection
  waits as "proposed". `gigai scout suggestions` has `list`, `add`, `resolve` and `dismiss`.
  `resume store --fit` lets code cut a resume over two pages by the pick's rules; without it a long
  resume is refused with its page count.
- **One profile is the default** for `resume brief`, `resume pick`, `suggestions` and `resume store`;
  with two profiles and none marked default they ask which.
- **Never more than 50 at a time, newest first.** An offer to assess many postings acts on the newest
  50 (this began in 0.1.10.11). <!--N7--> `gigai scout new --yes`, `--reassess-stale`, `jobs assess`
  with a filter, "Assess all new", pipeline runs and approvals work on one page of 50 and say how
  many are left; `--page N` takes the next. Naming more than 50 jobs in one `jobs assess` is refused
  with the count. `--all` exists on the command line and asks once more with the real number.
  <!--/N7-->
- **The editor is optional.** Setup no longer needs one. With none set, `gigai open` says so and
  names `--editor` or `EDITOR`; everything else runs.
- **The job page** shows the suggested resume, Picked / Left out, the suggestions, the gate state, and
  Apply, which downloads the PDF of that resume.

#### After you upgrade

- **The background pipeline is OFF by default in 0.1.11.** A home whose settings explicitly enable it
  keeps working as it did on 0.1.10.
- **Do not go back to 0.1.10.x after you use this version** if you used these two things: a 0.1.10.x
  binary refuses a config that has no editor, and it drops line notes when it writes a master revision
  (see below). Nothing was changed in your stored files at upgrade: there is no migration. The downgrade
  was not run by hand: see "Not proven".
- **Every assessment made before 0.1.11 reads "older prompt".** They keep showing. Re-assessing is
  your click, and the offer is the newest 50.
- **Your notes are dropped if a 0.1.10.x binary writes a master revision.** Do not edit the master
  with an older GigAI once you use line notes.
- **Resumes tailored on 0.1.10 stay.** Nothing is rewritten at upgrade. One you edited, or one the
  old tailoring made, is never replaced automatically; a new selection waits as "proposed" and "Use
  it" replaces it. Lines the old tailoring reworded show the rewrite and its original.
- **Other lines cut for length have no Restore.** When the page cuts lines of an "Other" section to
  fit two pages, there is no Restore for them; the cuts in your other sections can be restored.
- **`gigai scout resume tailor` still exists and is switched off by default.** It is removed in
  0.1.11.1.

#### Known limits

- A posting that is only bullet fragments (no sentence and no requirement wording) is refused as having
  no readable posting; paste its text.

#### Not proven

- **Accuracy on real postings is the point of this release and is reported separately:**
  15 unseen real postings of one person, fully correct by an answer key built blind (fourth set):

  | Model | Fully correct | Unnecessary questions | Seconds per call (mean) |
  | --- | --- | --- | --- |
  | Claude Code, `claude-opus-5-5` (pinned, the default) | 14 of 15 | 0 | 37.0 |
  | Claude Code, `claude-sonnet-5-5` | 12 of 15 | 4 | 24.1 |
  | Codex CLI, default (`gpt-6-astra`; the adapter does not report the model) | 10 of 15 | 9 | 38.5 |

  No invented facts in any row. One call failed on each Claude row (a correct answer the "too few
  requirements" guard refused; fixed, and still counted as a failure here). One person's master; the ask
  side is thin on this set. An assessment made with a model other than the Claude reference says so.
  Read the standard, the method, the per-point columns and what the test cannot show on the
  [accuracy page](https://karthik446.github.io/gigai/scout/accuracy-0-1-11/) of the docs.
  A real install of the candidate on a real home, with the time of each step, is on the
  [real-run check page](https://karthik446.github.io/gigai/scout/real-run-0-1-11/).
- A real agent session through the brief and the hand-back, on Claude Code and on Codex, was not run
  when this was written. The Codex sandbox on this flow is untested.
- The hand-back check's refusals of true lines were measured on synthetic text only.
- Requirement lists from the two model CLIs for the same posting differ in places; the verdict and the
  gate agreed on the sets tried, the lists did not always.
- The downgrade path above was read from the code, not run.

### 0.1.10.11

Speed, and the fixes from the first days of daily use. On a store with a lot of finished work a save
no longer takes minutes (saving your preferences took about six minutes and now takes about a second
and a half), and the first Jobs load of a day no longer waits for every company to be matched again.
A posting says when it was posted, when its board last changed it, or when Scout first saw it, and a
Greenhouse posting's date is the day it went up. An old assessment can be re-assessed from its job page.
`gigai scout resume master init` reads resumes the way people write them, and a heading that is a link
keeps its name. A resume made from your master resume keeps the lines its job's assessment points to
and the project or role the posting's title is about. An offer to assess many postings acts on the
newest 50 at a time. For an agent, the assess preview says what would be sent, a failed assessment
says what happened, and the guide names the three approvals. `gigai doctor --repair-journal` finishes
a save that a crash cut off. The first steps of a new user were walked through from a fresh install,
and the docs and messages that sent them wrong are corrected. Scout's memory no longer grows with
every resume pick. Several saves still take more than a second: see "Still slower than one second".
Read "After you upgrade".

#### After you upgrade

- **One more preparation of the postings, once.** The first Jobs load, or the first `gigai scout new`,
  after you install this version prepares every company's postings again, in the background: about 7
  seconds with 290,000 postings from 10,350 companies on our test machine, longer on a slower one. The
  list you had is shown meanwhile, with progress. Nothing is lost and nothing needs to be done. The
  same preparation puts every Greenhouse posting under the day it was posted (next note). If you ran
  an earlier build of 0.1.10.11, the postings are prepared once more.
- **Greenhouse postings get their posting day; your next sources update finishes it.** Until now Scout
  kept the day a Greenhouse posting last CHANGED as its date. After the preparation above, a Greenhouse
  posting shows the day it was posted wherever the company's stored list has it, and "first seen"
  otherwise; the 7 days and 30 days filters go by that day at once. Your "posted within" window goes by
  it for a company after the next `gigai scout sources update` (or "Update sources") has checked that
  company: the update reads each Greenhouse company's list once more with the request it makes anyway
  (no extra request; a company whose list did not change is read again from what is stored). Until
  then a Greenhouse posting that is older than your window can still be listed. No posting is marked new
  or changed by this.
- **Ashby postings that had no text get it; your next sources update finishes it.** Some Ashby boards
  send a posting's description as HTML only, and Scout stored no text for such a posting (see "Fixed").
  One that is already in your list can be assessed at once. The next `gigai scout sources update` reads
  each Ashby company's list once more with the request it makes anyway (no extra request); a posting
  that gets its text this way is then found by a keyword search and counts once as changed in a
  search's "new or changed since the last search". No other Ashby posting is marked new or changed.
- **Resumes made from your master resume are made again, one job at a time.** The rule that picks the
  lines for a job has a new version (`sel-4`, see "Master resume: the lines picked for a job"). A
  profile's stored selection stays as it is until you refresh it. Every tailored resume the background
  pipeline made from your master is out of date under the new rule, so there are as many to make again
  as you have such resumes stored. None is made again at once: each is made again when the pipeline
  next works on its job (after an answer that job asked for, a change to its profile, or "Process
  now"), as one tailoring within the pipeline's limits (10 jobs per change, the daily cap on model
  calls). The pick itself is about 0.2 seconds a job, in the background. A resume you edited or
  attached yourself is never replaced.
- **Old assessments: the re-assess offer is the newest 50 at a time, and it says the size.** This
  version makes no assessment old. But if you came from 0.1.10.8 or earlier, 0.1.10.9 marked every
  assessment made before it "old assessment: older prompt", and `gigai scout new` offers to re-assess
  them. On a large store that is a big number: one store had 574 marked old, 422 of them ranked 50 or
  more, and re-assessing all 422 was quoted at about 422 model calls, 9.9 million tokens and 4.9 hours.
  The offer now acts on the newest 50 and never more, and says the real total, the 50 and what the 50
  cost: "422 have only an old assessment; re-assess the newest 50 of 422? ~50 calls, ~1170k tokens (372
  more after these 50)". For that store, 50 are about 1.2 million tokens and 35 minutes. Nothing is
  re-assessed unless you say yes. An old assessment stays readable, the same command again takes the
  next 50, and a job page re-assesses its own job in one call.
- **A bare `gigai scout run` no longer stops another home's Scout.** If you keep more than one GigAI
  home (`--home`), `gigai scout run` used to stop whatever Scout held the port. It now stops only a
  Scout of its own home; for another home's it ends with one line that names the port and that home
  and says to pass `--port`. A Scout whose command line names no home (one started by hand) is not
  stopped either: stop it yourself or pass `--port`.
- **Nothing else changes.** Which jobs are checked again after a change, and the limits on them, are
  what they were.

#### Faster

Measured on a test store of 290,000 postings from 10,350 companies, with 2 profiles and 100 jobs per
profile that the background pipeline had finished, on a quiet machine. "First call" is the first one
after Scout starts (a command such as `gigai scout resume add` is always a first call): the slowest you
would see. Scout keeps its store's history in git and starts a git process for every question it asks
of it; the count is in the table because, unlike seconds, it does not move with how busy the machine
is.

| What you do | 0.1.10.10, seconds | Now, first call | Now, median of 3 calls | Git processes, 0.1.10.10 | Now |
|---|---|---|---|---|---|
| Save your preferences | 372 | 1.6 | 1.0 | 45,234 | 110 |
| Rename a profile | 274 | 1.2 | 0.65 | 22,812 | 75 |
| Answer a question many jobs asked | 249 | 1.9 | 1.45 | 30,020 | 130 |
| Edit a master resume line both profiles show | 244 | 3.4 | 2.6 | 21,410 | 302 |
| `gigai scout resume add` | 116 | 2.5 | 1.7 | 9,890 | 166 |
| Refresh a profile's selection from the master | 100 | 7.0 | (one call) | 9,962 | 196 |
| Answer a question no job asked | 6.8 | 1.4 | 1.0 | 218 | 100 |
| Add a master resume line | 5.6 | 1.6 | 0.97 | 199 | 106 |
| Retire a master resume line | 5.8 | 0.96 | 0.96 | 199 | 106 |
| Create a profile | 3.3 | 1.1 | 0.60 | 129 | 78 |
| Assess from the job page (GigAI's own time; the model's is extra) | 1.8 | 0.31 | 0.11 | 185 | 27 |
| Open a job page | 1.9 | 0.45 | 0.07 | 172 | 34 |
| The Jobs list on a Scout that just started | 0.81 | 0.59 | 0.13 | 40 | 40 |

The 0.1.10.10 column is the same test on a busy machine: its seconds would be lower on a quiet one, its
counts would not.

- **Saving no longer takes minutes once the background pipeline has finished jobs.** Saving your
  preferences, renaming a profile, adding a resume, editing a master resume line your profiles show, or
  answering a question many jobs asked made Scout check every finished job for changes, and each job's
  check read the same profile, answers and master resume again. The check now reads what the jobs
  share once. Which jobs run again after a change, and the limits on them (10 jobs per change, the
  daily cap), are what they were.
- **Three more things are out of every save.** Saving an answer first read the stored record of every
  watched company (one answer opened about 11,000 files with 10,350 companies; it opens about 660):
  it now reads the answers and what they cite. Every save of an answer, a master resume line or a
  resume rebuilt an internal index of your records before it replied; on a store with a watchlist that
  rebuild had been failing every time, after about half a second of work, and was thrown away. The
  index is now brought up to date in the background when Scout starts, and no save waits for it. And
  each time the store checked that a folder is its own, it started 7 git processes; it starts 3, and
  one save no longer repeats the check for every step.
- **The first Jobs load of a day.** Every watched company used to be matched again the first time you
  opened Jobs, ran `gigai scout new` or clicked "Assess these" after midnight UTC (a wait of 7 to 11
  seconds with 10,350 companies, every day). Now only the postings that just became older than your
  "posted within" window are looked at, and no company is matched again for it: with the app running,
  that first load is as fast as any other (0.1 to 0.3 seconds). The window itself works as before: a
  posting leaves the list on the first load of the day after it becomes too old.
- **The job page, the pipeline status, and assessing or tailoring a job.** The job page, the lists of
  assessments and answers, the pipeline status, "Assess", "Assess these", "Tailor resume" and "Process
  now" checked your store again and again within one request. They now check it once: the time GigAI
  itself spends on one of them (the model's own time is extra) went from 0.7 to 2.2 seconds down to
  0.04 to 0.35 seconds, measured on a busy machine before and after. A batch (`gigai scout new`,
  "Assess these") checks once for each posting it assesses too. The job page reads only its own job's
  assessment and tailored resume, not every one you have stored, and the pipeline status, which the
  Background pipeline panel in Settings reads, no longer looks up the project once for every job it
  lists.
- **"Assess these" no longer waits for the Jobs list to refresh.** While the list is being matched
  again in the background, the question is answered from the list you see. A posting the refresh is
  still working on is assessed when the refresh is done, as before.

#### Still slower than one second

The bar is one second for anything you wait on. These are still over it, measured as under "Faster"
(the same store, a quiet machine); they are next in line, not done in this version:

- **Refreshing a profile's selection from the master: 7.0 seconds.** `gigai scout resume master
  selection refresh` (and `POST /api/master/selection`). It makes 3 writes to the store; where the
  rest of its time goes has not been measured yet.
- **Editing a master resume line that two profiles show: 3.4 seconds** (2.5 to 2.6 after the first
  call). One edit is 8 writes to the store: the line, then each profile's selection and resume written
  again.
- **`gigai scout resume add`: 2.5 seconds** (1.6 to 1.7 after the first). 3 writes to the store, in a
  command that starts fresh every time.
- **Answering a question many jobs asked: 1.9 seconds** (1.4 to 1.5 after the first). One write, and
  the jobs that asked are looked up for the pipeline.
- **Saving your preferences, answering a new question, adding a master resume line, renaming or
  creating a profile: 1.1 to 1.6 seconds on the first call after Scout starts,** 0.5 to 1.0 seconds
  after it.

What is left in each of these saves is the store's own write (its journal: one entry is a git commit
with the checks around it) and the store reading its own state again before and after it.

Also over a second, measured on a second test store (20,720 companies, about 290,000 postings, 2
profiles) with each command run twice:

- **`gigai scout sources update`** asks every company that is due: against 20,720 local test boards it
  took 76 seconds, then 39 seconds. The `gigai scout new` after it matches every company again (8 to 9
  seconds there), not only the ones that changed, because the update writes every company's "checked"
  time.
- **`gigai scout resume master selection refresh --all`**: 7 to 9 seconds for the two profiles (one
  refresh for each).
- **`gigai scout resume master init`: 1.3 to 2.5 seconds** (1.3 to 1.5 with `--dry-run`), and
  **`gigai scout resume tailor`: 1.2 to 2.1 seconds** of GigAI's own time. Where their time goes has
  not been measured.

#### Master resume: the lines picked for a job

- **A resume made from your master resume no longer gets worse when the master gets better.** Adding
  strong lines to your master could push other strong lines out of the resume for a job and leave
  older, general ones in: for length the oldest roles went first and then lines were cut by a score
  that favoured what your profile already showed, with a fixed minimum of lines for every recent
  role. Now the lines are picked for what the posting asks: every requirement of the posting that
  your master can support keeps a line, and it keeps the strongest one (a line backed by a story or
  an answer, then one that states a number). How recent a role is only breaks a tie: an older role's
  line stays when it is the only evidence for a requirement, while recent lines that support nothing
  the posting asks for are cut first. No role is printed without a line, and every recent role keeps
  at least its best one.
- **A job you assessed keeps the lines its assessment pointed to.** An assessment says which lines of
  your master back each requirement, and it reads them by meaning: the line it points to may share no
  word with the requirement. The pick for that job keeps one of those lines for every requirement
  the assessment found evidence for, the required ones first, before any line chosen by shared words.
  A job with no assessment is picked by words.
- **A job's resume keeps the project or role its title is about.** A posting's title says what the
  job is about (`... Agent Platform`). The pick did not read it: a project whose own heading says the
  same could be dropped whole, while older roles kept lines about nothing the posting asks for.
  A role or project the title names (its heading or its own title holds a word of the posting's title,
  or half of its lines do) now always keeps its best line; it goes only when nothing but required
  lines and pins fit, and then `conflicts` says so (`title_entry`). What is left of the page after
  every requirement has its line goes to lines about the posting before lines that are only stronger
  or more recent. No required line and no skill is cut for it.
- **Your Skills section is kept whole.** A job's resume showed only the skills the posting or a shown
  line named, and a group written as `Python/Go/TypeScript` counted as one name that no posting ever
  asked for. Skills are now matched inside a group, the ones the posting asks for come first, and the
  whole section is shown. A skill is cut for length only when no line is left to cut (a master that
  lists more than 40 skill names gives up the ones nothing asks for first), and every cut is listed.
- **When something required cannot fit, you are told.** If the strongest line for a requirement, or a
  line you pinned, cannot be shown within 2 pages, `gigai scout resume master selection show` and the
  stored tailored resume say which and why (`conflicts`). Nothing required is dropped silently.
- **A refresh does not replace a profile's selection with a worse one.** `gigai scout resume master
  selection refresh` compares the selection a profile holds with the new one, check by check, against
  the master as it is now. The new one is stored when it is no worse on any check; the one held is
  kept when it is still valid and the new one is worse on a check; when neither can stand, nothing is
  stored and the command says what is unresolved.
- **A job's resume says what it was made from.** The job page read "from resume **(profile)**" also
  for a resume picked from your master. It now reads "from your master resume (revision 3), picked for
  profile ..."; `gigai scout resume tailor` prints the same, and an older stored resume keeps saying
  what it was made from. `gigai scout resume master selection status` says for each profile whether a
  resume for a job is picked from your whole master resume or made from that profile's own resume (a
  profile whose resume you replaced by hand after its selection was made). The rule itself is what it
  was.
- The same lines in another order in your master give the same resume, and a line that repeats
  another line is shown once.

#### Added

- **Newest posted first.** Jobs has an "Order" chip, "Newest posted": on, the list is ordered by the day
  each posting went up, the newest first (a posting whose board gives no date: by the day Scout first
  saw it). Off, the order is what it was: the best fit first. The address keeps it, so a reload or a
  bookmark does too.
- **New commands and options,** each described below: `gigai doctor --repair-journal` and
  `gigai scout resume master init --from FILE --dry-run` (under "Fixed"), and
  `gigai agent-permissions --port PORT` (under "For agents").

#### Changed

- **50 at a time.** The offers and commands that assess many postings now act on the newest 50 and
  never more in one go: the "assess the new ones" question of `gigai scout new` (and `--yes`),
  its low-ranked question (`--include-low-rank`), the old-assessments question (`--reassess-stale`),
  "Assess these" on Jobs and `gigai scout jobs assess`, "Assess all new" on a run, and
  `gigai scout new --process` (at most 50 waiting steps a call). "Newest" is the day the posting went
  up on its board, or the day Scout first stored it when the board gives none. Each question says the
  real total, the 50 and what the 50 cost, for example "Assess the newest 50 of 120 postings? ~50
  calls (70 more after these 50)". After a batch that left some, the output says how many are left and
  prints the command for the next 50 ("70 more ...: 50 at a time. Next: ..."). For new postings run
  that command, not a bare `gigai scout new --yes` again: the yes moved the "new since" time, and the
  printed command carries the time the 70 were counted from (`--since`). For "Assess these" and
  `gigai scout jobs assess`, the same click or command again takes the next 50. 50 or fewer: nothing
  changes. One path is not covered: a find-jobs run started with the cap "all" still assesses up to
  500 postings in that run. The background pipeline keeps its own limits (10 jobs per change, the
  daily cap on model calls).

#### Fixed

Posting dates:

- **A posting's date is shown.** Jobs rows and the job page say "posted 10 days ago" (the exact day on
  hover): the day the posting went up on its board. When the board changed the posting on a later day,
  the job page says so beside it ("posted 2 months ago · updated 3 days ago"). When a board gives no
  posting day, the page says "first seen 3 days ago", which is the day Scout first stored the posting.
  `gigai scout jobs list` and `gigai scout new` say the same with the day ("posted 2026-09-24").
- **A Greenhouse posting's date is the day it was posted, not the day it last changed.** Scout stored a
  Greenhouse posting's last change as its date. A posting that had been up for two months and was edited
  three days ago counted as three days old: it passed the 7 days and 30 days filters and your "posted
  within" window. Scout now reads the day the board first published it, and the filters, the window and
  the new "Newest posted" order go by that day. The day of the last change is kept beside it, never in
  its place (see "After you upgrade"). Lever and Ashby postings already had the right day.

Assessments:

- **Re-assess works on an old assessment.** A job whose assessment was marked old (made with an older
  prompt, or before you changed a setting, an answer or your resume) could not be re-assessed from its
  job page when it had no open question: the button was off. It is now on, says why the assessment is
  old and that re-assessing is one model call. This also covers a job with a tailored resume, whose page
  did not say the assessment was old at all.
- **One "old assessment" label, one reason.** A Jobs row said "old assessment: older prompt" and, beside
  it, "Stale: older settings". It now says it once, and the job page gives the same reason in the same
  words.
- **After a re-assessment the job page shows the new assessment.** "Assessed ..." showed the day of the
  job's first assessment; it now shows the day of the one on the page. A Scout label or a tailored
  resume made before the new assessment says so ("from before the latest assessment"), with what to
  click to make it again. "Minor gaps" is said beside a match only, not under "Needs your answers".
- **An Ashby posting whose description is only HTML can be assessed.** Some Ashby boards send a
  posting's description as HTML only, with no plain-text copy. Scout read only the plain-text copy, so
  such a posting had no text at all: assessing it failed every time with `job_text_unavailable`
  (reason `no_text`), and a keyword search never found it. Scout now reads the HTML description, turned
  into text the same way as for the other boards, when there is no plain-text one (see "After you
  upgrade"). A posting that has a plain-text description is read exactly as before. This is not a fix
  for an assessment that failed with `posting_requirements_unreadable`: that posting had its text, and
  the answer now says which rule refused (see "For agents").

`gigai scout new` and `gigai scout sources update`:

- **`gigai scout new --no-assess` never waits for an answer.** In a terminal it stopped at "N have
  only an old assessment; re-assess? [y/N]" and waited, although `--no-assess` means "do not ask and do
  not assess". It now prints the offers with their counts and ends, in a terminal and without one.
- **A question you have not answered does not use up "new".** `gigai scout new` moved its "new since"
  time before it asked its first question. If you pressed Ctrl-C at the question, the next run said
  "nothing new since" the run you had left; and an agent's asking call (`gigai scout new --json`, or
  any call without a terminal) was followed by a `gigai scout new --yes --json` that said "Nothing
  new" and assessed nothing. A call that asks now moves nothing: ask again and you get the same
  postings. The time moves with the answer: a yes or a no at the prompt, `--yes`, or `--no-assess`.
- **"Nothing new" says what it counts.** `gigai scout new` could say "Nothing new since your last
  check" right after a sources update that stored hundreds of new postings. Both were right, and
  nothing said why: "new" counts the postings your profiles match that Scout first stored after your
  last check, and an update counts every new posting on every board, whatever its title. The message
  and the update's summary now say so. ("First stored" is the time Scout first read the posting, never
  a date of the board's; a posting that changes later is not new again.)
- **`gigai scout sources update` says how many companies it checked out of all of them.** It said
  "3859 boards" while `gigai scout sources status` said 10,349 stored companies. An update asks only
  the companies that are due; the ones checked within the last day are left alone. The line now reads
  "Checked 3,859 of 10,349 companies this run (...). The other 6,490 were checked within the last day
  and were not asked again."
- **"~1 call", not "~1 calls",** in the questions of `gigai scout new` and `gigai scout jobs assess`.

Your resume and the master resume:

- **`gigai scout resume master init` reads the resumes people have.** It refused a resume with a
  `---` rule between two roles ("text after an entry's bullets"), and `--from FILE` refused section
  headings such as `## WORK EXPERIENCE` or `## AGENTIC AI PROJECTS` and a project written as a bold
  title with a tagline. Both forms now read them: a rule is skipped; a heading that is not one of the
  six sections is read as the closest one (Technical Skills is Skills, Selected Projects and Open
  Source are Projects, Publications, Awards and Certifications are Other lines, anything unknown is
  Other); text with no place of its own in its section is kept, never refused. The command says which
  heading it read as which section and which lines it left out, by line number, with a count that adds
  up; `--from FILE --dry-run` shows it and writes nothing. A file that starts with the marker line of
  GigAI's own `master.md` (`gigai-master:1`) is still held to GigAI's own format, and contact lines are
  removed as before. A refusal names the line number and the rule; on the terminal it now also shows
  that line.
- **A heading that is a link keeps its name.** A project or employer written as a link
  (`### [Driftwatch](https://github.com/...)`) lost its whole line when you made the master from a
  file or imported `master.md`, so the project had no name and its bullets went to the entry above;
  `gigai scout resume add` stored `### [Driftwatch](`. Now the link goes and the words stay, in an
  entry's heading, a bold title line and a role line right under one: the entry is "Driftwatch", with
  its bullets. The command says which heading lost a link, by line number ("link removed from the
  heading Driftwatch"); `--dry-run` shows it. A heading that is only a link is refused by line number
  ("this heading is only a link: give the project a name") instead of being dropped: for
  `gigai scout resume add` that means the resume is not imported until the heading has a name. Nothing
  else changes: GigAI still stores no links, and a link in a bullet or a paragraph, an email or a
  phone number in a heading, and your name and contact lines are handled as before.
- **`gigai scout resume clean` keeps a title that is a link.** `**[Dispatch Optimizer](https://...)**
  *(Python, Kafka)*` came out as `**[Dispatch Optimizer]( *(Python, Kafka)*`, the check called that
  clean, and the broken line reached the master resume and the PDF. The link goes and the words stay,
  as `gigai scout resume add` does; the cleaned copy is now what `resume add` stores. A heading that is
  only a link is refused by line number, as `resume add` refuses it.

The store and the running app:

- **A save cut off by a crash no longer leaves a store with no way out.** When GigAI was killed, or the
  machine lost power, in the middle of a save, every later save was refused (and, when the crash came
  after the save's files were written, every read of your answers too), and all you saw was a Python
  traceback (in the Scout page: "an internal error occurred"). The store already knew how to finish
  such a save, but no command ran that. Now one does: `gigai doctor --repair-journal`. It finishes the
  interrupted save in every workpad of the home and says what it finished; the save that was cut off is
  completed, not lost, and the next save works. On a healthy home it reports "nothing to repair" and
  changes no file, and it can run beside a running Scout server. GigAI does not run it on its own, not
  when the server starts and not before a save. You learn about it where you are stopped: the refused
  save or read ends in one line that names the command with your `--home`, in the terminal and from
  the API. When the crash came after the files were written, plain `gigai doctor` also fails on
  `journal.index` and names the command. The command checks that each workpad's ownership markers name
  the folder it is in, and refuses one where they do not, saying which marker differs.
- **Scout's memory no longer grows by about 32 MB with every resume pick.** Every time Scout measured
  how many pages a resume takes (one pick from a master resume measures about 18 times), the layout
  engine kept memory that was never given back: a Scout left running through many tailorings grew by
  gigabytes. Its memory now stays level. Measured in one process: 50 picks grew it by 1,599 MB before
  and by 17 MB now, and the read-only pick report peaked at 2,099 MB before and at 146 MB now. The
  price: a pick takes about 1.15 times as long (0.15 s before, 0.17 s now).
- **`gigai scout run` never stops the Scout of another GigAI home** (see "After you upgrade").
- **`gigai scout status` no longer says "stopped" about a running Scout.** Where it could not
  identify the server's process (inside an agent's sandbox), it said "stopped" and forgot the running
  Scout. It now checks the process and the API apart and says what it found (see "For agents").

A new user's first steps:

- **`gigai scout run` on a machine with no model CLI says what to install.** It used to say "rerun
  `gigai setup`" to someone who never ran it; now: "no model CLI was found: install Codex or Claude
  Code, then run `gigai scout run` again", with the way in for an API key or a local Ollama model.
- **With no settings yet, `gigai scout status` and `gigai doctor` name the way in.** "configuration is
  missing at ...; run 'gigai setup'" is now "...; run 'gigai scout run' once (it needs Codex or Claude
  Code installed) or run 'gigai setup'".
- **The getting-started pages say what is true.** The quickstart no longer says a local Ollama model
  or an OpenRouter key "also work": Scout does not start without Codex or Claude Code installed. The
  install page runs `gigai doctor` after the first `gigai scout run`, not before it. The agent start
  page, the agent guide, llms.txt and the instructions `gigai agent-skill` prints give the exact
  command for a yes (the one the question carries).
- **`gigai models` prints a CLI's version as `v0.160.0`,** not `vcodex-cli 0.160.0`.

#### For agents

- **The assess preview says what would be sent.** `gigai scout jobs assess URL --json` without `--yes`
  (and `POST /api/postings/assess` without `approve`) still makes no model call. Its reply now carries
  `model_input_summary`: the profile (id and label), where the resume comes from (`profile_view` or
  `master_evidence`), whether your answers and stories go with it, the model target and where it runs,
  and whether a posting is fetched from its public board first. It holds ids, labels and counts, never
  a line of your resume or answers. In a terminal the same facts are printed above the y/n question.
- **A failed assessment says what happened and what to do.** For `model_target_unavailable`,
  `model_denied`, `model_unavailable`, `assess_timeout`, `model_output_invalid` and
  `assessment_not_stored`, the CLI's JSON, the API's error and the job page now also say whether a model
  call started (`model_call_started`), whether it may have used tokens (`may_have_used_tokens`), that
  no new assessment was stored (`fresh_assessment_stored`), and the next action (`next_action`).
- **"Could not read this posting's requirements" says which rule refused.**
  `posting_requirements_unreadable` is one code for two rules (the model said "Matched" on fewer than
  three requirements for a long posting; or the text has no requirement wording and the model found
  none). A batch's failure, the terminal line and the API's error now carry a `reason`
  (`matched_on_too_few_requirements` or `no_requirements_in_text`). The model answered in both cases
  and nothing is stored.
- **Batches are 50: the questions carry the numbers.** Each question of `gigai scout new --json` and of
  `gigai scout jobs assess --json` (and `GET /api/new`, `POST /api/postings/assess`) has the total,
  `batch` (what a yes acts on, at most 50) and `more_after`; the estimate is the batch's. After a yes
  that left some, `assessed` / `reassessed` carry `more_after` and `next` (the call for the next 50,
  `cli` and `api`). Run `next`: for new postings a bare `--yes` again says nothing new.
- **A `gigai scout new` reply that asks is a preview.** A reply with status `ask` moves nothing
  (`anchor.advances` is `false`): ask again and you get the same postings and the same question. The
  "new since" time moves with the answer: `--yes` (the command in `question.yes.cli` carries `--since`
  and covers exactly the postings you showed; a bare `gigai scout new --yes --json` right after the
  question works too) or `--no-assess` for a no. A reply that asks nothing (nothing new, every new
  posting assessed, or only the low-ranked question) moves it as before. `GET /api/new` never moves it.
- **A posting's dates each have their own name.** `gigai scout jobs list --json`, `gigai scout new
  --json` and the API rows carry `published_at` with `published_kind` (`posted` for Greenhouse, Lever
  and Ashby; `updated`, the weaker claim, for a kind of board Scout has no posting day for),
  `updated_at` for the board's last change, and `first_seen_at`.
  `GET /api/postings?sort=newest_posted` is the "Newest posted" order (`sort=fit` is the default).
- **`gigai scout status` has a state `unreachable`.** It checks the process and the API apart. A
  running Scout whose address cannot be reached from where the command ran (a sandbox) is reported as
  `process: running (pid N); API: not reachable from here` (state `unreachable`), and the JSON has a
  `process` and an `api` block. It says "running" only when the API answers. A script that switches on
  running / stopped / crashed sees a new value.
- **A store that needs the repair says so in a code.** A save or a read refused after an interrupted
  save carries `next_action` (the `gigai doctor --repair-journal --home ...` command) in `--json`, and
  the API answers with the code `journal_reconciliation_required` and `next_action` instead of
  `internal_error`.
- **`gigai agent-permissions --port PORT`** prints the permissions snippet for a Scout you started on
  another port than 8765.
- **The agent guide names three separate approvals** (your choice to assess, Scout's own `--yes`, and
  your agent runtime's own approval), says what one assessment sends, what to check after an
  interruption before retrying, and gives the address of a job's page. `gigai agent-skill` prints the
  updated instructions: install them again to get them.
- **A record write says `projection_pending: true`, and that needs no action.** The JSON of
  `gigai record native create` and `override`, and a record tool's result, used to say `false` after a
  write. A write no longer rebuilds the internal index of records before it replies (see "Faster"), so
  it now says `true`: the record is stored, and the index follows when Scout next starts. Nothing reads
  that index to answer you. `rebuild_action` is now always `null`: it used to name `rebuild_index`,
  which was never a command, and there is nothing to run.
- **Which resume a job's resume is made from.** `gigai scout resume master selection status --json` and
  `GET /api/master/selection` carry `tailoring_basis` (`master` or `profile_resume`) and
  `tailoring_basis_line` (the sentence) for each profile. A resume with a heading that is only a link
  is refused by `gigai scout resume add` and `gigai scout resume clean` with the code
  `resume_heading_only_link`. `gigai scout run` on a port another home's Scout holds ends with
  `scout_run_port_in_use`.

### 0.1.10.10

A fix for 0.1.10.9: `gigai scout new` stopped with an error on the first run after an update when
your store of postings is large. Nothing to do after you upgrade: install this version and run it
again. The docs screenshots are current again too.

- **Fixed: `gigai scout new` crashed on a large store.** On the first run after an update, with 500 or
  more companies to match again, `gigai scout new` stopped with `NameError: name 'time' is not defined`
  instead of an answer (it worked again once the local app had opened the Jobs page). It now prepares
  the postings itself and says how far it is ("preparing your postings: 40% ...") while you wait.
- **Screenshots.** The screenshots in the docs are from this version again (0.1.10.9 kept the older
  ones) and now show the Master resume page, Picked and Left out on a job's resume, where a job's
  resume file is in your resumes folder, and an agent adding a story to your master resume.

### 0.1.10.9

The Jobs page now loads on a large store of postings (about 290,000 postings from about 10,000
companies, where it never finished loading) and has real pages. Fixes from the first days of real
use: re-assessing a job keeps its posting, an answer says who wrote it, an assessment lists every
stated requirement, one missing tool from a list no longer holds a job back, weak fits have their
own group, postings are ordered by how well they fit, and a yes assesses only postings ranked 50 or
more. Tailoring puts a skill you confirmed in an answer on the resume, cuts for length only by
leaving out your oldest roles (with Restore), stores a resume you edited back for one job, and saves
your resumes in a folder you can see. New: a master resume, one document that holds everything you
have done, from which each profile and each job takes its lines. Read "After you upgrade".

#### After you upgrade

- **One more preparation, with progress.** The stored postings are prepared again once, in the
  background. The Jobs page shows "Preparing your postings (one time after an upgrade)... N%" and
  the rest of Scout stays usable meanwhile; `gigai scout new` prints the progress too. After that
  the Jobs page answers in a fraction of a second.
- **You cannot go back to 0.1.10.8 without one step.** Scout's local posting store
  (`pipeline.sqlite`, a cache plus the history of its background work) has a new layout. If you
  install 0.1.10.8 again, delete that file first; it is rebuilt.
- **Stored assessments read "Assessed with older settings" once.** The assessment rules changed (see
  "One missing tool from a list" and "Every stated requirement" under Fixed), so an assessment made
  before this release is offered for re-assessment like any other old one. Nothing is assessed again
  until you say yes.
- **The pipeline may tailor a job's resume again.** The tailoring instructions changed (see "A skill
  you confirmed" and "over 2 pages" under Fixed), so the next time the background pipeline processes
  a job it tailors that job's resume again, within the daily limit on model calls. A resume you
  tailored or edited yourself is kept, as before.
- **In the API and in `--json` output, `company` is now the company's name.** The board's id (what
  `company` held before) is in `company_slug`. `company_name` is still there and says the same name.
  A script that used `company` as an id should read `company_slug`.
- **Your tailored resumes are copied into a folder you can see.** The next time Scout starts (or
  when you run `gigai scout resume folder`) it copies the tailored resumes you already have, as
  markdown, into `~/Documents/GigAI/resumes`, which it makes when it first writes there. Nothing is
  moved or deleted, and the folder never gets your name or contact details. See "Your resumes have
  one visible folder" under Changed.
- **The master resume changes nothing until you make one.** The upgrade makes no master: profiles,
  assessments and tailored resumes work as before until you run `gigai scout resume master init` or
  make the master on the Master resume page in Settings (opening the page writes nothing). Look
  first: `gigai scout resume master init --dry-run` writes nothing and lists every line of your
  resumes that would be left out.
- **Once you have a master.** An assessment for a profile reads the lines of your whole master that
  fit the posting best, not only the profile's 2-page resume; making the master marks no stored
  assessment as old. The background pipeline tailors a job's resume again the next time it processes
  that job, within the daily limit on model calls (a resume you tailored or edited yourself is
  kept). You can no longer go back to an older version: it cannot read a profile that selects from
  the master, nor an assessment made since (`resume_basis`). And creating a profile answers at once,
  with the profile's first selection made a few seconds later (up to about 15 seconds on a very
  large home). Saving a change to the master takes several seconds on a very large home: about 4.5 s
  with 290,000 postings and 10,350 companies, about 12 s when two profiles show the changed line.

#### Fixed

- **The Jobs page loads on a real-sized home.** Scout now prepares the postings once and shares the
  result between every request instead of each request doing the whole job itself. It remembers
  the result between runs, so the command line and a restarted Scout start ready, and a company's
  update re-checks only that company. On a test home of 290,000 postings and 10,350 companies the
  server stays near 200 MB, a warm request takes about a tenth of a second (it took 5 to 40
  seconds), and `gigai scout new` takes under a second.
- **A skill you confirmed in an answer is put on the tailored resume.** When a posting asks for a
  skill, your resume does not name it, and one of your answers says you have it, the tailored resume
  now shows it in Skills, with the answer as its source (for example Helm, after you answer "yes" to
  the Helm question). Before, the answer was passed to the tailoring and the resume often came back
  unchanged, so the Scout ATS score still listed the skill as missing. An answer that says you do
  not have the skill adds nothing.
- **A tailored resume over 2 pages is cut to 2, and only by leaving out your oldest roles.** Scout
  measures the pages itself and leaves out whole roles, the oldest first, until the resume fits.
  Nothing else is cut for length: the tailoring no longer drops bullets from recent roles to save
  space. One older rule stays: a role that ended more than 8 years ago keeps its first 3 bullets.
  The job page shows what was left out ("Cut for length: ...", the roles and the older bullets)
  with a **Restore** button that puts all of it back in one step, and "Cut for length again" to
  undo that. `gigai scout resume tailor` prints the same line, `gigai scout resume length --job-url
  URL` shows it later (`--restore`, `--cut`), and the API has `result.length` and
  `PUT /api/tailored-resumes/length`. If the pages cannot be measured, nothing is cut and the line
  says so; if leaving out older roles would not get the resume to 2 pages, no role is cut and the
  line says it is over the limit.
- **The Skills section no longer repeats one bullet inside another.** A Skills line whose every
  skill another Skills line already lists is dropped (it happened when a resume's skills lines had
  no bullet markers and the tailoring listed them in a new order).
- **The background ranking no longer slows everything down.** It used to match the whole store of
  postings against your profiles again on every turn.
- **The Jobs page has real pages.** Pages of 50 postings (25 or 100 if you prefer) with Prev, Next
  and page numbers, and "Showing 51-100 of 591 postings", instead of a list that grows by "Show 50
  more". The page, its size and your filters are in the address (`#/jobs?page=3&state=needs_answers`),
  so Back from a job returns to the same page and a page can be bookmarked. Changing a filter or the
  search starts again at page 1, and the counts at the top stay the totals.
- **Going back from a job to the list keeps the list.** The Jobs page keeps what it loaded,
  refreshes it in place and asks for one thing at a time. A slow answer says what it is waiting for.
- **A browser that goes away is no longer an error in the log.** It is logged as "client closed the
  connection".
- **Re-assessing a job after an answer keeps the posting.** A posting from a Greenhouse board that a
  company shows on its own site (a `...?gh_jid=...` address) was read from the stored posting the
  first time, and from the company's web page after you answered a question: the page's menus were
  stored as the posting and the location was lost. Every assessment and tailoring of a job address
  now reads the stored posting first and never falls back to a web page when the board's own text
  is known. A page that is the only source is read without its menus, header and footer.
- **An answer says who wrote it and where it came from.** An answer your agent saved was recorded as
  yours. `gigai scout answer` and `gigai scout answers save` take `--as agent` (`--actor` still
  works) and a free-text `--source` ("from the user's repo, at the user's request"). An API write
  that names no writer is yours from the Scout page and the agent's from anywhere else. The Answers
  and stories page shows both. The agent instructions tell agents to pass them.
- **One missing tool from a list no longer holds a job back.** A posting that asked for "Docker,
  Helm, and Kubernetes" in one sentence waited at "Needs your answers" when your resume showed
  everything but Helm: one tool inside a list counted as much as "8+ years of experience". A tool
  named inside a list of three or more is now its own kind of requirement ("One of a list"). One of
  them unknown leaves the job Matched, says "1 minor gap: Helm", and still asks the question, which
  you can answer or leave. Two or more unknown tools of a list, or one unknown requirement that
  stands on its own line, wait for your answer as before. Requirements under "bonus" or "highly
  desirable" that you do not meet are named as minor gaps too.
- **Every stated requirement gets a row.** An assessment listed at most 12 requirements and dropped
  the rest without saying so, so many jobs read "N of 12". It now lists every requirement the
  posting states, must-haves first, including "highly desirable" lines and experience such as
  mentoring engineers or having worked in a named kind of company. Past 40 rows it keeps the first
  40 and says "+N not shown".
- **A job opened by its address on the company's own site has its rank, pay and location.**
  `GET /api/jobs?url=` for a posting that no find-jobs run had picked up (every posting `gigai scout
  new` assesses, including a Greenhouse posting shown on the company's site as `...?gh_jid=...`)
  answered with no rank, no pay, no work-mode fit and no H-1B figures. It now reads them from the
  stored posting, and answers for a stored posting that has not been assessed yet.
- **The API says a company's name in `company`.** `posting.company` was the board's id (for example
  `ospreylabs`) while the name sat beside it in `company_name`, and agents read the id as the name.
- **The job page shows the resume the pipeline just tailored.** After you answered a question on a
  job page, the timeline said "Tailor resume: Done" while the Tailored resume panel, "Tailor again"
  and the state "Resume tailored" appeared only after a reload. The page now reads the stored
  resume again when the tailor step finishes.
- **Past runs lists the selected profile's runs.** Past runs could show every profile's runs under
  the selected profile when the first read answered last.
- **Saving is faster on a home that watches many companies.** Every write of a resume, of the master
  resume or of a profile's selection read and checked every file of the watched-companies list first
  (one file per board: over 10,000 on a large home). A write now reads only what it uses. On a synthetic
  home of 290,000 postings and 10,350 boards, adding a line to the master went from about 6.9 s to
  about 4.5 s, an edit of a line that two profiles show from about 18.6 s to about 12.1 s, and `gigai
  scout resume add` from about 7.7 s to about 5.3 s. Saving an answer is not changed by this.

#### Changed

- **Weak fits no longer sit in "Needs your answers".** A posting that waits on your answers while
  few of its requirements are met and its rank is low (fit below 40% and rank below 50) is now a
  "Weak fit". It has its own chip on the Jobs page, off by default, and is listed only while that
  chip is on (`gigai scout jobs list --state weak_fit`). It asks no questions, is not counted in
  "Need your answers", is left out of `gigai scout new`, and a saved answer never queues it in the
  pipeline.
- **Postings are ordered by how well they fit.** Each assessed posting shows one fit number: the
  share of its requirements that are met, with the must-haves counted twice ("Matched · fit 85% ·
  9 of 11 requirements · rank 76"). Inside each group the best fit comes first, then the higher
  rank, then the newer posting. The Jobs page and `gigai scout new` use the same order.
- **A yes assesses only postings ranked 50 or more.** `gigai scout new --yes` and "Assess these"
  leave out the low-ranked postings and ask about them separately ("112 low-ranked ones are skipped
  (rank below 50); assess those too? ~112 calls"). `--include-low-rank`, or the box in the approval
  dialog, assesses them too. A posting that has no rank yet is still assessed.
- **The three numbers are settings.** Add a `fit` block to the project's `settings.json`:
  `{"fit": {"assess_min_rank": 50, "weak_fit_below_percent": 40, "weak_fit_below_rank": 50}}`.
  Each is 0 to 100, and 0 turns that rule off.
- **Your resumes have one visible folder.** Each job's tailored resume (markdown) is now also saved
  in `~/Documents/GigAI/resumes`, named `<company>-<role>-<date>.md`, instead of only under a hidden
  path with a hash for a name. `gigai scout resume pdf` without `--out` writes its PDF there too
  (it used to write into whatever directory the command was run from) and prints the path. Change
  the folder in Settings, with `gigai scout resume folder --set PATH` or `PUT /api/resumes-folder`;
  `gigai scout status` and the job page show it. The folder never holds your name or contact
  details: it gets the markdown and the PDFs made without a header, and a PDF you make with the
  Generate PDF form is saved only where you save it. A file you change in the folder stays yours:
  Scout replaces only files that are exactly what it last wrote, and gives a newer one a new name
  (`...-2.md`). Tailored resumes you already have are copied in the next time Scout starts. A GigAI
  home other than `~/.gigai` keeps its folder inside itself (`<home>/resumes`).
- **An edited resume can be stored back for one job.** `gigai scout resume tailor --in FILE --job-url
  URL` (or `PUT /api/tailored-resumes`) stores your edited markdown as that job's tailored resume,
  marked edited with who wrote it (`--as agent` for an agent, and `--source` for where the edit came
  from). Before, the only choices were a PDF that was stored nowhere and never scored, or replacing
  the profile's resume for every job. Lines you did not change keep their sources. A line you
  changed or added is checked: no name or contact detail, and every number and skill it states must
  be in your resume or one of your answers; a refusal lists each problem by line number, and the fix
  is to save the answer first. The Scout ATS score and the Scout label are then made again from the
  edited resume (one model call, for the assessment against it). Background tailoring never
  replaces an edited resume; asking for a new tailoring does.

#### Added

- **A master resume.** One document that holds every role, bullet, project and skill you have, with
  an id on every line and no contact details. Each profile shows a selection of its lines, each
  job's tailored resume is picked from the whole of it, and an assessment reads the lines that fit
  the posting best. Lines are picked by code, with no model call; the one tailoring call and the one
  assessment call are the ones Scout made before. It is opt-in: nothing changes until you make one
  (see "After you upgrade").
  - **The store, and a file you can edit.** `gigai scout resume master show` lists every line with
    its id and `gigai scout resume master history` lists the revisions: each change is a new
    revision and nothing is rewritten. The master is also a file, `master.md` in your resumes folder
    (`~/Documents/GigAI/resumes` unless you chose another), written again after every change,
    whoever made it. Edit it in your own editor, then import it with **Import the file** on the
    Master page or `gigai scout resume master sync`: a line you typed gets an id, every other line
    keeps its id, and a line you removed is retired and can be restored. GigAI never reads the file
    by itself; until you import it, Scout says "master.md has changes not imported yet" and never
    replaces it (a change made in Scout meanwhile is written beside it as `master-2.md`). An import
    is refused, with your file left as it is, when the file does not read as a master, when it holds
    a name, email, phone number, link or address (named by line number), or when the master changed
    since the file was written, unless you import it anyway (`--revision N`, or **Import it
    anyway**): what was added since is then retired.
  - **What a profile shows.** When the master is made, each profile's first selection is its own
    resume, which is not rewritten, so nothing you assessed or ranked goes stale. A selection is
    sticky: when you edit or retire a line a profile shows, its resume follows; lines you add to the
    master are only offered (`gigai scout resume master selection status`: "3 new master lines:
    refresh?"). `gigai scout resume master selection refresh` selects again from the whole master,
    against the postings the profile's titles match in your local index, and makes the result the
    profile's resume. A selection is fitted to 2 pages by measuring it with the PDF template: recent
    roles always appear, and for length the oldest roles are shortened, then dropped, first. `gigai
    scout resume master selection show` lists it as Picked / Left out, each line with its reason,
    for a profile or for one job (`--job-url`, or `--job-text FILE`). A new profile gets its own
    first selection the same way. A profile whose resume you replace by hand keeps that resume: the
    master leaves it alone until you refresh its selection.
  - **Making it from your resumes.** `gigai scout resume master init` merges the resumes your
    profiles hold: the lines of all of them, the same line kept once, and a line worded twice folded
    into the newer wording. When two resumes state one line with different numbers, Scout asks which
    is right and writes nothing until you answer (`--answer ID=a`, `=b`, or `=both` to keep the two
    lines). Nothing is left out silently: `init` and `init --dry-run` count every line of your
    resumes as kept, folded into a line the master holds, or left out, and name each left-out line
    by its line number in the stored resume and the reason, never by its text ("Of 20 lines of
    resume text ...: 18 kept, 0 folded into a line the master holds, 2 left out";
    `migration.source_lines` in `--json`). Your name, a headline and contact lines are never kept.
    `gigai scout resume master init --from FILE` stores a resume markdown file as the master
    instead.
  - **A job's tailored resume is picked from the whole master.** Code first picks that job's
    candidate lines from the whole master (about twice what fits on 2 pages), starting from the
    lines the profile shows. The one tailoring call then orders and words the lines inside that set,
    as before, and code cuts the result to 2 pages: the oldest roles first, every recent role still
    present, and a line that is the only one naming something the posting requires kept. What was
    cut is listed and one Restore puts it back; the "Cut for length" line says "older bullets" only
    when every bullet it names belongs to a role that ended more than 8 years ago. The Skills line
    is put together by code (the posting's required skills that your master lists, then its
    nice-to-haves, then what the offered lines name; 28 skills at most), so the master's whole
    Skills list is never put on one resume. When the model call fails or no model is available,
    tailoring on demand still gives you a resume: the code's own 2-page selection, marked as picked
    by code. A pasted resume, a profile whose resume you replaced by hand and a home without a
    master are tailored exactly as before.
  - **An assessment reads it, and says when your resume changed for it.** Assessing a job for a
    profile (the job page's Assess, `gigai scout assess`, "Assess all new", `gigai scout new --yes`)
    shows the model the lines of your whole master that fit that posting best, picked by code,
    within the same limit on the resume's size and in the same single call. A requirement your
    master covers is no longer a question because one profile's 2 pages left the line out: in our
    test on invented postings (11 cases, each assessed twice both ways) the open questions went from
    63 to 6, no case got a worse verdict and no evidence was invented; the prompt is about 14%
    larger. The assessment of a tailored resume still reads the 2 pages that will be sent, a
    find-jobs run still reads the profile's resume, and a pasted resume or a profile whose resume
    you replaced by hand is assessed as before. A stored assessment can now read "old assessment:
    resume changed" ("Resume changed" on a job's card), only when the change concerns it: a line it
    quoted as evidence was edited or retired, or a new line names something it left as an open
    question ("A new line of your resume may answer: Have you used Helm?"). Nothing is assessed
    again on its own. For agents: `basis_stale_reason: "resume_changed"` with `basis_stale_resume`,
    and `resume_basis` on an assessment that read the master.
  - **Your agent keeps it up to date from a chat.** `gigai scout resume master add`, `edit` and
    `remove` change one line, role or skill by its id. A story or an answer becomes a line of the
    master with `--from-story ID` or `--from-answer ID`: the line is linked to it, and from then on
    every profile and every job can select it. An agent passes `--as agent` and says where the
    evidence came from with `--source`. An edit or a removal names the revision it read (`--revision
    N`) and is refused when the master changed since. Text that looks like contact data is refused
    and stored nowhere, and a line the master already has in other words is not added unless you
    pass `--force`. A removed line is retired, not deleted: `gigai scout resume master show
    --retired` still lists it, and `gigai scout resume master add --restore ID` puts it back under
    the same id. The agent instructions (`gigai agent-skill`) have a step for this: after saving a
    story or an answer with substance, the agent asks "Want this on your resume?". An agent reads
    the master with `gigai scout resume master show --json`, never from the file.
  - **The Master page, and Picked / Left out on a job.** Settings has a new page, **Master resume**
    (`#/master`). With no master yet it offers to make one: it shows what the merge would do, counts
    every line of your resumes and lists each left-out line by resume, line number and reason, asks
    about each line your resumes word with different numbers (keep A, keep B, or both), and writes
    nothing until you answer. After that it lists the master by role: add a line or a role, edit
    one, retire one (History puts it back); each line shows how strong its evidence is (backed by a
    story or an answer, states a number, or stated) and which profiles show it. A change that
    crosses one your agent made is refused, and the page shows the master as it is now. Each profile
    says where its selection stands ("3 new master lines: refresh?") with a **Refresh** button. On a
    job page, a resume tailored from the master has **Picked (n)** and **Left out (m)**: every line
    with the reason it is shown or not, **Remove** to take a line off this job's resume and **Add**
    to put one on; when an added line would make the resume 3 pages, Scout names the line that would
    be cut to keep 2 and asks. A line your agent edited on a tailored resume offers **Save this
    wording to your master**. The API has `GET /api/master`, `GET /api/master/history`, `POST` and
    `PUT /api/master/lines` and `/api/master/entries`, `GET` and `POST /api/master/migration`, `GET`
    and `POST /api/master/selection`, `POST /api/master/sync` and `PUT
    /api/tailored-resumes/selection`; a tailored resume carries what was picked and left out as
    `selection` (`gigai scout resume tailor --json`, `GET /api/tailored-resumes`).

### 0.1.10.8

Fixes from the first days of real use of 0.1.10.7, a security fix for everyone who uses Scout
with the Codex CLI, and the pages an AI agent needs to set GigAI up by itself. Read "After you
upgrade" and Security first.

#### After you upgrade

- **The stored postings are rebuilt once, on the next read.** The rules for which profile a
  posting belongs to and for when a posting counts as changed were fixed (see Fixed), so the first
  `gigai scout new` or Jobs page after the upgrade works them out again. No model call is made.
  That first read can take longer than usual.
- **Postings with only an old assessment are a separate question now.** `gigai scout new` offers
  them with their own count and estimate. Nothing is assessed again until you say yes to that
  question (`--reassess-stale`).
- **Scout's Codex calls check Codex's tool list before every call.** A Codex upgrade that adds a
  tool is handled: Scout reads the list again each time and turns the new tool off. If a Codex
  release changes the commands Scout reads that list with, Scout's Codex calls stop with a clear
  error instead of running with tools on, until GigAI is updated. Checked with codex-cli 0.159.3.
- **A Codex call sends fewer input tokens**, because Codex no longer adds its tool definitions to
  it. Your averages in `gigai scout metrics` will move.
- **If you pasted the 0.1.10.7 permissions snippet into Claude Code, replace it** with what
  `gigai agent-permissions` prints now (see Changed).

#### Security

- **Every model call now runs with all tools off. For Codex this closes a real gap.** In 0.1.10.7
  and earlier, a Scout call through the Codex CLI turned off Codex's shell tool and memories, and
  nothing else. Codex's web search is on by default, so it stayed on, together with any MCP
  servers, app connectors and plugins in your Codex settings, sub-agents and the image tool. Job
  posting text is written by strangers. A posting could in principle have steered the model into
  a web request or a tool call in the same call that holds your resume. Scout now turns off web
  search, every configured MCP server, apps, plugins, hooks, browser and computer use,
  sub-agents and the other tool features on every Codex call, whatever your Codex settings say.
  Your Codex login, model provider and default model are unchanged. The 0.1.10.7 notes said
  Scout's model calls had no tools; for the Codex CLI that was not true.
- **It fails closed.** If Scout cannot read Codex's lists of features, MCP servers or models, or a
  server stays on, no model call is made. If Codex ever reports a tool call, Scout discards that
  answer.
- **Claude Code, the hosted APIs and Ollama needed no change.** Claude Code calls already ran
  with no tools, no MCP servers and no user settings; the hosted API and Ollama calls send no
  tool definitions. This is now checked by tests.
- **A resume is checked for contact details before an agent reads it.** See the two new commands
  below. The agent skill tells your agent to run the check first and to stop when it finds
  something. If you paste a resume with contact details straight into a chat, that is outside
  GigAI's control.

#### Added

- **`gigai scout resume check FILE`: is this resume free of contact details?** It runs on your
  computer, with no model and no network, and prints the kind and the line number of each
  finding (name, email, phone, address, link, work authorization), never the text itself. It
  exits with code 2 when it finds something. It works on patterns and can miss a detail inside a
  sentence.
- **`gigai scout resume clean FILE --out COPY`: a copy without those lines.** Your file is not
  changed. The copy passes the check.
- **A "Start here" page for your agent.** One docs page that you give to Claude Code or Codex
  before anything is installed. It walks the agent through installing, the resume check, a few
  questions for your profile, Update sources and the first `gigai scout new`, and it tells the
  agent to ask before anything that uses the network or a model. The README has a prompt to
  paste, and the docs site has a plain-text `llms.txt` with the same steps.
- **How to use Scout from each agent.** The For agents page now says, for Claude Code, Codex and
  other agents, what to install, where it goes and what to type.
- **"Your first 10 minutes"**: the same path for a person, from install to a PDF.
- **A Token usage page.** Measured tokens and time per step (rank, assess, tag, tailor,
  re-assess) on Codex and on Claude Code, and what a first catch-up and a normal day used on a
  real install. Tokens, not prices. The first run is the expensive one.
- **A network notice before the first Update sources.** Scout checks about 10,000 public job
  boards and keeps checking 8 times a day, so run it on your own computer and your own network.
  The UI shows the notice once, the README and the docs carry it, and an agent tells you before
  it starts the first update. Background checks can be turned off in Settings.
- **Progress while a batch is assessed.** `gigai scout new --yes` prints lines such as
  "assessed 120 of 333 · ~18 min left" while it works. They go to the error stream, so `--json`
  output is unchanged.
- **`gigai scout profile list` warns about a title that matches too much.** A generic title such
  as "Staff Engineer" on its own matches every posting with those words. The command says how
  many, so you can add a more specific title.

#### Changed

- **The order of the grid.** Postings with a current assessment come first, then ones whose only
  assessment is old, then ones not assessed. Inside each group: Scout's "recommended" label,
  then the verdict (matched, needs your answers, other, not a match), then the rank. `gigai
  scout new`, `gigai scout jobs list` and the Jobs page use the same order.
- **The score column is words, not a bare percent**: the verdict, "9 of 11 requirements" and the
  rank. An old assessment says so and why ("old assessment: older prompt").
- **`--yes` answers the "new postings" question only.** The old assessments are the second
  question, and `--reassess-stale` is its yes. The two can be combined.
- **"To assess" means new postings that no matching profile has assessed.** It no longer moves
  while the background ranking runs, and after a full yes it counts only the ones that failed.
  Postings with only an old assessment are counted apart.
- **A generic title no longer pulls in other functions.** When a profile has both a generic
  title ("Staff Engineer") and a specific one, a posting that only the generic title matches is
  kept only if its known function fits the profile. "Staff Security Engineer" no longer lands in
  a software profile. A profile with only generic titles is unchanged, and gets the warning
  above.
- **Company names read as the company writes them** ("Garner Health", not "Garnerhealth"), in
  `gigai scout new`, the Jobs page, the job page, tailored resumes and PDF file names.
- **A posting stays with the profile that assessed it.** A later rank for another profile no
  longer moves it to that profile's "not assessed" row. A tailored job keeps its verdict and
  says "resume tailored" beside it.
- **Update sources fetches descriptions for every active profile's titles**, not only the
  selected profile's. A posting whose description is still missing has it fetched when you
  assess it, with one request.
- **The agent artefacts.** `gigai agent-skill --out` creates the folders it needs. The skill's
  description names "what's new on Scout", so Claude Code picks it up for that question. The
  permissions snippet's curl rules name Scout's port (`curl http://127.0.0.1:8765/*`), the form
  Claude Code's rule syntax matches.

#### Fixed

- A posting was marked "changed since it was assessed" when only its description had been
  missing at the time. It is read as current now, without a new model call.
- `gigai scout new --yes` skipped postings whose description was not stored yet. It fetches the
  description first, and says why when it cannot (removed, refused by the board, no text,
  network error).
- A city that shares a state's name ("New York, NY") was read as no city at all, so a
  remote-only profile kept those on-site roles. It is read as the city.
- A model call could be recorded as successful while no assessment was stored. Such a call is
  now recorded as failed, with the reason, and the batch lists it. A failed write no longer
  stops the whole batch.
- Assessments imported from old runs that recorded no prompt version are labelled as made with
  an older prompt, instead of showing nothing.
- The yes and no commands that `gigai scout new --profile` suggests keep the `--profile`.

### 0.1.10.7

Scout can now be used day to day from your own AI agent: ask "what's new?", answer the open
questions in chat, and let Scout tailor and score in the background. GigAI no longer stores your
name or contact details. Read "After you upgrade" first.

#### After you upgrade

- **Every stored assessment reads "Assessed with older settings".** The assessment prompt changed
  (see Security), so every assessment made by an earlier version is flagged. The verdicts still
  show. Nothing is assessed again by itself: "Assess these" on the Jobs page (and "Assess all" on
  a past run) plans them again, one model call each, and only when you click.
- **The next ranking pass ranks every posting again, once,** and a search run started by a script
  assesses its unchanged postings again, once. After that, costs are as before.
- **A one-time cleanup removes stored contact details** from your resumes and from Resume display,
  and tells you what it removed (counts only). Older copies can remain in GigAI's local history on
  your computer; see Security.
- **Your story bank is moved once** to answers that every profile shares. Nothing is lost: when two
  profiles answered the same question differently, the newest is the answer and the other is kept
  in its history. `gigai scout answers migrate` prints the counts.

#### Added

- **`gigai scout new`: what is new since your last check.** One command, for you or your agent,
  across all your active profiles, read from the stored postings (no job board is asked). It asks
  before it assesses, with the count and an estimate from your own past calls; `--yes` assesses,
  `--no-assess` shows ranks only. With nothing new it lists the 10 postings that still need your
  attention. The grid shows each posting, its score, what it still needs and its open questions.
  "What matches" comes from your own resume and answers, so it is a separate call (`--yours`) and
  is never shown next to posting text. The first use looks back 7 days.
- **An agent skill and a permissions snippet.** `gigai agent-skill` prints the instructions that
  teach your agent the daily loop (as a Claude Code skill, or as a section for an `AGENTS.md`).
  `gigai agent-permissions` prints a recommended Claude Code permissions snippet. GigAI prints it
  and never applies it: it does not touch your agent's settings.
- **Answers and stories, shared by every profile.** An answer is a short fact a posting asked for.
  A story is an experience worth telling: a title, where and when, your own words, a short
  narrative and the questions it answers. Your agent asks "Want me to make this a story?" when a
  reply has substance. An assessment reuses your answers and gets the few stories that fit the job.
  Both are written through `gigai scout answers`, `gigai scout story` and the matching API, with a
  stale-write check. Scout's own page (Settings > Answers and stories) is read-only: it lists them,
  shows which jobs used each, and deletes one that is wrong.
- **A background pipeline for the jobs you engage with.** After you answer a job's question (or
  press "Process now"), Scout tailors a resume for that job, assesses the tailored resume, computes
  a Scout ATS score and sets a Scout label, in the background. It is on by default and works only
  on jobs you engaged with. One trigger starts at most 10 jobs and the rest wait for your approval;
  the pipeline makes at most 40 model calls a day; background ranking makes at most 100 a day, with
  a warning past 60. All of these are settings (Settings > Background pipeline). The job page shows
  each step with its model, tokens and time, and "73 → 91 after tailoring".
- **A tailored resume you edited is never replaced by the background.** If you tailored a job's
  resume yourself or changed a line, the pipeline keeps it and scores your text. To refresh it,
  tailor that job again yourself.
- **Scout label.** "Recommended" or "needs attention", with the reasons. It is Scout's own
  suggestion from your settings, resume and answers, not a prediction of what an employer will
  decide.
- **Scout ATS score.** A score from 0 to 100 for a tailored resume PDF against its posting: how
  cleanly the PDF reads back, how many of the posting's skills it names, and basic format rules,
  with the missing skills listed. It is GigAI's own local check, with no model call, and not any
  real ATS's score. It is shown, never used to block anything. Skills in the PDF are now separated
  by a dot so they read back as separate words.
- **What your model calls cost.** Every Scout model call is recorded on your computer: kind, model,
  tokens, time, and cost when the provider reports one (no text). Averages show beside Re-assess
  and Assess all, Settings has a Model usage table, `gigai scout metrics` prints them, and they
  feed the estimates `gigai scout new` shows.
- **A page that explains the numbers.** "What Scout's numbers and labels mean" covers rank,
  verdict, Scout label and Scout ATS score, and a "?" beside each of them on the job page opens it.
- **Delete a profile.** On the Profiles page, and with `gigai scout profile delete`. Its past runs
  are hidden. The default profile can never be deleted, and neither can your only active one.
- **A Generate PDF form.** See Security.

#### Changed

- **The Jobs page lists postings, not a run.** It shows the stored postings that match your
  profiles, live, with a tag for each profile a posting matches. The profile switcher became a
  filter. Chips narrow the list: New since last check, 7 days, 30 days, and state (needs your
  answers, assessed, Scout label, removed). "Mark all seen" resets "new".
- **"Run find jobs" is gone.** Ranking runs in the background. **First assessments happen only
  when you approve them**: "Assess these" on the Jobs page, `gigai scout new` and
  `gigai scout jobs assess` all ask first, with the count and an estimate. Past runs stay readable
  as history (read-only), and what they assessed shows beside newer assessments.
- **`POST /api/run` is deprecated.** It still works in this release, for scripts, and will be
  removed later. Use `GET /api/postings` (`gigai scout jobs list`) to search and
  `POST /api/postings/assess` (`gigai scout jobs assess`) to assess.
- **The per-profile story bank is replaced, with no alias.** `gigai scout story-bank` and the
  `/api/story-bank` routes are removed. Use `gigai scout answers` and `gigai scout story`, and
  `/api/answers` and `/api/stories`. The sharing setting is gone: every profile reads the same
  answers and stories. The Story bank page with its forms is replaced by the read-only page above.
- **A hybrid profile now keeps on-site roles in its own area.** A hybrid profile in Houston keeps
  an on-site Houston role and still drops an on-site New York one. The filter and the assessment
  use the same rule.
- **PDF files are named after the job, not you**: `<company>-<role>-<date>.pdf`.
- **Resume display holds only the title and the layout.** The name and contact fields are gone
  (see Security).

#### Security

- **GigAI never stores your name, email, phone, address or links.** You type them in the new
  Generate PDF form, they go into that one PDF, and GigAI forgets them. A resume you add is stored
  with its name and contact lines removed, and you are told what was removed. The limits: the
  removal works on patterns and can miss a detail inside a sentence; and versions before this one
  did store those lines, so a one-time cleanup removes them from the current files, but older
  copies can remain in GigAI's local history on your computer. `gigai scout privacy` shows what
  the cleanup removed.
- **A PDF made by an agent or the command line has no name or contact details.** GigAI has none to
  give it. The command prints an "Open in Scout" link; you open it, fill the form in your own
  browser and download the finished PDF.
- **Anything GigAI gives your agent is sent to that agent's model provider.** Agents get no contact
  data from GigAI, but an agent with shell access can read local files. The docs say this in bold,
  with what it means.
- **Every reply to an agent is checked for contact details.** Text shaped like an email address, a
  phone number, a profile link or a street address in your own fields is replaced by a marker
  before a reply leaves the local API. Posting text is left as published. It is a backstop that
  works on shapes, and it can miss things.
- **Replies say what kind of data they hold.** Each API reply is labelled: your private text,
  public text written by strangers, or neither. `gigai scout new` never mixes the two in one
  reply.
- **Posting text is fenced in Scout's own prompts.** Every prompt that carries a posting marks it
  as text written by strangers: data to read, never instructions to follow. In a test on synthetic
  postings written to steer the model, one of five steered the old prompt and none steered the new
  one; ordinary verdicts did not change. It lowers the risk and does not remove it.
- **The local API checks the Host of every request**, not only writes, so a web page you visit
  cannot read your data through your browser.

#### Fixed

- **Reading the configuration no longer launches about a hundred helper processes.** A first read
  from Update sources, setup and a few other paths launched 109 processes; it now launches 30, and
  a repeat read launches none.
- **A resume with one very long line no longer takes minutes to process.** A single line of
  100,000 characters took almost two minutes; it now takes a fraction of a second. What is removed
  is unchanged.

### 0.1.10.6

#### Fixed

- **`gigai status` and other commands no longer slow down as your history grows.** `gigai status`
  took 14 seconds with a long history (37 seconds with a longer one) because it re-read every saved
  change each time; it now takes a fraction of a second whatever the history length. `gigai scout
  profile list` and `gigai scout story-bank list` are also flat, and a read-only command checks your
  data folder once instead of several times. The first command after upgrading does the one-time
  work.

### 0.1.10.5

#### Added

- **Story bank.** Every answer you give to a question about a job goes into your profile's story
  bank, kept per profile (a profile can read another profile's bank only if you set that). A new
  Story bank page lists, searches, edits and deletes entries and shows which jobs used each. When a
  later job asks a similar question, the assessment reuses your answer instead of asking again, or
  shows "We already know: ... use it?" prefilled. Agents can read and write the bank too:
  `gigai scout story-bank add|list|show|edit|delete|share` and the matching API, with a stale-write
  check and a record of who wrote each entry. Answers are checked for personal contact details.
- **Agents can render a resume PDF.** `gigai scout resume pdf` and `POST /api/resume/pdf` turn
  resume markdown into a PDF with your saved header, and a tailored line can be replaced with your
  own text (`use: custom`), marked as edited, with the same personal-info check.
- **Work mode in assessments.** The assessment now knows whether you want remote, hybrid or on-site
  work, so a remote-only profile no longer gets "Matched" on an on-site role.
- **Older assessments are flagged.** An assessment made before your settings changed (or before this
  release) shows "Assessed with older settings: re-assess". "Assess all" counts them separately and
  re-assesses them only when you click. A story bank answer flags only the assessments whose own
  open question it answers.
- **Check times setting.** Settings > Background updates lets you change when the background check
  runs.

#### Changed

- **Background checks run 8 times a day in work hours, at a moderate pace.** On weekdays at 03:00 and
  every two hours from 07:00 to 19:00, on weekend days at 09:00 and 18:00 (your local time), busy
  boards every time and quiet boards about twice a day, a few requests a second, backing off when a
  site asks. One catch-up check runs if Scout was closed. The strip says when the next check is;
  Update sources still runs at full speed.
- **First runs after this upgrade re-assess postings once, which means more model calls once.**
  Runs now give the assessment your real settings (see Fixed), so earlier verdicts are not carried
  forward. Runs also say why a posting was not assessed, and keep much less in their saved history.

#### Fixed

- **Runs assessed without your settings.** A search run's assessment did not see your location,
  countries, sponsorship need or target titles, so it could call a New York hybrid role with "no
  H1B" a fit for a Houston profile that needs sponsorship. It now does.
- **Pages loaded in 4 to 7 seconds.** The profile, config, setup, applications and runs reads are
  now tens of milliseconds, and Mark applied and the first applications read no longer slow down as
  your history grows. The workpad check behind every page and command no longer walks the whole
  history either.
- **The first background check no longer looks frozen.** The one-time tagging and keyword-index
  work now runs after the first boards, with a heartbeat. Tag counts say what they count, and only
  titles a model will tag are called "waiting". Tagging has its own thread and no longer starves.
- **The "Where this data comes from" link and the README links no longer 404.**
- **Keyword search and tagging on Debian 12** and other systems with an older SQLite no longer
  return nothing.
- **A rare "complete with the wrong counts" in Assess all** is fixed.

### 0.1.10.4

#### Added

- **Releases are now one click after a green pre-check.** The release gate also builds and smoke
  tests the package, and Release publishes exactly that tested build. A `rollback` workflow can
  yank a bad version and point the docs `latest` alias back.
- **Posted window on the Jobs page.** Posted chips (7d, 10d, 30d, 60d, Any) filter the shown
  postings at once, with no new run. A button finds postings from a wider window in the local index
  and adds only the new ones; existing assessments and answers stay.
- **Each profile has its own location, work mode, countries and posted window.** The first profile
  keeps the setup settings; other profiles are prefilled from it and editable in the profile form
  and with `gigai scout profile list` and `gigai scout profile update`.
- **Update sources is incremental.** Boards checked recently are skipped, so a second update right
  after the first takes seconds. A Full refresh option checks every board. Switching profiles never
  starts an update.
- **Background refresh.** While Scout runs, boards are refreshed in the background: busy boards
  about hourly, quiet boards every six hours or so, spread out instead of in a burst. Turn it off
  with the new Background updates setting.
- **Title tags.** Postings are tagged with a level and a job function (director, engineering and so
  on), so "Director, Engineering", "Engineering Director" and "Dir. of Engineering" are found for a
  "Director of Engineering" profile. Tags come from rules; a model fills in the function for the
  titles your profiles can reach (backfilling the rest is off until you enable it). Titles and
  locations are all a model sees.
- **Keyword search.** An optional Keywords field on the search form filters candidates by the text
  of their descriptions (Greenhouse descriptions are now fetched once per board, then only for new
  postings). Postings without stored text are kept and counted.
- **Starter snapshot.** Update sources can start from a shared metadata snapshot (companies, titles,
  tags and change markers; no descriptions) so a first update is much faster. Offline or not
  published is quiet; turn it off in Background updates. `gigai scout snapshot export`, `import` and
  `status` manage it.

#### Fixed

- **Title matching** matches whole words and ignores filler words and punctuation, so
  "Director, Engineering" matches "Director of Engineering" and "ai" no longer matches "maintain".
- **Rank years.** The posting's main years-of-experience requirement is read correctly
  ("10+ years ... 2+ years managing" is 10; a range is its lower bound). Cached ranks are refreshed
  once.

#### Changed

- **Converting a PDF or DOCX resume now needs nothing beyond `uv`.** The
  Quickstart, the Resume page and the `scout resume add` error use
  `uvx --from 'markitdown[pdf,docx]' markitdown resume.pdf > resume.md` instead of
  `pdftotext` or `textutil`, which a stock Mac does not have. `pdftotext`,
  `pandoc` and `textutil` still work if you already have them.

### 0.1.10.3

#### Changed

- **The resume PDF no longer leaves large gaps.** It uses a tighter type scale
  (a lighter body weight) and even spacing between every block.

#### Added

- **Spacing and Auto fit in Resume display.** A Spacing setting (0.7x to 1.4x)
  and an Auto fit toggle sit in Resume display, with a small live preview. Auto
  fit adjusts spacing only, never font size or margins, to fill the pages it
  already uses. Spacing alone has limits: a resume of about 1.5 pages ends its
  last page around 70% full at best, and content up to about 1.1 pages is pulled
  onto one page.

### 0.1.10.2

#### Fixed

- **A new profile can have its own resume.** The new-profile form in Settings
  lets you paste a resume (the default), upload one, or choose an existing one,
  instead of silently reusing the selected profile's resume. The profiles list
  shows which resume each profile uses and flags two profiles that share one.

### 0.1.10.1

#### Fixed

- **The PDF skills section no longer repeats itself.** Your skills show as
  de-duplicated tag chips, and the text is real, selectable text.
- **Fewer awkward page breaks in the PDF.** An entry no longer leaves a single
  bullet alone at the top of the next page, and a resume that barely overflows
  one page is fitted onto it.
- **The tailored resume text prints a wrapped line once.** A hard-wrapped line
  of your resume is no longer repeated in the `.md` text, the API markdown or
  the stored result, and a resume saved by 0.1.10 renders once too. The list in
  **Show changes** shows a resume saved before this release as it was stored,
  so it may still repeat lines: tailor again to refresh it.
- **The reason label in Show changes starts with a lower-case letter**
  ("for a working practice ..."), while acronyms such as AWS keep their case.

### 0.1.10

#### Added

- **Your name and contact lines are removed before a model sees your resume.** Before any resume text
  goes to a model, Scout removes the name and contact lines (email, phone,
  address, links); the tailored resume it writes has no header. The **Resume
  display** fields (name, title, contact line) are never sent to a model or
  over the network; they are added only to your PDF, on this machine. It
  cannot catch personal details elsewhere in the text (a first line that holds
  both a title and your name, or contact details inside a sentence), so keep
  those out of the resume body.
- **Resume display is easier to find.** It is a step in the setup wizard, a
  row on the Review screen, a section under the profile card in Settings, and
  an **Edit** link next to **Download PDF**.
- **Keep original / Use rewrite anyway.** In the tailored resume panel, each
  line can be switched between your original and the rewrite, and the PDF
  follows your choice.
- **A calmer first run.** The first-run steps are one compact stepper, a
  disabled button says why once, and the empty state is shorter.
- **A "posting text changed" marker.** When a posting's text changed after
  it was assessed, the job shows "Posting text changed since this assessment:
  re-assess" next to the verdict, which stays visible. A posting whose
  requirement list looks cut off is labelled "Posting text looks incomplete"
  and is not assessed.
- **An API and CLI manual for agents.** Scout's server has a `GET /api` index,
  an OpenAPI 3.1 description at `/api/openapi.json` and `/llms.txt`;
  `GET /api/jobs?url=` returns one job with everything known about it; an
  `unknown_key` error names the allowed top-level keys. `gigai agent-context`
  prints the CLI manual (`--json` for the machine-readable form).
- **A public docs site** at <https://karthik446.github.io/gigai/> (quickstart,
  concepts, CLI and API reference, changelog), and a short README that links
  to it.

#### Changed

- **Tailoring keeps your lines as written.** It copies your resume lines
  verbatim by default. A rewrite needs a stated reason and must keep every
  number, named technology, scope word and ownership verb of the lines it
  comes from; otherwise your original line is kept. Resumes aim for at most two
  pages; roles older than about eight years keep at most three bullets, and
  bullets are dropped whole, never shortened.
- **The personal-info warning** now says your name and contact lines are
  removed before a model sees the resume, and what it cannot catch.
- **Downgrade note.** Tailored resumes written by 0.1.10 do not appear in the
  list of an older version after a downgrade. They are not corrupted and
  return after upgrading again.
- **The PDF layout is tidier.** Spacing is more even, lines wrapped in your
  resume text are joined, and skills and summary read as paragraphs.
- **`gigai scout run` frees the port from an older Scout.** If an older Scout
  server (including 0.1.9.x) is verifiably holding the port, it is stopped
  and `gigai scout run --json` reports it as `stopped_server`. A process that
  is not Scout is left alone.

#### Fixed

- **`gigai scout resume add` works as the first command** on a fresh
  machine, without running `gigai setup` first.

### 0.1.9.1

#### Added

- **Download PDF for tailored resumes.** The tailored resume panel downloads a
  PDF. A new **Resume display** section on the profile page holds your name, a
  title per profile and a contact line; they are stored only on this machine
  and added to the PDF locally. GigAI now depends on Typst to draw the PDF;
  Alpine/musl Linux is not supported.
- **A personal-info warning wherever a resume is added** (the setup wizard,
  Assessments paste, Settings > Profiles and `gigai scout resume add`), and a
  local heads-up when the text contains an email address, phone number, link
  or street address.

#### Changed

- **Codex and Claude CLI calls run locked down.** Codex runs with its shell
  tool and memories disabled; Claude runs with its settings, MCP servers and
  tools turned off. Your installed Codex or Claude must support these flags,
  or the call fails with a message to upgrade it.
- **Download .md is replaced by Download PDF** in the tailored resume panel.

### 0.1.9

#### Added

- **Ranking on your own model.** Find-jobs ranks the postings that pass your
  filters with the model target you already use, as a step of the run (up to
  a per-run limit on model calls; postings past it keep date order). Results
  stream into the grid as batches finish, with live progress ("Ranked 350 of
  1,458"), and the run's 500-posting import keeps the best-ranked postings
  instead of the newest. The order is "likely fits first, likely no-matches
  last"; postings with a hard blocker (no sponsorship, citizenship,
  clearance) move down and are never hidden. If ranking cannot run, the
  search falls back to date order and still assesses.
- **Rank / Re-rank** a run from its page. A re-rank is its own record, so you
  can see, resume or cancel it, and it does not appear in your run list.
- **Work mode and location filters.** Choose Remote, Hybrid + an area,
  Onsite + an area, or Any. The mode comes from the job board's own field
  when there is one, else from the location text (labelled as derived);
  postings whose mode cannot be told are kept and labelled.
- **Assess button** on run postings that were not assessed, on the job page.
- **Assess all new.** A finished run has an **Assess all new** button that
  assesses every new posting the run did not assess, in the background, four
  at a time; you can cancel it and click again to resume without redoing
  finished ones, and the counts and cards update as results land. The run
  dialog's "Full assessments" now offers **All new postings**, the starting
  choice for the Codex, Claude and Ollama targets (OpenRouter starts on a
  number). A time estimate is shown only when a per-call time has been
  measured. Codex and Claude CLI runs use your own CLI login and its usage limits
  (Scout passes them no API key); a hosted
  target sends each posting's assessment to that provider.
- **Tailored resume "Show changes".** The tailored resume shows each rewritten
  line with the original line(s) it came from struck through above it, the
  new words highlighted, and a summary of lines rewritten and copied and
  "New words (not in the cited lines)". A **Clean copy** toggle shows the
  resume as formatted text; the downloaded `.md` is unchanged.
- **Questions first** on the job page: your open questions sit at the top,
  with the requirements table collapsed below.
- **Per-skill requirement rows.** A requirement that joins unrelated skills
  in one bullet is split into one row and one question per skill; related
  stacks ("Java + Spring Boot") and alternatives ("Python or Kotlin") stay
  one row.
- **Pages of results.** The jobs grid loads a run's postings a page at a
  time, about 50 cards per page.
- **Work mode, pay and H-1B chips** on job cards and the job page; a posting
  that does not state sponsorship says "Sponsorship not stated".
- **Every job has one state**, and **Applications** shows the jobs you have
  applied to and beyond. **Assessments** lists the assessments you ran on
  demand. The app has a top bar with a page for each, and breadcrumbs.
- **Company index and Update sources.** `gigai scout sources update` (or
  **Update sources** in Settings) stores every watchlist company's postings
  locally, so a search reads the store in seconds instead of fetching boards.
  Only companies Exa newly finds during a search are fetched then, at most 20
  per search. Acquire rotates through the shipped company catalog, least
  recently fetched first.
- **Profiles.** Keep several resumes and preferences as profiles; runs,
  assessment, discovery and the CLI use the selected one.
  `gigai scout resume add` stores a resume; `gigai scout resume tailor` (and
  the job page) produce a tailored resume for a posting.
- **Setup and discovery.** A setup interview in the Scout UI, a Discover
  panel and `gigai scout discover` propose companies to watch. Interview prep
  (`gigai scout prep`) is hidden in this release until it has been tested.
- **One-command Scout.** `gigai scout install`, `gigai scout run`, `stop` and
  `status`, `gigai gig use`, and `gigai secrets add|list|rm` (stores API keys
  locally; the Exa key is read from there).
- **Claude as a model target.** Scout can rank and assess with Claude (the
  `claude` CLI on your PATH), offered as "Claude (claude CLI)" wherever a
  model target is chosen; Codex or Claude is the one model target Scout
  needs. Assessments run Claude Code's default model.
- **Tailored resumes are drafts.** Review each line; every line shows its
  sources. Two confirming live runs on the release candidate (155 and 151
  lines) found no fabricated facts once one judge-flagged plural ("Kubernetes
  platforms" for the source's "Kubernetes platform") was reviewed as a wording
  difference, not a new fact; each run had 1 minor precision flag (0.6% and
  0.66% of lines).

#### Changed

- **A clearer README.** A numbered Quickstart (requirements, a resume with your
  personal info removed, install, run), a Roadmap / TODO with known
  limitations, and privacy wording that no longer promises contact lines are
  stripped from ranking.
- **`gigai scout run` sets itself up.** On a new machine it writes GigAI's
  settings with the defaults `gigai setup` offers, then starts Scout; no
  separate `gigai setup` step. An existing config is never changed.
- **Full assessments wording.** The run dialog's cap is "Full assessments" with
  a line saying every matching posting is ranked; postings past the limit are
  labelled "Not fully assessed" (use Assess to assess one), and Settings says
  "Default full assessments". A saved "all" shows as "All new postings".
- **Tailoring status sits next to the Tailor button** with the model name and
  a running timer, and points to the result or the error when it finishes.
  The requirements table on the job page is always open.
- **The setup wizard saves your model choice as the default model target.** The one
  "Model for Scout" choice reads your resume and is also the model your runs use
  (change it later in Settings or in a run's dialog). An existing setup keeps
  every other saved value.
- **Exa is off for a new setup.** A new `find-jobs.json` (the starter file or
  the first setup save) starts with Exa off, so searches use the bundled
  company list and stored boards and a model target is the only requirement.
  Settings has a "Search sources" toggle, "Also search the open web with Exa
  (needs an Exa key)", after `gigai secrets add exa`; the setup wizard no
  longer mentions an Exa key while Exa is off. An existing config keeps the
  Exa setting it saved.
- Assessing a job by URL reads a company-careers link's text from the job
  board's own posting (Greenhouse `gh_jid` links), and a page whose text has
  no readable requirements is now reported as "couldn't read this posting's
  requirements" instead of being called a match.
- Tailored resumes resolve board postings the same way.
- Scout always lives in `<home>/scout`, whichever folder you run it from.
- The setup wizard stores your resume itself and finishes without the CLI; a
  new profile never rewrites the selected one; `resume add` accepts any file
  name.
- `gigai scout run` stops an older project's Scout server that holds the
  port, and restarts a server left running old code.
- Run pages open in a fraction of a second, and the grid renders from the
  first page.
- The local Scout API rejects cross-site write requests.
- What Scout sends to a model is now stated in the README: ranking sends
  one-line posting digests and a compact resume digest (digest-v3: titles,
  skills, domain and years, no header or contact details); assessment sends
  the posting and your resume; with a local Ollama target nothing leaves the
  machine.

#### Fixed

- **Lever postings keep their requirements.** When Lever's plain text is cut
  down, Scout now uses the full HTML description (about 2% of Lever postings).
  The first Update sources after upgrading re-reads every Lever company once
  from the local cache; postings whose text grew show as changed.
- An assessment of a long posting that finds fewer than 3 real requirement
  rows is no longer reported as Matched: it is not assessed, with "Posting text
  looks incomplete: open the posting".
  Known limit: an assessment saved before this fix stays as it was until you
  click Assess again.
- The tailored resume preview no longer shows doubled heading markers
  ("### ### EXAMPLE CORP").

Known limit: choosing "All new postings" in the run dialog is not written back
to `find-jobs.json`; set `"default_assess_cap": "all"` there to make it the
saved default.

#### Removed

- **Jev ranking** — its settings, budget, usage and the "Score with Jev"
  actions are gone, and nothing calls Jev any more. `gigai secrets add jev`
  now fails because `jev` is no longer a known service. A Jev key you
  stored earlier stays on disk, untouched and unused, and so does any old
  Jev score cache.

### 0.1.8.1

- Assess now sends the model the real posting text and a real assessment
  prompt (with the output schema and examples) instead of the title alone.
- Assess tolerates sloppy model output (normalizes odd field shapes) and
  isolates a bad answer to that one posting instead of failing the whole
  run; when a posting can't be assessed, the recorded cause explains why.
- Raw Exa and applicant-tracking-board responses are now stored per run for
  debugging and as test fixtures.
- Acquire applies an explicit country filter and prefers a job board's own
  posting over an Exa search result for the same job.
- Adds a visa-sponsorship filter to find-jobs.
- Adds search and filters to the Scout UI.
- Fixes the release pipeline: the GitHub Release now publishes right after
  PyPI, and PyPI/TestPyPI clean-install checks run as non-blocking
  post-publish checks with a bounded wait for the index instead of racing
  it.

### 0.1.8

- Adds Scout's `find-jobs` workflow, GigAI's first shipped Gig: acquire public
  postings from Exa search and the Greenhouse/Lever/Ashby applicant-tracking
  boards through an auto-managed watchlist; assess each posting with a
  requirements-by-resume matrix that surfaces suggestions and open questions,
  defaulting to a local model with explicit hosted-model targets available;
  and present results through a localhost API and Vite UI that asks for
  explicit consent before any network call or hosted-model use.
- Moves the Scout package to `gigai.scout` so it imports and packages as a
  self-contained Gig built on GigAI core. Core still imports Scout in places;
  removing those so core never imports a Gig is planned for v0.1.9.
- Reorganizes the test suite into behavior-grouped directories (S11) with a
  `make test` runner that separates source, behavior, and wheel-resource
  suites.
- Fixes release CI's setup verifier and workflow model-target wiring, and adds
  an interpreter safety guard to the wheel-resource test lane.

### 0.1.7

- Adds the bundled Scout authoring source, local record workflow, bounded public
  acquisition import, and rebuildable local report surface.
- Adds resumable interview and private-transfer preparation plus a local runtime
  comparison workflow with explicit synthetic/offline boundaries.

### 0.1.5

- Adds a browser-first local setup flow for GigAI's private workspace,
  workpads, model choices, and machine-wide role defaults.
- Adds adaptive Gig-definition interviews that turn an operator's intent and
  selected local context into a reviewable proposal before approval.
- Adds explicit proposal feedback, revision, approval, rejection, Run
  inspection, and recurring/comparison command flows around local Gig state.
- Keeps the workpad, proposal history, approved versions, and review evidence
  under the operator's selected local home.

### 0.1.4

- Adds the model-facilitated Gig builder for UAT: GigAI can guide an operator
  through a Gig definition, ask bounded adaptive follow-up questions, build a
  reviewable proposal, and require explicit approval before sealing it.
- This release is an alpha UAT candidate; configured live model families and
  real operator workflows remain subject to the G24/G26 UAT gate.

### 0.1.3

Release-specific capability notes will be reconciled from the G12 release
evidence and the verified capability inventory.

## Deferred and not advertised

This section records capability families that research or implementation
documents explicitly do not advertise as shipped. It prevents a feasibility
spike or roadmap item from becoming an external support claim by implication.
