SHELL := /bin/sh

UV ?= uv
WHEEL_PYTHON ?= .wheel-venv/bin/python
TEST_XDIST_WORKERS ?= auto
TEST_XDIST_MAX_WORKERS ?= 14
TEST_XDIST_DIST ?= worksteal

.PHONY: test test-macos-smoke test-operator-home test-operator-writes test-core-flow test-source test-behavior test-wheel test-installed test-live test-debian-offline unit-tests test-changed api-e2e fixture-home compat-sweep eval-live learning-link-check lint

# 0110-10-08: names the package uses and never defines. 0.1.10.9 shipped `time.monotonic()` in a module with no
# `import time`, on a line only a large store reaches: no test ran it, and nothing read the code for it. Every PR
# runs this (the `lint` job of pull_request.yaml). ruff is not a project dependency (uv.lock does not hold it):
# `uv tool run` fetches the one version pinned here.
# 0110-10-hf2: every pyflakes rule (ruff `F`), not only undefined names (F821, F823): also imports and variables
# nothing uses (F401, F841) and a name defined twice (F811). An import kept for other modules to import from
# there (a re-export) or for what importing it does says so on its line: `# noqa: F401 - <reason>`.
RUFF_VERSION ?= 0.16.10
lint:
	$(UV) tool run ruff@$(RUFF_VERSION) check --select F --no-fix src/gigai gigs

# Complete portable offline coverage: one source discovery pass, the existing
# deterministic behavior evaluation, and a fresh wheel plus every installed
# verifier and installed test node.  Live/provider/UAT and Debian-container
# gates are deliberately separate targets below.
test: test-source test-behavior test-wheel

# test-gap-001: an API end-to-end suite that drives Scout only through
# HTTP, against the real supervisor (the same entry `gigai scout run
# --no-browser` uses), a temp --home, and a real managed workpad. Fakes only
# the network edges (a fixture ATS/Exa transport, a fake model adapter --
# both existing, already-inert-unless-set bindings.py seams). Own lane, not
# part of `make unit-tests` (see that target's own comment): each test
# spawns a real child server process, so it is naturally excluded by the
# fast_unit AST classifier (tests/conftest.py) rather than needing a
# separate pytest marker or testpaths change. Localhost-only; no live
# provider/network calls. Run at wave ends and before release, per the
# coordinator's plan.
api-e2e:
	$(UV) run --locked --extra test pytest tests/api_e2e -q

# H1: the 0.1.11.13 baseline fixture home (tests/fixtures/homes/0.1.11.13.{tar.zst,counts}), built by the
# RELEASED 0.1.11.13 via uvx in a scratch HOME (never ~/.gigai), and the compatibility sweep (PLAN §1.1): every
# commands.yaml entry's --help on OLD and NEW, then the journeys on NEW against that home. Allow-list:
# tools/compat_sweep.allow.
OLD ?= uvx --from gigai==0.1.11.13 gigai
NEW ?= $(UV) run --locked gigai
fixture-home:
	h=$$(mktemp -d "$${TMPDIR:-/tmp}/gigai-fixture-home.XXXXXX") && HOME="$$h" bash tools/build_fixture_home.sh && rm -rf "$$h"

compat-sweep:
	bash tools/compat_sweep.sh "$(OLD)" "$(NEW)" tests/fixtures/homes/0.1.11.13.tar.zst

# Fast inner-loop lane: only tests tests/conftest.py's AST classifier marks
# fast_unit (no filesystem, process, network, or mutable-workpad seam,
# tracing same-file helpers and cross-file test-to-test imports). Measured
# at 719 tests / ~6.6s wall on the 14-CPU reference host with -n 0 (stale: see UNIT_WORKERS below). Does not replace `make test`; see
# S19-test-suite-diet spike's revision note (kept in the maintainers' local
# orchestrator docs).
# --ignore=tests/api_e2e: test-gap-001's suite spawns a real child server
# process per test, and every -m fast_unit selector here is otherwise
# marker-based (never a path), so without this a handful of its tests that
# happen to have no filesystem/process/network seam of their own (the
# route-inventory AST-scan tests) would still get collected and run here,
# even though the suite as a whole belongs in its own `make api-e2e` lane.
# 0.1.11.1: the lane is no longer 719 tests: it is 2,730 (EXECUTED 2026-10-06), 207 s unparallelized and
# 107 s with UNIT_WORKERS=4 on a laptop. CI (the PR lane and the release pre-check) passes UNIT_WORKERS=4.
UNIT_WORKERS ?= 0
unit-tests:
	$(UV) run --locked --extra test pytest -m fast_unit -q --durations=25 -n $(UNIT_WORKERS) --dist $(TEST_XDIST_DIST) --ignore=tests/api_e2e

# 0.1.11.1: the PR lane's second half. The test files that import what changed since BASE (a commit id; the
# push's previous head in CI), chosen by tools/ci_select_tests.py; nothing when the change cannot be mapped or
# the selection is over 500 tests (the nightly `full` run covers those). Not part of `make test`.
# 0.3.7: pytest's exit 5 (no test collected: every selected test is one this lane deselects, e.g. a push that
# changes only browser tests) passes; a failure, an error, an interrupt or a usage error (1-4) still fails.
#   make test-changed BASE=origin/main
BASE ?= HEAD~1
test-changed:
	@files="$$(python3 tools/ci_select_tests.py --diff "$(BASE)" HEAD)"; \
	if [ -z "$$files" ]; then echo "test-changed: nothing selected"; else \
	$(UV) run --locked --extra test pytest -q -n 4 --dist worksteal $$files; status=$$?; \
	if [ "$$status" -eq 5 ]; then echo "test-changed: the selected files hold no test this lane runs"; \
	elif [ "$$status" -ne 0 ]; then exit "$$status"; fi; fi

# The unfiltered invocation is authoritative for source, unit, integration,
# behavior-directory, CLI, and source-installed test discovery.  It uses a
# capped resource-aware xdist plan by default; override TEST_XDIST_WORKERS for
# measurement, e.g. TEST_XDIST_WORKERS=14.  The cap matches the measured
# 14-CPU host while the runner clamps actual workers to os.cpu_count().  Do not
# add overlapping G28 file selectors here; they were previously run and then
# repeated by this full invocation in the default PR lane.
test-source:
	$(UV) run --locked --extra test python tools/run_ci_tests.py source \
		--xdist-workers "$(TEST_XDIST_WORKERS)" \
		--xdist-max-workers "$(TEST_XDIST_MAX_WORKERS)" \
		--xdist-dist "$(TEST_XDIST_DIST)"

# ci-spike: the release gate's macOS check. The files that failed only on macOS
# in 0.1.8-0.1.9: Scout server health/port takeover, installed init scenarios,
# and the setup -> config -> run journey. Not part of `make test`.
test-macos-smoke:
	$(UV) run --locked --extra test python -m pytest -n 3 --dist $(TEST_XDIST_DIST) \
		tests/behaviors/scout_find_jobs/test_scout_port_takeover.py \
		tests/behaviors/scout_find_jobs/test_scout_run_supervisor.py \
		tests/behaviors/installed_release/test_g04_installed_scenarios.py \
		tests/api_e2e/test_setup_config_run_poll_results.py

# 0110-9-01: the operator-sized timing gate (REQUIRED in the release pre-check: the `operator-home` job of
# pull_request.yaml, profile `release`). The real server process on a synthetic home the size of the operator's
# (290,000 postings, 10,350 companies, 2 profiles; tests/support/operator_home.py: no request, no real home is read):
# one build for 8 requests at once, progress and responsive routes during it, warm reads under 500 ms, bounded
# memory, a warm fresh process, and (0110-10-08) `gigai scout new --no-assess --json` doing the first build itself
# with the server stopped. About 2 minutes. Without GIGAI_OPERATOR_GATE=1 (the normal suite) the same test
# runs on a tenth of that home.
test-operator-home:
	GIGAI_OPERATOR_GATE=1 $(UV) run --locked --extra test python -m pytest -n 0 -q -s \
		tests/behaviors/scout_pipeline/test_operator_sized_home.py

# 0.1.10.11 SGATE: the write timing gate (a step of the release pre-check's `operator-home` job). The bar: no
# interactive operation over 1 s on the operator-sized home. Thirteen saves and reads (PUT /api/setup, the answers,
# a profile rename and create, the master's add, edit and retire, `gigai scout resume add`, a selection refresh,
# Assess, the job page, the Jobs list of a fresh server), each on a fresh copy of the 0.1.10.10 S1 fixture (the
# operator-sized home plus a stored master, GIGAI_WRITE_GATE_JOBS finished pipeline jobs per profile, default 100,
# and a question every assessed job asked) and a fresh server process, with the git processes each one started
# beside its seconds. The table to paste into the "ready" message: build/write-gate/table.md (GIGAI_WRITE_GATE_OUT).
#   GIGAI_WRITE_GATE=report (the default)  prints the table; fails only when an operation is refused or a finished
#                                          one is over its git-process ceiling
#   GIGAI_WRITE_GATE=enforce               an operation over 1 s (x GIGAI_TEST_LATENCY_SCALE) fails it too
# An operation still running after GIGAI_WRITE_GATE_STOP_SECONDS (default 30; 0 waits to the end) is stopped and
# reported as such. GIGAI_WRITE_GATE_HOME=<a folder under the temporary directory> keeps the fixture for the next
# run. Runtime on a laptop: see the gate's docstring (tests/behaviors/scout_pipeline/test_operator_sized_writes.py).
test-operator-writes:
	GIGAI_OPERATOR_GATE=1 GIGAI_WRITE_GATE=$${GIGAI_WRITE_GATE:-report} $(UV) run --locked --extra test python -m pytest -n 0 -q -s \
		tests/behaviors/scout_pipeline/test_operator_sized_writes.py

# 0110-10-hf2, a standing release rule: `gigai scout new` and the commands around it must run to the end before a
# release is called ready (REQUIRED in the release pre-check: the `operator-home` job of pull_request.yaml).
# tools/core_flow.py builds the wheel, installs it with uv into a clean environment, and runs the INSTALLED `gigai`
# command on the operator-sized synthetic home (290,000 postings, 10,350 companies, 2 profiles; with
# GIGAI_OPERATOR_HOME_PREBUILT a fresh copy of the home built once), first with no server and a read model that was
# never built, then again with the server running: resume add, sources update (local fixture boards, 600 boards
# changed each time), new --no-assess, new --yes, jobs list, assess, resume tailor, resume master init --dry-run,
# master init, master selection refresh, status. No network, no model (the fixture model target). A step fails on a
# non-zero exit, a traceback or "Error" on stderr, stdout that is not JSON, or its own check. About 6 minutes on a
# laptop. The table to paste into the "ready" message: $(CORE_FLOW_OUT)/table.md; each step's output: $(CORE_FLOW_OUT)/logs/.
CORE_FLOW_OUT ?= build/core-flow
# 0.1.11.1: CORE_FLOW_ARGS="--postings 15000 --companies 1200" is the small-home form every PR and pre-check runs
# (about 90 s); the operator-sized form (the default) stays in the `full` run.
CORE_FLOW_ARGS ?=
test-core-flow:
	$(UV) run --locked python tools/core_flow.py --out "$(CORE_FLOW_OUT)" $(CORE_FLOW_ARGS)

# G28's deterministic evaluator is not a pytest test and therefore remains an
# explicit offline phase in the aggregate command.
test-behavior:
	$(UV) run --locked --extra test python tools/run_ci_tests.py behavior

# Build into a disposable directory and run the wheel-installed lane once.
# The runner enumerates every tools/verify_installed_*.py script, including
# newly added verifiers, then executes direct AST-derived installed-test ids.
# xdist options are intentionally source-lane-only and do not alter this lane.
test-wheel:
	$(UV) run --locked --extra test python tools/run_ci_tests.py wheel --wheel-python "$(WHEEL_PYTHON)"

# CI's wheel job can call this after its setup/install steps without rebuilding
# the wheel.  It still runs the complete installed verifier/test selection.
test-installed:
	$(UV) run --locked --extra test python tools/run_ci_tests.py installed --wheel-python "$(WHEEL_PYTHON)"

# Real local-model/provider/UAT execution requires explicit operator consent
# and configuration.  It never runs from `make test`.
test-live:
	@if [ "$${GIGAI_G30_UAT:-}" != "1" ]; then \
		echo "refusing live/provider UAT: set GIGAI_G30_UAT=1 explicitly" >&2; \
		exit 2; \
	fi
	$(UV) run --locked --extra test pytest -m g30_live

# P7 (v0.1.9): the assess eval against the operator's REAL configured model
# target (tests/evals/run_assess_eval.py), reading ~/.gigai (or $GIGAI_HOME)
# read-only and writing one report under ../orchestrator/research/evals/.
# Same consent gate shape as test-live: it never runs from `make test`, and
# the offline checks (tests/evals/test_eval_fixtures.py in unit-tests,
# tests/evals/test_eval_harness.py with the fake model in the source lane)
# never call a model.  Pass flags through EVAL_ARGS, e.g.
#   GIGAI_ASSESS_EVAL_LIVE=1 make eval-live EVAL_ARGS="--max-calls 30 --with-jev"
eval-live:
	@if [ "$${GIGAI_ASSESS_EVAL_LIVE:-}" != "1" ]; then \
		echo "refusing the live assess eval: set GIGAI_ASSESS_EVAL_LIVE=1 explicitly" >&2; \
		exit 2; \
	fi
	$(UV) run --locked --extra test python tests/evals/run_assess_eval.py $(EVAL_ARGS)

# 0.1.11.10 shipped lessons, slice 6: re-verify every external link of the shipped learning courses before a
# release (tools/learning_link_check.py: one GET per page under the generator's own outbound policy, the anchor
# and section of every practice-path item, no model call, a report under build/ and nothing written into the
# package). It talks to other people's documentation hosts for minutes, so it is never part of a default lane:
# without GIGAI_LINK_CHECK=1 it prints what it would fetch and the time estimate, and stops.
#   GIGAI_LINK_CHECK=1 make learning-link-check LINK_CHECK_COURSES=<shipped course folder, or the folder of several>
LINK_CHECK_COURSES ?= src/gigai/scout/data/learning/shipped
LINK_CHECK_OUT ?= build/learning-link-check
learning-link-check:
	@if [ "$${GIGAI_LINK_CHECK:-}" != "1" ]; then \
		echo "learning link check: GIGAI_LINK_CHECK is not 1, so this only prints what it would fetch" >&2; \
	fi
	$(UV) run --locked python tools/learning_link_check.py $(LINK_CHECK_COURSES) --out $(LINK_CHECK_OUT)

# Debian's direct-mount/read-only container contract is a platform-specific
# CI gate.  It remains explicit because it cannot be truthfully run on every
# developer host and is not silently treated as a portable local pass.
test-debian-offline:
	docker build --tag gigai-debian-offline:local --file containers/debian-offline/Dockerfile .
	docker run --rm \
		--network none \
		--read-only \
		--user 10001:10001 \
		--tmpfs /tmp:rw,exec,nosuid,nodev,mode=1777 \
		--tmpfs /audit/home:rw,nosuid,nodev,uid=10001,gid=10001,mode=0700 \
		--tmpfs /audit/target:rw,nosuid,nodev,uid=10001,gid=10001,mode=0700 \
		--tmpfs /audit/workpad:rw,nosuid,nodev,uid=10001,gid=10001,mode=0700 \
		--env HOME=/audit/home \
		--env GIGAI_AUDIT_HOME=/audit/home \
		--env GIGAI_AUDIT_TARGET=/audit/target \
		--env GIGAI_AUDIT_WORKPAD=/audit/workpad \
		gigai-debian-offline:local

# Public docs site (gigai-docs/, Astro Starlight; Node 22). Reference pages (CLI, Scout API,
# changelog) are generated from the code; commit what docs-gen writes. CI runs docs-check.
# docs-gen replaced 0110-008's `cli-manual` / docs/cli.md: one generated manual, one freshness gate.
.PHONY: docs-gen docs-check docs-dev docs-build
docs-gen:
	$(UV) run --locked python tools/docs_gen.py

docs-check:
	$(UV) run --locked python tools/docs_gen.py --check

docs-dev: docs-gen
	cd gigai-docs && npm ci && npm run dev

docs-build: docs-check
	cd gigai-docs && npm ci && npm run build

# Release screenshots (tools/media; 0110-049). Builds a synthetic demo home in a temporary HOME
# (never ~/.gigai), runs the real Scout server on fixture transports (no network, no model),
# takes the UI screenshots (Playwright, 1280x800, light + dark) and the terminal frames, then
# runs the privacy gate (DOM text + OCR; a hit exits non-zero). About 80 s; timings are printed.
# One-time tools, no sudo, no pip:  brew install tesseract   (Linux: apt-get install tesseract-ocr)
# `playwright install chromium` below downloads the browser once (about 95 MB, cached per user).
#   make media            build into $(MEDIA_OUT) (git-ignored)
#   make media-publish    build, then copy the set to gigai-docs/public/media/ (commit that)
#   make media-check      the committed set matches its manifest (no browser needed)
.PHONY: media media-publish media-check operator-ui-check
MEDIA_OUT ?= build/media
media:
	$(UV) run --locked --group media playwright install chromium
	$(UV) run --locked --group media python -m tools.media.build --out "$(MEDIA_OUT)"

media-publish: media
	$(UV) run --locked python -m tools.media.manifest publish "$(MEDIA_OUT)"

media-check:
	$(UV) run --locked python -m tools.media.manifest check gigai-docs/public/media

# Browser tests (tests/ui; the `ui` dependency group, Playwright + Chromium). A small synthetic
# home (tools/media/demo_home.py) in a temporary HOME, the real Scout server on fixture
# transports, no network, no model, never ~/.gigai. About 2 minutes, 25 s of them building the home.
# The default pytest run and the CI shards deselect `ui` tests (-m "not ui" in pyproject.toml).
# GIGAI_UI_REQUIRED=1: a missing browser is a failure here, not a skip. On a failed test the
# screenshot, trace, requests, console, server log tail and CPU/RSS samples are written to
# $(UI_ARTIFACTS)/<test>/. One-time: `playwright install chromium` below (no sudo, no pip).
# No retry anywhere: see tests/ui/README.md. Every run ends with its timing ceilings, measured against their limits
# (also $(UI_ARTIFACTS)/budgets.json). Structure and console errors fail a test; a timing ceiling (wall-clock, server
# CPU, server memory) is reported, and fails only with GIGAI_UI_BUDGETS=enforce (the first week: no CI numbers yet).
# CI: the `ui` job of pull_request.yaml runs `make ui-test` on every PR and release pre-check; the pre-check's
# `operator-home` job runs `make ui-test-operator` on the home it built for the timing gate.
#   make ui-test        every `ui` test on the small home (not the `operator_sized` ones): 25 tests, about 2 minutes
#   make ui-test-full   the release profile: the same, plus the `operator_sized` tests on the operator-sized
#                       synthetic home (290,000 postings, 10,350 companies, 2 profiles; tests/support/operator_home.py,
#                       built once per run in a temporary HOME; the real server process, cold, its background threads
#                       running). About 2.5 minutes on a laptop; the build time and the flow's numbers are printed and
#                       written to $(UI_ARTIFACTS)/operator-sized-jobs.json.
#   make ui-test-operator   the `operator_sized` tests alone: the half of ui-test-full that `make ui-test` leaves out.
#                       With GIGAI_OPERATOR_HOME_PREBUILT=<temporary HOME>/op it takes a home built once
#                       (`python -m tests.support.operator_home <that path> --pristine`) instead of building one.
.PHONY: ui-test ui-test-full ui-test-operator
UI_ARTIFACTS ?= build/ui-artifacts
ui-test:
	$(UV) run --locked --group ui playwright install chromium
	GIGAI_UI_REQUIRED=1 GIGAI_UI_ARTIFACTS="$(UI_ARTIFACTS)" $(UV) run --locked --group ui --extra test pytest tests/ui -m "ui and not operator_sized" -n 0 -q --tb=short --durations=5

ui-test-full:
	$(UV) run --locked --group ui playwright install chromium
	GIGAI_UI_REQUIRED=1 GIGAI_UI_ARTIFACTS="$(UI_ARTIFACTS)" $(UV) run --locked --group ui --extra test pytest tests/ui -m ui -n 0 -q --tb=short --durations=5

ui-test-operator:
	$(UV) run --locked --group ui playwright install chromium
	GIGAI_UI_REQUIRED=1 GIGAI_UI_ARTIFACTS="$(UI_ARTIFACTS)" $(UV) run --locked --group ui --extra test pytest tests/ui -m "ui and operator_sized" -n 0 -q --tb=short --durations=5

# 0110-9-01, a standing release rule: load the UI in a REAL browser on the operator-sized synthetic home before every
# release (tools/media/operator_ui_check.py; Playwright + Chromium, as `make media` installs them; about 2 minutes).
# The Jobs page loads on a cold server (the "preparing" message, then the rows), one job is opened, BACK shows the
# rows at once, the Background panel opens. Exits non-zero on a slow step, more than one request in flight for a
# resource, or a console error; the numbers and screenshots are written to $(OPERATOR_UI_OUT) (git-ignored).
OPERATOR_UI_OUT ?= build/operator-ui-check
operator-ui-check:
	$(UV) run --locked --group media playwright install chromium
	$(UV) run --locked --group media python -m tools.media.operator_ui_check --out "$(OPERATOR_UI_OUT)"
