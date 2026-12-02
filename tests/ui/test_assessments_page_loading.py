"""0.4.1 gigai-1i2: the Assessments page never claims a list it has not read.

Real server and page on the small home, the fixture model (no model call, no network); three synthetic on-demand
assessments are added through `POST /api/assess` (two against the profile, one against a pasted resume). The page
reads two lists for its cards: the pasted-resume store (`?profile_id=ephemeral`) and the profile's on-demand list
(`?profile_id=<id>&origin=quick_assess`); the Jobs view reads the profile's whole list (no `origin`) for its own
cards. Pinned:
- while the profile's list is on its way the page says "Loading assessments…" (`assessments-loading`) and shows no
  "N of N assessments" count, even with the pasted-resume card already in hand; when it lands, the full count;
- when that request fails (cut off, 500, a body that is not JSON) the page says so (`assessments-error`) with a
  Retry, never a "1 of 1"; Retry reads it again and shows every card;
- of overlapping reads only the newest counts: an older answer that lands last does not replace it;
- the top bar's badge counts that same read, so a first load on a route the Assessments page does not own (Settings)
  still makes it; and a re-read of a list already read in full keeps its cards in view (no "Loading" blink);
- the Assessments list is asked with `origin=quick_assess`; the Jobs view's read and the pasted one carry no origin.
The server's `origin` filter is not relied on: every assertion holds whether or not the server filters.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlsplit

import pytest

pytestmark = pytest.mark.ui

UI_ORDER = 15  # changes the shared home (three on-demand assessments): after the flows that only read it

LOADING = '[data-role="assessments-loading"]'
ERROR = '[data-role="assessments-error"]'
RETRY = '[data-action="assessments-retry"]'
COUNT = ".result-count"
GRID = '[data-role="jobs-grid"]'
FAULT_WAIT_MS = 10_000

_REQUIREMENTS = (
    " Requirements: five or more years building backend services in Python or Go; production experience with "
    "PostgreSQL and message queues; on-call ownership of the services you ship; clear written design notes. "
    "Nice to have: Kubernetes, Terraform and a public-cloud certification. The team is fully remote within the "
    "United States and works across three time zones; the role reports to the platform engineering lead."
)
SEEDED = (
    ("Zq Loading Probe Engineer Alpha", "Zq Loading Labs", None),
    ("Zq Loading Probe Engineer Beta", "Zq Loading Labs", None),
    ("Zq Loading Probe Engineer Pasted", "Zq Loading Labs", "Pasted resume: Python and Go services for seven years."),
)
TITLES = [title for title, _company, _resume in SEEDED]

#: Holds every read of the profile's assessments lists (any `profile_id` but the pasted store's) until the test
#: lets it go: `window.__heldLists[i].release(body?)` answers it with the server's own answer, or with `body`.
HOLD_JS = """(() => {
  const real = window.fetch.bind(window);
  const held = (window.__heldLists = []);
  window.fetch = (input, init) => {
    const address = new URL(typeof input === "string" ? input : input.url, location.href);
    if (address.pathname !== "/api/assessments" || address.searchParams.get("profile_id") === "ephemeral") {
      return real(input, init);
    }
    return new Promise((resolve, reject) => {
      held.push({
        query: address.search,
        released: false,
        release(body) {
          this.released = true;
          return real(input, init)
            .then((answer) => (body === undefined ? answer : new Response(body, { status: 200, headers: { "Content-Type": "application/json" } })))
            .then(resolve, reject);
        },
      });
    });
  };
})()"""

#: The reads the Assessments page counts: the ones asked with `origin=quick_assess`, or every held read when the
#: page asks none with an origin (a UI from before 0.4.1).
TARGETS_JS = """() => {
  const held = window.__heldLists || [];
  const own = held.filter((item) => new URLSearchParams(item.query).get("origin") === "quick_assess");
  return own.length ? own : held;
}"""

#: Lets go the held reads at `indexes` (into TARGETS_JS's list; the others when `others`), then waits two frames
#: so the page has drawn what they said.
RELEASE_JS = """async ({ indexes, others, body }) => {
  const held = window.__heldLists || [];
  const targets = (%s)();
  const chosen = others ? held.filter((item) => !targets.includes(item)) : indexes.map((index) => targets[index]);
  await Promise.all(chosen.map((item) => item.release(body === null ? undefined : body)));
  await new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
}""" % TARGETS_JS


def seed(ui) -> None:
    """The three synthetic on-demand assessments (the same texts each time: a second POST re-assesses the same job)."""

    for title, company, resume in SEEDED:
        body: dict = {"job": {"job_text": f"{company} is hiring a {title}." + _REQUIREMENTS, "title": title, "company": company}, "origin": "quick_assess"}
        if resume:
            body["resume"] = {"resume_text": resume}
        ui.server_json("/api/assess", body, timeout=180)


def count_line(ui) -> str:
    return (ui.page.locator(COUNT).first.text_content() or "").strip()


def assert_full_list(ui) -> None:
    """The count says N of N, N is the number of cards drawn, and every seeded card is one of them."""

    ui.page.locator(COUNT).first.wait_for()
    assert ui.page.locator(LOADING).count() == 0 and ui.page.locator(ERROR).count() == 0
    match = re.match(r"(\d+) of (\d+) assessments", count_line(ui))
    assert match and match.group(1) == match.group(2), count_line(ui)
    cards = ui.page.locator(f"{GRID} > *")
    assert int(match.group(1)) == cards.count() >= len(SEEDED), (count_line(ui), cards.count())
    shown = " ".join(cards.all_text_contents())
    assert all(title in shown for title in TITLES), shown


def held(ui) -> int:
    return ui.page.evaluate(f"() => ({TARGETS_JS})().length")


def wait_held_more_than(ui, count: int) -> int:
    ui.page.wait_for_function(f"n => ({TARGETS_JS})().length > n", arg=count)
    return held(ui)


def release(ui, indexes: list[int] | None = None, *, others: bool = False, body: str | None = None) -> None:
    ui.page.evaluate(RELEASE_JS, {"indexes": indexes or [], "others": others, "body": body})


def test_the_page_says_loading_and_shows_no_count_until_the_profiles_list_lands(ui) -> None:
    seed(ui)
    ui.page.add_init_script(HOLD_JS)
    ui.goto("/#/assessments")
    wait_held_more_than(ui, 0)
    ui.page.locator(LOADING).wait_for(timeout=FAULT_WAIT_MS)
    assert ui.page.locator(LOADING).is_visible()
    assert ui.page.locator(COUNT).count() == 0, f"a count while the list is loading: {count_line(ui)!r}"
    assert ui.page.locator(ERROR).count() == 0

    release(ui, others=True)
    release(ui, list(range(held(ui))))
    assert_full_list(ui)
    ui.assert_clean()


@pytest.mark.parametrize("fault", ["aborted", "status-500", "not-json"])
def test_a_failed_read_says_so_with_a_retry_and_retry_shows_every_card(ui, fault: str) -> None:
    seed(ui)
    failing = {"on": True}

    def profile_list(route) -> None:
        query = parse_qs(urlsplit(route.request.url).query)
        if not failing["on"] or query.get("profile_id") == ["ephemeral"]:
            route.continue_()
        elif fault == "aborted":
            route.abort("aborted")
        elif fault == "status-500":
            route.fulfill(status=500, content_type="application/json", body='{"error": {"code": "internal", "message": "synthetic"}}')
        else:
            route.fulfill(status=200, content_type="text/html", body="<html>not the list</html>")

    ui.page.route("**/api/assessments?*", profile_list)
    ui.goto("/#/assessments")
    ui.page.locator(ERROR).wait_for(timeout=FAULT_WAIT_MS)
    ui.settle()
    assert "could not be loaded" in (ui.page.locator(ERROR).text_content() or ""), ui.page.locator(ERROR).text_content()
    assert ui.page.locator(RETRY).is_visible()
    assert ui.page.locator(COUNT).count() == 0, f"a count after a failed read: {count_line(ui)!r}"
    assert ui.page.locator(LOADING).count() == 0

    failing["on"] = False
    ui.page.locator(RETRY).click()
    assert_full_list(ui)
    ui.page.unroute_all()
    # The faults this test made, and only those, are expected problems of the page.
    ui.network.http_errors[:] = [line for line in ui.network.http_errors if line != "HTTP 500 GET /api/assessments"]
    ui.network.console_errors[:] = [line for line in ui.network.console_errors if "Failed to load resource" not in line]
    ui.assert_clean()


def test_an_older_answer_that_lands_last_does_not_replace_the_newer(ui) -> None:
    seed(ui)
    ui.page.add_init_script(HOLD_JS)
    ui.goto("/#/assessments")
    first = wait_held_more_than(ui, 0)
    # Two more reads, each a later one: the Jobs route and back (the view re-reads the store on each of its routes).
    ui.page.evaluate("() => { location.hash = '#/jobs'; }")
    second = wait_held_more_than(ui, first)
    ui.page.evaluate("() => { location.hash = '#/assessments'; }")
    newest = wait_held_more_than(ui, second) - 1

    release(ui, others=True)
    release(ui, [newest])
    assert_full_list(ui)
    full = count_line(ui)

    # Every older read now answers, last, with an empty list: the page keeps what the newest said.
    release(ui, list(range(newest)), body='{"items": []}')
    ui.settle()
    assert_full_list(ui)
    assert count_line(ui) == full
    ui.assert_clean()


def test_the_assessments_list_is_asked_for_its_own_origin_and_the_other_reads_are_not(ui) -> None:
    seed(ui)
    asked: list[dict[str, list[str]]] = []
    ui.page.on("request", lambda request: urlsplit(request.url).path == "/api/assessments" and asked.append(parse_qs(urlsplit(request.url).query)))
    ui.goto("/#/assessments")
    assert_full_list(ui)
    ui.settle()
    profile = [query for query in asked if query.get("profile_id") != ["ephemeral"]]
    pasted = [query for query in asked if query.get("profile_id") == ["ephemeral"]]
    assert any(query.get("origin") == ["quick_assess"] for query in profile), asked
    assert any("origin" not in query for query in profile), f"the Jobs view's read of the whole list: {asked}"
    assert pasted and all("origin" not in query for query in pasted), asked
    ui.assert_clean()


def test_a_first_load_on_a_route_the_page_does_not_own_still_reads_the_list_for_the_top_bar_badge(ui) -> None:
    seed(ui)
    asked: list[dict[str, list[str]]] = []
    ui.page.on("request", lambda request: urlsplit(request.url).path == "/api/assessments" and asked.append(parse_qs(urlsplit(request.url).query)))
    ui.goto("/#/settings")
    ui.settle()
    own = [query for query in asked if query.get("profile_id") != ["ephemeral"] and query.get("origin") == ["quick_assess"]]
    assert len(own) == 1, f"the badge's read on Settings (0.4.0 made it; one read, not two): {asked}"
    ui.assert_clean()


def test_a_re_read_of_a_list_already_read_in_full_keeps_the_cards_in_view(ui) -> None:
    seed(ui)
    ui.goto("/#/assessments")
    assert_full_list(ui)
    full = count_line(ui)

    ui.page.evaluate(HOLD_JS)
    ui.page.evaluate("() => { location.hash = '#/jobs'; }")
    first = wait_held_more_than(ui, 0)
    ui.page.evaluate("() => { location.hash = '#/assessments'; }")
    wait_held_more_than(ui, first)
    ui.settle()
    assert ui.page.locator(LOADING).count() == 0, "the cards were hidden behind Loading during a re-read"
    assert count_line(ui) == full

    release(ui, others=True)
    release(ui, list(range(held(ui))))
    assert_full_list(ui)
    assert count_line(ui) == full
    ui.assert_clean()
