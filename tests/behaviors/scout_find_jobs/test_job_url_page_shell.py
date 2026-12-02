"""0.4.1 (gigai-d2c.1): a job URL whose visible text is only the page shell is never assessed as the posting.

Avalara's careers page (Jibe/iCIMS, rendered by JavaScript) answers a plain
GET with 651 KB of HTML whose visible text is 433 characters: the page title,
a language picker, footer links and a cookie-consent notice. The posting is in
the page's schema.org ``JobPosting`` (``<script type="application/ld+json">``,
an 8,859-character description once read). Two things let the shell through:
the JSON-LD fallback ran only below ``MIN_POSTING_TEXT_CHARS`` (433 >= 400),
and the ld+json reader lost the block behind a ``<!-- ... <script> -->``
comment in the page head. The shell was assessed and stored as a match on one
placeholder row, "No stated requirements".

The rule (``job_input._is_page_shell`` / ``_carries_posting``): a page is a
shell when its lines of four or more words that are not a cookie notice come to
under ``MIN_POSTING_TEXT_CHARS``. A shell is read from its ``JobPosting``, or
fails ``job_text_unavailable`` when it has none; a page with a ``JobPosting``
at least twice its visible text, half of whose distinct words the visible text
lacks, is read from the ``JobPosting`` too. A page that shows the posting stays
on the visible-text path.

``tests/fixtures/scout/avalara_jibe_shell.html`` is the public page
``https://careers.avalara.com/careers-home/jobs/17788`` as fetched on
2026-12-01, trimmed: inline scripts, styles and svg removed (the first inline
script kept as a one-line stub), HTML comments removed except the one that
names a ``<script>`` tag, two verification ``<meta>`` tags dropped. The
``<head>`` essentials, the ld+json block (whole) and every visible element are
as served; its visible text equals the real page's. Every request goes through
``httpx.MockTransport``; no model is called.
"""

from __future__ import annotations

import json
from pathlib import Path
import re

import httpx
import pytest

from gigai.scout import quick_assess
from gigai.scout.find_jobs import job_input
from gigai.scout.find_jobs.assess_contracts import AssessJobInput, AssessRequest
from gigai.scout.find_jobs.contracts import FindJobsContractError
from gigai.scout.find_jobs.job_input import MIN_POSTING_TEXT_CHARS, resolve_job
from gigai.scout.quick_assess import QuickAssessError, list_quick_assessments, run_quick_assessment

_URL = "https://careers.avalara.com/careers-home/jobs/17788"
_FIXTURE = (Path(__file__).parents[2] / "fixtures" / "scout" / "avalara_jibe_shell.html").read_text(encoding="utf-8")
_LD_BLOCK = re.compile(r'<script\s+type="application/ld\+json">.*?</script>', re.DOTALL)
_TITLE = "Staff Machine Learning Engineer"
_PAGE_TITLE = "Staff Machine Learning Engineer in United States | Avalara"
_COOKIE_NOTICE = (
    "Cookies are used on this site to assist in continually improving the candidate experience and all the "
    "interaction data we store of our visitors is anonymous. Learn more about your rights on our Privacy Policy page."
)
_LABELS = (
    "North America (English)", "Brasil (Português)", "English (India)", "Terms", "Privacy Policy", "Cookies",
    "Ethics & Compliance", "Careers", "What we do", "Life at Avalara", "Where we are", "View jobs",
)
_TODAYS_MESSAGE = (
    "the page at this URL carries no posting text (a script-only page, or a posting that is no longer listed); "
    "pass --job-text with the posting text instead"
)
_NO_STATED = "No stated requirements"


class _Site:
    """A recording MockTransport serving ONE page for every GET."""

    def __init__(self, page: str) -> None:
        self.page = page
        self.requests: list[str] = []

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self), follow_redirects=True, max_redirects=5)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(f"{request.method} {request.url.host}{request.url.path}")
        return httpx.Response(200, text=self.page, headers={"content-type": "text/html; charset=utf-8"}, request=request)


def _resolve(page: str):
    site = _Site(page)
    with site.client() as client:
        resolved = resolve_job(AssessJobInput(job_url=_URL), client=client)
    assert site.requests == ["GET careers.avalara.com/careers-home/jobs/17788"]  # the one page fetch, nothing else
    return resolved


def _unavailable(page: str) -> FindJobsContractError:
    site = _Site(page)
    with site.client() as client, pytest.raises(FindJobsContractError) as excinfo:
        resolve_job(AssessJobInput(job_url=_URL), client=client)
    assert site.requests == ["GET careers.avalara.com/careers-home/jobs/17788"]
    return excinfo.value


def _without_jsonld(page: str) -> str:
    stripped, count = _LD_BLOCK.subn("", page)
    assert count == 1
    return stripped


def _visible(page: str) -> str:
    return job_input._posting_text(page)


def _description_html() -> str:
    block = _LD_BLOCK.search(_FIXTURE)
    assert block is not None
    body = block.group(0)
    return json.loads(body[body.index(">") + 1 : -len("</script>")])["description"]


def _shell_page(chars: int, *, jsonld: bool = True, prose: str = "") -> str:
    """An Avalara-shaped page whose visible text is exactly ``chars`` long: the title, footer labels, ``prose``,
    the copyright line and the cookie notice, padded with more footer labels."""

    block = _LD_BLOCK.search(_FIXTURE)
    assert block is not None
    head = f"<title>{_PAGE_TITLE}</title>" + (block.group(0) if jsonld else "")

    def build(labels: list[str]) -> str:
        items = "".join(f'<li><a href="/x">{label}</a></li>' for label in labels)
        return (
            f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">{head}</head><body>'
            f'<div class="footer"><ul>{items}</ul>{prose}<p>© Avalara, Inc. 2026</p></div>'
            f'<div class="cookie-consent"><p>{_COOKIE_NOTICE}</p><a role="button">Okay</a></div></body></html>'
        )

    labels: list[str] = []
    while len(_visible(build(labels))) < chars - 30:
        labels.append(_LABELS[len(labels) % len(_LABELS)])
    gap = chars - len(_visible(build(labels)))
    assert gap > 1, (chars, gap)
    labels.append("x" * (gap - 1))  # one more line: a newline and the label
    page = build(labels)
    assert len(_visible(page)) == chars, (chars, len(_visible(page)))
    return page


# --- (i) the Avalara page: read from its JobPosting -------------------------------------------------------


def test_the_avalara_shell_is_read_from_its_jobposting() -> None:
    assert len(_visible(_FIXTURE)) == 433 and MIN_POSTING_TEXT_CHARS == 400  # the case 0.3.6 assessed as the posting

    resolved = _resolve(_FIXTURE)

    assert resolved.fetch_kind == "jsonld"
    assert (resolved.title, resolved.company) == (_TITLE, "Avalara")
    assert "Avalara Avi Agent" in resolved.text and "Cookies are used on this site" not in resolved.text
    assert len(resolved.text) > 8_000


def test_ld_json_after_a_comment_naming_a_script_tag_is_read() -> None:
    """The second cause: a ``<script>`` inside an HTML comment is not a script whose close swallows the next block."""

    page = (
        f"<html><head><title>{_PAGE_TITLE}</title><script>var a = 1;</script>"
        "<!-- To be overridden in client assets with the google tag manager <script> -->"
        f"{_LD_BLOCK.search(_FIXTURE).group(0)}</head><body><div id=\"app\"></div></body></html>"  # type: ignore[union-attr]
    )
    resolved = _resolve(page)
    assert resolved.fetch_kind == "jsonld" and resolved.title == _TITLE


def test_assess_of_the_avalara_url_gets_real_rows_never_the_placeholder(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.behaviors.scout_find_jobs.test_quick_assess import _RESUME, _config_with_ollama, _install
    from tests.support.scout_profile_fixtures import build_gig_with_resume

    rows = [
        {"requirement": "Production machine learning systems", "class": "hard", "status": "met", "resume_evidence": ["six years"]},
        {"requirement": "Agentic AI frameworks", "class": "hard", "status": "met", "resume_evidence": ["Python services"]},
        {"requirement": "Python", "class": "hard", "status": "met", "resume_evidence": ["Python services"]},
    ]
    answer = json.dumps({"verdict": "matched_above_threshold", "matrix": rows, "suggestions": [], "questions": [], "not_a_match_reason": None})
    monkeypatch.delenv("JEV_API_KEY", raising=False)
    fx = build_gig_with_resume(tmp_path, resume_text=_RESUME)
    binding, _asked = _install(monkeypatch, [answer])
    site = _Site(_FIXTURE)
    monkeypatch.setattr(quick_assess, "job_fetch_client", site.client)

    response = run_quick_assessment(
        AssessRequest(job=AssessJobInput(job_url=_URL)), home_root=fx.home_root, target=fx.target, config=_config_with_ollama(fx.home_root),
    )

    assert site.requests == ["GET careers.avalara.com/careers-home/jobs/17788"]
    assert response.job.fetch_kind == "jsonld" and response.job.title == _TITLE and response.job.company == "Avalara"
    assert len(binding.port.prompts) == 1
    assert "Avalara Avi Agent" in binding.port.prompts[0] and "Cookies are used on this site" not in binding.port.prompts[0]
    requirements = [row.requirement for row in response.result.matrix]
    assert requirements == [row["requirement"] for row in rows] and _NO_STATED not in requirements


# --- (ii) the same shell without its JobPosting: today's paste-the-text error -------------------------------


def test_the_shell_without_its_jobposting_is_job_text_unavailable() -> None:
    error = _unavailable(_without_jsonld(_FIXTURE))
    assert error.code == "job_text_unavailable" and str(error) == _TODAYS_MESSAGE


def test_assess_of_the_shell_without_a_jobposting_stores_nothing_and_calls_no_model(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.behaviors.scout_find_jobs.test_quick_assess import _NO_STATED as NO_STATED_ANSWER
    from tests.behaviors.scout_find_jobs.test_quick_assess import _RESUME, _config_with_ollama, _install
    from tests.support.scout_profile_fixtures import build_gig_with_resume

    monkeypatch.delenv("JEV_API_KEY", raising=False)
    fx = build_gig_with_resume(tmp_path, resume_text=_RESUME)
    binding, _asked = _install(monkeypatch, [NO_STATED_ANSWER])  # what the model answered on the shell in 0.3.6
    monkeypatch.setattr(quick_assess, "job_fetch_client", _Site(_without_jsonld(_FIXTURE)).client)

    with pytest.raises(QuickAssessError) as excinfo:
        run_quick_assessment(
            AssessRequest(job=AssessJobInput(job_url=_URL)), home_root=fx.home_root, target=fx.target, config=_config_with_ollama(fx.home_root),
        )

    assert excinfo.value.code == "job_text_unavailable" and str(excinfo.value) == _TODAYS_MESSAGE
    assert binding.port.prompts == []
    assert list_quick_assessments(fx.home_root, fx.target) == ()


# --- (iii) a page that shows the posting: the visible-text path, unchanged ------------------------------------


def test_a_page_showing_the_posting_beside_its_jobposting_stays_generic() -> None:
    block = _LD_BLOCK.search(_FIXTURE).group(0)  # type: ignore[union-attr]
    page = (
        f'<!DOCTYPE html><html><head><title>{_PAGE_TITLE}</title>{block}</head><body>'
        f"<main><h1>{_TITLE}</h1>{_description_html()}</main>"
        f'<div class="cookie-consent"><p>{_COOKIE_NOTICE}</p></div></body></html>'
    )
    resolved = _resolve(page)
    assert resolved.fetch_kind == "generic"
    assert (resolved.title, resolved.company, resolved.location) == (_PAGE_TITLE, "", "")
    assert "Avalara Avi Agent" in resolved.text


# --- (iv) the boundary: the visible text's length alone decides nothing past 400 -------------------------------


@pytest.mark.parametrize("chars", [399, 401, 435, 1200])
def test_a_shell_of_any_length_is_read_from_its_jobposting(chars: int) -> None:
    resolved = _resolve(_shell_page(chars))
    assert resolved.fetch_kind == "jsonld" and resolved.title == _TITLE


@pytest.mark.parametrize("chars", [399, 401, 435, 1200])
def test_a_shell_of_any_length_without_a_jobposting_is_job_text_unavailable(chars: int) -> None:
    error = _unavailable(_shell_page(chars, jsonld=False))
    assert error.code == "job_text_unavailable" and str(error) == _TODAYS_MESSAGE


_COMPANY_PROSE = (
    "<p>Avalara makes tax compliance simple for businesses of every size, across sales tax, VAT and excise.</p>"
    "<p>We are proud to be an equal opportunity employer and we celebrate the many backgrounds of our people.</p>"
    "<p>Our offices in North America, Brazil, India and Europe welcome visitors from Monday to Friday.</p>"
    "<p>Follow our engineering blog to read how our teams build reliable services for millions of transactions.</p>"
    "<p>Join our talent community to hear about new roles, events and stories from people who work here.</p>"
)


def test_a_shell_with_prose_chrome_is_read_from_a_jobposting_it_does_not_carry() -> None:
    """Footer prose of 400+ characters is posting-shaped text; the ``JobPosting`` twice as long whose words the page
    lacks is still the posting."""

    page = _shell_page(1200, prose=_COMPANY_PROSE)
    resolved = _resolve(page)
    assert resolved.fetch_kind == "jsonld" and resolved.title == _TITLE


def test_prose_chrome_without_a_jobposting_is_the_visible_text_path() -> None:
    """The rule's stated limit: with no ``JobPosting`` to compare, 400+ characters of sentences are read as the page's
    posting (BLOCK1's ``has_posting_body`` and the requirement guards in ``quick_assess`` decide from there)."""

    resolved = _resolve(_shell_page(1200, jsonld=False, prose=_COMPANY_PROSE))
    assert resolved.fetch_kind == "generic" and resolved.title == _PAGE_TITLE


def test_a_posting_in_a_script_written_without_spaces_is_still_a_posting() -> None:
    """Japanese lines hold no spaces, so a word count alone would call a real 564-character posting a shell."""

    line = "私たちはデータ基盤を設計し運用する機械学習エンジニアを募集しています。" * 2
    page = (
        "<!DOCTYPE html><html><head><title>求人</title></head><body><main><h1>機械学習エンジニア</h1>"
        + "".join(f"<p>{line}</p>" for _ in range(8))
        + "</main></body></html>"
    )
    resolved = _resolve(page)
    assert resolved.fetch_kind == "generic"
    assert "機械学習エンジニア" in resolved.text
