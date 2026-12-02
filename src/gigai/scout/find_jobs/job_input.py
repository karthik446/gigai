"""Resolve a quick-assessment job input (URL or pasted text) to its text (P4).

One public URL is fetched once and stripped to plain text.  Order, per the
v0.1.9 plan (§P4, operator answer 6):

1. ``job_text`` given: no network; identity is ``text:<sha256 digest>``.
2. Greenhouse URL with a numeric job id: the public single-job endpoint
   ``boards-api.greenhouse.io/v1/boards/{token}/jobs/{id}?content=true``
   (proven live by S29 r1's fetch, 15/15).
3. Otherwise GET the page itself (redirects followed, 2 MiB body cap) and
   run ``html_to_text`` on it. 0110-10-04: the site's own navigation is not
   the posting (``_posting_markup``: ``<nav>``, the page header and footer,
   ``<aside>``, a "Skip to main content" link are left out, and a ``<main>``
   that carries the posting is read alone).
4. If the URL is on an ATS host and the page is a shell (``_is_page_shell``) -- a
   JavaScript shell -- list the board through the existing
   ``ATSBoardClients`` and match the row by normalized URL (or, for
   Greenhouse, by job id).  Lever/Ashby always take this path when their
   pages are shells; there is no known single-job JSON for them (S30 Q1).
   0.1.11.4 S3: that page fetch is told whose URL it has (``trust``). A URL the
   user typed or an agent passed (``TRUST_USER``, the default) is fetched as
   it always was: a local-network page is the user's own to ask for. A URL
   the posting store holds (``TRUST_STORED``, set by ``job_source`` alone) is
   a board's text, written by strangers: ``_read_capped_stored`` asks it
   only over ``https`` at a public address, and vets every redirect hop the
   same way (``outbound_guard``). A stored address that is refused is a
   posting with no text here (``job_text_unavailable``), never a request.
5. 0.3.4: a page that is still a shell after that (a script-only page on
   any host, no board row for it) is
   read for a schema.org ``JobPosting`` the page carries for search engines:
   every ``<script type="application/ld+json">`` block, and the Next.js
   Flight chunks (``self.__next_f.push``) a React page ships the same
   object in before its script builds the tag.  The posting's
   ``description`` goes through ``html_to_text`` like a board's; title,
   company and location come from the object (``_jsonld_job``).  No second
   request: only the page already fetched.  ``fetch_kind`` is ``jsonld``.
   0.4.1 (gigai-d2c.1): "a shell" is decided on content, not on the bare
   length (Avalara's Jibe page: 433 characters of title, language picker,
   footer links and cookie notice beside an 8,859-character ``JobPosting``).
   The visible text's posting content is its lines of
   ``_CONTENT_LINE_WORDS`` or more words (or ``_CONTENT_LINE_SPACELESS_CHARS`` characters of a script written without spaces) that do not name cookies; a page is a
   shell when that comes to under ``MIN_POSTING_TEXT_CHARS``.  A page that is
   not a shell is still read from its ``JobPosting`` when the visible text
   does not show it (``_carries_posting``: the object's text is at least
   ``_JSONLD_LENGTH_FACTOR`` times the visible text and the visible text holds
   under ``_CARRIED_WORD_SHARE`` of its distinct words): footer prose (a
   company blurb, an equal-opportunity line) is no posting either.  Limits:
   a real posting whose sentence lines come to under 400 characters (bare
   short bullets) is a shell; with no ``JobPosting`` to compare, a page with
   400+ characters of non-cookie sentences is read as its posting
   (``quick_assess``'s BLOCK1 body check decides from there).
6. A shell with no ``JobPosting`` in it fails
   ``job_text_unavailable`` (the caller is told to pass ``--job-text``); a
   network/HTTP failure with nothing to fall back on fails ``job_fetch_failed``.  Messages are redacted like
   ``ATSBoardClientError``: host, provider, status -- never a body or query.

Reused, never re-derived: ``normalize_url``/``parse_board_url``
(``contracts.py``), ``job_id_from_url`` (``market_acquisition.py``),
``html_to_text``/``ATSBoardClients`` (``ats_board_clients.py``).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import html as _html_entities
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from typing import TYPE_CHECKING
from urllib.parse import parse_qsl, urljoin, urlsplit

from gigai_core.canonical import digest_imported_bytes
from .assess_contracts import AssessJobInput, ResolvedJob, text_identity
from .ats_board_clients import MATCH_ANY_TITLE_ROLE, ATSBoardClientError, ATSBoardClients, html_to_text
from .contracts import (
    FindJobsConfig,
    FindJobsContractError,
    PostingRow,
    SourceToggles,
    normalize_url,
    parse_board_url,
    split_workday_token,
)
from .company_index import CompanyIndex
from .market_acquisition import job_id_from_url
from .outbound_guard import pinned_stream, safe_path_segment, safe_public_target

if TYPE_CHECKING:  # pragma: no cover - imported only by static type checkers
    from collections.abc import Iterator

    import httpx


#: Hard cap on a fetched page body; anything past it is dropped, not read.
MAX_BODY_BYTES = 2 * 1024 * 1024

#: A fetched page whose posting content (``_is_page_shell``) is shorter than this carries no posting (an ATS
#: JavaScript shell renders ~200 chars of script and nothing else, a Jibe page a cookie notice and a footer; a real
#: posting is never this short).  Pasted text is never held to this.
MIN_POSTING_TEXT_CHARS = 400

#: 0.4.1 (gigai-d2c.1): a line of the visible text is posting content when it has this many words (tokens with a
#: letter) and does not name cookies; menu labels, buttons, language pickers and "© Example, Inc. 2026" are shorter.
_CONTENT_LINE_WORDS = 4
#: Japanese, Chinese, Korean and Thai write no spaces between words: a line of this many such characters is posting
#: content too (a menu label of one to four characters is not).
_CONTENT_LINE_SPACELESS_CHARS = 12
_SPACELESS_SCRIPT = re.compile("[\u0e00-\u0e7f\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")
_COOKIE_NOTICE = re.compile(r"\bcookies?\b", re.IGNORECASE)
#: A ``JobPosting`` whose text is at least this many times the visible text, and of whose distinct words (4+ letters)
#: the visible text holds under this share, is a posting the page does not show (``_carries_posting``).
_JSONLD_LENGTH_FACTOR = 2
_CARRIED_WORD_SHARE = 0.5
_DISTINCT_WORD = re.compile(r"[^\W\d_]{4,}")

_MAX_REDIRECTS = 5

#: Whose URL the page fetch has (0.1.11.4 S3). ``user``: typed by the user or passed by an agent, fetched as given.
#: ``stored``: a posting's URL as the posting store holds it (a board's text), asked only at a public ``https`` address.
TRUST_USER = "user"
TRUST_STORED = "stored"
_NOT_PUBLIC = "not_public"  # ``_FetchFailure.code``: the stored URL, or a redirect of it, was refused and not requested
_GREENHOUSE_JOB_URL = "https://boards-api.greenhouse.io/v1/boards/{token}/jobs/{job_id}?content=true"
_TITLE_TAG = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
# ``job_id_from_url`` is a dedupe heuristic that only trusts 4+ digit path
# segments; a Greenhouse board URL's own ``/<token>/jobs/<id>`` shape is
# unambiguous, so any numeric id there is accepted for the single-job call.
_GREENHOUSE_PATH_JOB_ID = re.compile(r"/jobs/(\d+)/?\Z")

# ``matches_roles`` fails closed on an empty role list, and a board lister
# drops every row whose title matches no role.  When we match a board row by
# URL we do not know the title yet, so the permissive config lists the
# match-any-title role (title matching is whole-word, so single letters no
# longer work as a wildcard).
_WILDCARD_ROLES: tuple[str, ...] = (MATCH_ANY_TITLE_ROLE,)
_PERMISSIVE_CONFIG = FindJobsConfig(
    roles=_WILDCARD_ROLES,
    merged_queries=_WILDCARD_ROLES,
    location=None,
    remote=True,
    published_after=None,
    sources=SourceToggles(exa=False, ats=True, hiringcafe=False),
)


class _FetchFailure(Exception):
    """A redacted single-request failure (host + status/network, no body)."""

    def __init__(self, code: str, host: str, detail: str, status: int | None = None) -> None:
        super().__init__(f"{host}: {detail}")
        self.code = code
        self.host = host
        self.status = status


@dataclass(frozen=True)
class _Page:
    title: str
    text: str
    html: str = ""


def job_fetch_client() -> "httpx.Client":
    """An ``httpx.Client`` suitable for ``resolve_job``.

    Same timeout/no-proxy posture as ``bindings._http_client`` and the same
    ``GIGAI_SCOUT_FIND_JOBS_TEST_HTTP`` fixture transport, but following up
    to five redirects (career pages redirect freely; board listers never
    need to).  The caller owns the client's lifetime.
    """

    import httpx

    from .bindings import _TIMEOUT, _test_http_enabled, _test_provider_handler
    from .board_headers import board_headers
    from .robots_guard import install, shared_guard

    transport = httpx.MockTransport(_test_provider_handler) if _test_http_enabled() else None
    client = httpx.Client(
        timeout=_TIMEOUT,
        transport=transport,
        follow_redirects=True,
        max_redirects=_MAX_REDIRECTS,
        trust_env=False,
        headers=board_headers(),
    )
    # 0.1.11.8: a request to a board's own host asks that host's robots.txt first (never a company's careers page).
    return install(client, shared_guard(None))


def resolve_job(
    job: AssessJobInput, *, client: "httpx.Client", home_root: Path | None = None, trust: str = TRUST_USER
) -> ResolvedJob:
    """Resolve ``job`` to its plain text and identity; see the module docstring.

    Raises ``FindJobsContractError`` with code ``job_text_unavailable`` (the
    URL was reached but carries no posting text), ``job_fetch_failed`` (every
    fetch attempt failed), or ``normalize_url``'s own ``invalid_value`` for a
    malformed URL.

    uat-bug-029: a company careers URL that carries ``gh_jid`` (a Greenhouse
    board embedded in the company's own site) is resolved to that board's job
    API, never scraped; see ``_embedded_greenhouse_token``.  ``home_root``
    is where the company index is read from; without it only an explicit
    ``for=<token>`` on the URL identifies the board.

    0.1.11.4 S3: ``trust`` is ``TRUST_STORED`` only when the URL is one the
    posting store holds (``job_source``). The page is then asked only at a
    public ``https`` address, every redirect hop included; a stored address
    that is refused fails ``job_text_unavailable`` (the posting has no text
    here) and nothing is requested.
    """

    if trust not in (TRUST_USER, TRUST_STORED):
        raise ValueError("trust must be TRUST_USER or TRUST_STORED")
    if job.job_text is not None:
        return _pasted(job.job_text)
    assert job.job_url is not None  # AssessJobInput guarantees exactly one
    url = job.job_url
    normalized = normalize_url(url)
    board = parse_board_url(url)
    job_id = job_id_from_url(url)
    if job_id is None and board is not None and board[0] == "greenhouse":
        job_id = _greenhouse_path_job_id(url)
    failures: list[str] = []
    refused = False  # S3: the stored URL (or a redirect of it) is not a public https address; it was not requested

    page: _Page | None = None
    page_fetched = False
    if board is None and _has_gh_jid(url):
        token = _embedded_greenhouse_token(url, home_root)
        if token is None:
            # BLOCK1: the company's own page names the board it embeds (the one fetch is kept for the page path below).
            page_fetched = True
            try:
                page = _fetch_page(client, url, trust=trust)
            except _FetchFailure as exc:
                failures.append(f"page fetch ({exc})")
                refused = exc.code == _NOT_PUBLIC
            else:
                token = embedded_greenhouse_token_in_page(page.html)
        if token is not None:
            try:
                return _greenhouse_single_job(client, token, _gh_jid(url), source_url=url, normalized_url=normalized)
            except _FetchFailure as exc:
                # Never fall back to the careers page: it is the page whose
                # scrape produced the junk text this branch exists to avoid.
                raise FindJobsContractError(
                    "job_fetch_failed",
                    f"fetching the job failed: greenhouse single-job endpoint ({exc}); pass --job-text with the posting text instead",
                ) from None

    if board is not None and board[0] == "greenhouse" and job_id is not None:
        try:
            return _greenhouse_single_job(client, board[1], job_id, source_url=url, normalized_url=normalized)
        except _FetchFailure as exc:
            failures.append(f"greenhouse single-job endpoint ({exc})")

    if not page_fetched:
        try:
            page = _fetch_page(client, url, trust=trust)
        except _FetchFailure as exc:
            failures.append(f"page fetch ({exc})")
            refused = exc.code == _NOT_PUBLIC

    shell = page is None or _is_page_shell(page.text)
    if board is not None and shell:
        provider, token = board
        if provider == "workday":
            # 0.1.11.12 (P6): the pasted URL's own path names the posting: ONE cxs detail GET, never the list's POST loop.
            try:
                return _workday_single_job(client, token, url, source_url=url, normalized_url=normalized)
            except _FetchFailure as exc:
                failures.append(f"{provider} detail ({exc})")
            except ATSBoardClientError as exc:
                failures.append(f"{provider} board ({exc.code})")
        elif _has_detail_endpoint(provider) and _url_posting_id(url) is not None:
            # B1: a two-phase provider's pasted posting URL names its id: one detail request, not a loop over the list.
            try:
                return _detail_single_job(client, provider, token, _url_posting_id(url) or "", source_url=url, normalized_url=normalized)
            except _FetchFailure as exc:
                failures.append(f"{provider} detail ({exc})")
        else:
            try:
                row = _match_board_row(client, provider, token, job_id=job_id, normalized_url=normalized)
            except ATSBoardClientError as exc:
                failures.append(f"{provider} board listing ({exc.code})")
            else:
                if row is not None:
                    return _from_board_row(row, source_url=url, normalized_url=normalized)
                failures.append(f"{provider} board {token!r} has no row for this URL")

    if page is not None:
        # 0.3.4 (rule 5): the page's own ``JobPosting`` object, from the page already in hand; 0.4.1: for a shell, or a
        # page whose visible text does not show it.
        posting = _jsonld_job(page.html)
        if posting is not None and (shell or not _carries_posting(page.text, posting.text)):
            return ResolvedJob(
                job_identity=normalized,
                source_url=url,
                normalized_url=normalized,
                fetch_kind="jsonld",
                title=posting.title or page.title,
                company=posting.company,
                location=posting.location,
                text=posting.text,
                text_sha256=_text_digest(posting.text),
            )
        if not shell:
            return ResolvedJob(
                job_identity=normalized,
                source_url=url,
                normalized_url=normalized,
                fetch_kind="generic",
                title=page.title,
                company="",
                location="",
                text=page.text,
                text_sha256=_text_digest(page.text),
            )
        raise FindJobsContractError(
            "job_text_unavailable",
            "the page at this URL carries no posting text (a script-only page, or a posting that is no longer listed); pass --job-text with the posting text instead",
        )
    if refused:
        raise FindJobsContractError(
            "job_text_unavailable",
            "this posting has no description here: its board gave none, and the address the posting is stored with is not a public "
            "https page, so it was not read; pass --job-text with the posting text instead",
        )
    raise FindJobsContractError(
        "job_fetch_failed",
        "fetching the job failed: " + "; ".join(failures) + "; pass --job-text with the posting text instead",
    )


def _query_of(url: str) -> dict[str, str]:
    try:
        return dict(parse_qsl(urlsplit(url).query))
    except ValueError:
        return {}


def _gh_jid(url: str) -> str:
    return _query_of(url).get("gh_jid", "")


def _has_gh_jid(url: str) -> bool:
    return _gh_jid(url).isdigit()


def _alnum(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.lower())


def _embedded_greenhouse_token(url: str, home_root: Path | None) -> str | None:
    """The Greenhouse board token behind a company-site ``gh_jid`` URL.

    1. ``?for=<token>`` on the URL (Greenhouse's own embed parameter), else
    2. the company index: a greenhouse company whose slug equals a label of
       the URL's host (``www.nexhealth.com`` -> ``nexhealth``) AND whose
       index lists a live posting with this job id.  Both must hold, so a
       lookalike slug can never claim another company's posting.

    Only filenames are listed to pick candidates (the index can hold
    thousands of companies); a company whose slug is unrelated to its site's
    domain is not found and the caller falls back to the page fetch.
    """

    token = _query_of(url).get("for")
    if token:
        return token
    if home_root is None:
        return None
    host = _host_of(url)
    labels = {_alnum(label) for label in host.split(".") if label}
    labels.discard("")
    index = CompanyIndex.for_home(home_root)
    job_id = _gh_jid(url)
    for ats, slug in index.keys():
        if ats != "greenhouse" or _alnum(slug) not in labels:
            continue
        entry = index.read(ats, slug)
        posting = None if entry is None else entry.postings.get(job_id)
        if posting is not None and not posting.removed:
            return slug
    return None


#: A Greenhouse embed names its board: ``.../embed/job_board/js?for=<token>`` (also ``job_app``), or a link
#: ``boards.greenhouse.io/<token>/jobs/<id>``. Read from the page's own markup, never from a company's name.
_GH_EMBED_FOR = re.compile(r"greenhouse\.io/embed/[A-Za-z_/]+\?(?:[^\"'\s<>]*?[&?])?for=([A-Za-z0-9_-]+)", re.IGNORECASE)
_GH_BOARD_LINK = re.compile(r"(?:job-)?boards\.greenhouse\.io/(?!embed/)([A-Za-z0-9_-]+)/jobs/", re.IGNORECASE)


def embedded_greenhouse_token_in_page(html: str) -> str | None:
    """The Greenhouse board token a company page embeds (its embed script's ``for=<token>``), or ``None``."""

    markup = _html_entities.unescape(html)
    for pattern in (_GH_EMBED_FOR, _GH_BOARD_LINK):
        found = pattern.search(markup)
        if found is not None:
            return found.group(1)
    return None


def _pasted(text: str) -> ResolvedJob:
    stripped = text.strip()
    if not stripped:
        raise FindJobsContractError("job_text_unavailable", "job_text is empty; pass --job-text with the posting text")
    digest = _text_digest(stripped)
    return ResolvedJob(
        job_identity=text_identity(digest),
        source_url=None,
        normalized_url=None,
        fetch_kind="pasted",
        title="",
        company="",
        location="",
        text=stripped,
        text_sha256=digest,
    )


def _greenhouse_path_job_id(url: str) -> str | None:
    import httpx

    match = _GREENHOUSE_PATH_JOB_ID.search(httpx.URL(url).path)
    return None if match is None else match.group(1)


def _text_digest(text: str) -> str:
    return digest_imported_bytes(text.encode("utf-8"))


def _host_of(url: str) -> str:
    import httpx

    try:
        return httpx.URL(url).host or "<unknown host>"
    except Exception:  # pragma: no cover - normalize_url already validated the URL
        return "<unknown host>"


def _capped_body(response: "httpx.Response") -> bytes:
    chunks: list[bytes] = []
    received = 0
    for chunk in response.iter_bytes():
        room = MAX_BODY_BYTES - received
        if room <= 0:
            break
        piece = chunk[:room]
        chunks.append(piece)
        received += len(piece)
    return b"".join(chunks)


def _read_capped(client: "httpx.Client", url: str) -> tuple[bytes, str | None]:
    """GET ``url`` reading at most ``MAX_BODY_BYTES``; returns (body, charset)."""

    import httpx

    host = _host_of(url)
    try:
        with client.stream("GET", url) as response:
            if response.status_code != 200:
                raise _FetchFailure("http_error", host, f"HTTP {response.status_code}", response.status_code)
            return _capped_body(response), response.charset_encoding
    except httpx.TooManyRedirects:
        raise _FetchFailure("too_many_redirects", host, "too many redirects") from None
    except httpx.HTTPError as exc:
        raise _FetchFailure("network_error", host, f"network error ({type(exc).__name__})") from None


def _read_capped_stored(client: "httpx.Client", url: str) -> tuple[bytes, str | None]:
    """``_read_capped`` for a STORED posting URL (S3): each hop is vetted, then asked at its vetted address.

    A hop is the URL itself, then each redirect's ``Location`` (at most
    ``_MAX_REDIRECTS``, the client's own redirect following is off). Every
    hop goes through ``outbound_guard.safe_public_target``: plain ``https``,
    default port, no login, a name resolved ONCE whose every address is
    public; the connection goes to that address (``pinned_stream``), so no
    second lookup can answer differently. A hop that is refused stops the
    fetch (``_NOT_PUBLIC``): it is not requested, and nothing was read from
    the hops before it (a redirect's body is never read).
    """

    import httpx

    current = url
    host = _host_of(current)
    for _hop in range(_MAX_REDIRECTS + 1):
        host = _host_of(current)
        target = safe_public_target(current)
        if target is None:
            raise _FetchFailure(_NOT_PUBLIC, host, "not a public https address; not requested")
        try:
            with pinned_stream(client, target) as response:
                if response.has_redirect_location:
                    current = _redirect_target(current, response.headers.get("location", ""))
                    continue
                if response.status_code != 200:
                    raise _FetchFailure("http_error", host, f"HTTP {response.status_code}", response.status_code)
                return _capped_body(response), response.charset_encoding
        except httpx.HTTPError as exc:
            raise _FetchFailure("network_error", host, f"network error ({type(exc).__name__})") from None
    raise _FetchFailure("too_many_redirects", host, "too many redirects")


def _redirect_target(current: str, location: str) -> str:
    """Where a redirect from ``current`` points (relative to the posting's URL, never to the vetted address); ``""`` when unreadable."""

    try:
        return urljoin(current, location.strip())
    except ValueError:
        return ""


def _decode(body: bytes, charset: str | None) -> str:
    for encoding in (charset, "utf-8"):
        if not encoding:
            continue
        try:
            return body.decode(encoding, errors="replace")
        except LookupError:
            continue
    return body.decode("utf-8", errors="replace")


def _page_title(html: str) -> str:
    match = _TITLE_TAG.search(html)
    if match is None:
        return ""
    return re.sub(r"\s+", " ", _html_entities.unescape(match.group(1))).strip()


# 0110-10-04: what a generic page carries around its posting.
_NEVER_TEXT_TAGS = frozenset({"script", "style", "noscript", "template", "svg"})
_NAVIGATION_TAGS = frozenset({"nav", "aside"})
#: The PAGE's header and footer; inside ``<main>``/``<article>`` they are the posting's own (its title, its apply line).
_PAGE_CHROME_TAGS = frozenset({"header", "footer"})
_CONTENT_TAGS = frozenset({"main", "article"})
_NAVIGATION_ROLES = frozenset({"navigation", "banner", "contentinfo", "search"})
_VOID_TAGS = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"})
_SKIP_LINK = re.compile(r"\Askip to (?:main )?content\Z", re.IGNORECASE)


class _PostingMarkup(HTMLParser):
    """A fetched page's markup without the site's navigation; ``<main>``'s part of it is kept apart."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.kept: list[str] = []
        self.main: list[str] = []
        self._skipping: str | None = None  # the tag whose subtree is being left out
        self._skip_depth = 0
        self._content_depth = 0
        self._main_depth = 0

    def _emit(self, markup: str) -> None:
        if self._skipping is not None:
            return
        self.kept.append(markup)
        if self._main_depth:
            self.main.append(markup)

    def _is_navigation(self, tag: str, attrs: list[tuple[str, str | None]]) -> bool:
        if tag in _NEVER_TEXT_TAGS or tag in _NAVIGATION_TAGS:
            return True
        if tag in _PAGE_CHROME_TAGS and not self._content_depth:
            return True
        return (dict(attrs).get("role") or "").strip().lower() in _NAVIGATION_ROLES

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._skipping is not None:
            if tag == self._skipping:
                self._skip_depth += 1
            return
        if tag in _VOID_TAGS:
            self._emit(self.get_starttag_text() or "")
            return
        if self._is_navigation(tag, attrs):
            self._skipping, self._skip_depth = tag, 1
            return
        if tag in _CONTENT_TAGS:
            self._content_depth += 1
        if tag == "main" or (dict(attrs).get("role") or "").strip().lower() == "main":
            self._main_depth += 1
        self._emit(self.get_starttag_text() or "")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del tag, attrs
        self._emit(self.get_starttag_text() or "")

    def handle_endtag(self, tag: str) -> None:
        if self._skipping is not None:
            if tag == self._skipping:
                self._skip_depth -= 1
                if self._skip_depth == 0:
                    self._skipping = None
            return
        self._emit(f"</{tag}>")
        if tag in _CONTENT_TAGS:
            self._content_depth = max(0, self._content_depth - 1)
        if tag == "main":
            self._main_depth = max(0, self._main_depth - 1)

    def handle_data(self, data: str) -> None:
        self._emit(data)

    def handle_entityref(self, name: str) -> None:
        self._emit(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self._emit(f"&#{name};")


def _without_skip_link(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not _SKIP_LINK.fullmatch(line.strip()))


def _is_page_shell(text: str) -> bool:
    """True when the visible ``text`` holds no posting (0.4.1, rule 5): its lines of ``_CONTENT_LINE_WORDS`` or more
    words that do not name cookies, whitespace collapsed, come to under ``MIN_POSTING_TEXT_CHARS``.

    A text the bare-length rule kept can still be a shell (Avalara's 433-character page keeps only its title line:
    58 characters); one the bare-length rule refused always is.
    """

    content = []
    for line in text.splitlines():
        words = line.split()
        spaceless = len(_SPACELESS_SCRIPT.findall(line))
        letter_words = sum(1 for word in words if any(char.isalpha() for char in word))
        if (letter_words >= _CONTENT_LINE_WORDS or spaceless >= _CONTENT_LINE_SPACELESS_CHARS) and not _COOKIE_NOTICE.search(line):
            content.append(" ".join(words))
    return len("\n".join(content)) < MIN_POSTING_TEXT_CHARS


def _carries_posting(text: str, posting_text: str) -> bool:
    """False when the visible ``text`` does not show the page's ``JobPosting`` (0.4.1, rule 5): the posting's text is
    at least ``_JSONLD_LENGTH_FACTOR`` times as long and the visible text holds under ``_CARRIED_WORD_SHARE`` of its
    distinct words of 4+ letters (case folded).  A page that renders the posting holds nearly all of them.
    """

    if len(posting_text) < _JSONLD_LENGTH_FACTOR * len(text):
        return True
    words = set(_DISTINCT_WORD.findall(posting_text.lower()))
    shown = words.intersection(_DISTINCT_WORD.findall(text.lower()))
    return len(shown) >= _CARRIED_WORD_SHARE * len(words)


def _posting_text(html: str) -> str:
    """The page's text without the site's navigation boilerplate (0110-10-04).

    ``<main>`` (or ``role="main"``) alone when it carries a posting's worth of
    text; else the page without its navigation, header, footer and asides. A
    page whose markup hides everything that way (an unclosed ``<nav>``) keeps
    the text it always had: boilerplate is removed, a posting never is.
    """

    whole = html_to_text(html)
    parser = _PostingMarkup()
    parser.feed(html)
    parser.close()
    for markup in ("".join(parser.main), "".join(parser.kept)):
        text = _without_skip_link(html_to_text(markup))
        if len(text) >= MIN_POSTING_TEXT_CHARS:
            return text
    return whole


# --- the page's own JobPosting (0.3.4, rule 5) ---------------------------------------------------------

#: ``<script type="application/ld+json">`` blocks read per page (a real page carries one to three; a hostile page's
#: thousands are not all parsed).  Tags are found by forward searches on the page itself (case-insensitive literals,
#: never offsets from a lowercased copy: ``str.lower`` changes length for ``İ``), so the scan is one pass.
_LD_JSON_BLOCKS = 20
_SCRIPT_OPEN = re.compile(r"<script", re.IGNORECASE)
_SCRIPT_CLOSE = re.compile(r"</script", re.IGNORECASE)
_LD_JSON_TYPE = re.compile(r"\btype\s*=\s*[\"']?application/ld\+json", re.IGNORECASE)
# Next.js (React Flight) ships a page's data as JS string chunks; a ``JobPosting`` rendered into an ld+json tag by the
# client's script is in there as text.  Only the string literal is read, never the script.
_FLIGHT_PUSH = 'self.__next_f.push([1,"'
#: ``"@type": "JobPosting"`` or ``"@type": [..., "JobPosting"]`` as Flight text (the list form is bounded so a hostile
#: page cannot make the regex crawl).
_JOBPOSTING_TYPE = re.compile(r'"@type"\s*:\s*(?:"JobPosting"|\[[^\]]{0,200}"JobPosting")')
#: ``@type`` occurrences tried per page, and how many ``{`` before each are tried as the object's start (the type is
#: among the first keys of a schema.org object).  Each ``{`` is decoded at most once per page, and the characters all
#: decodes consume together (a failed decode consumed up to where it failed) are capped at ``_FLIGHT_SCAN_FACTOR``
#: times the Flight text plus ``_FLIGHT_SCAN_SLACK``: a nested chain cannot make every start re-read the whole text.
_FLIGHT_TYPE_MATCHES = 20
_FLIGHT_OBJECT_STARTS = 16
_FLIGHT_SCAN_FACTOR = 2
_FLIGHT_SCAN_SLACK = 65_536
_JSON_DECODER = json.JSONDecoder()
_LD_SALARY_KEYS = ("minValue", "maxValue", "value")
#: A salary figure must be a plain number in ``(0, _LD_SALARY_MAX]``: zero, negative, NaN, infinite and absurd amounts
#: are a broken or hostile page's, not a posting's.
_LD_SALARY_MAX = 10**9
#: Location parts (addresses, then applicant countries) kept after de-duplication; a longer list ends in ", ...".
_LD_LOCATION_PARTS = 10


@dataclass(frozen=True)
class _JsonLdPosting:
    title: str
    company: str
    location: str
    text: str


def _jsonld_job(html: str) -> _JsonLdPosting | None:
    """The first schema.org ``JobPosting`` whose text (description, plus a salary line) collapses to at least
    ``MIN_POSTING_TEXT_CHARS``; ``None`` when the page carries none.

    Every ``<script type="application/ld+json">`` block (comment/CDATA wrapper
    stripped; a malformed block is skipped) and then the Next.js Flight
    chunks are read.  The object itself, an item of a top-level list, or an
    item of ``@graph`` counts; ``@type`` may be the string or a list holding
    it.  Wrong types in any field are skipped, never raised on; nothing in
    the object is used as an address.  Every string is made encodable (a
    lone surrogate, what ``JSON.stringify`` emits for a string cut
    mid-emoji, becomes ``?``) so the result is a normal posting.
    """

    for posting in _jobpostings_in_page(html):
        description = posting.get("description")
        if type(description) is not str:
            continue
        text = html_to_text(_ld_encodable(description)).strip()
        if not text:
            continue
        salary = _ld_salary_line(posting.get("baseSalary"))
        if salary:
            text = f"{text}\n\n{salary}"
        if len(" ".join(text.split())) < MIN_POSTING_TEXT_CHARS:  # whitespace padding is not posting text
            continue
        return _JsonLdPosting(
            title=_ld_str(posting.get("title")),
            company=_ld_name(posting.get("hiringOrganization")),
            location=_ld_location(posting),
            text=text,
        )
    return None


def _jobpostings_in_page(html: str) -> Iterator[dict]:
    for block in _ld_json_blocks(html):
        try:
            data = json.loads(block)
        except (ValueError, RecursionError):  # malformed, or nested deeper than the decoder follows
            continue
        yield from _jobpostings_in(data)
    yield from _flight_jobpostings(html)


def _ld_json_blocks(html: str) -> Iterator[str]:
    """The text of the first ``_LD_JSON_BLOCKS`` ``<script type="application/ld+json">`` blocks, wrappers stripped.

    HTML comments are not understood: a block commented out with ``<!-- -->`` (an old posting a site kept) is read
    like any other.  0.4.1: a ``<script`` that is not an ld+json block is read past its own tag only, never to the
    next ``</script``: inside a comment (Avalara's ``<!-- ... google tag manager <script> -->``) it opens no element,
    and the next close was the ld+json block's own, which hid the block.  A script whose text spells an ld+json tag is
    read as a block and skipped when it does not parse.
    """

    position = 0
    found = 0
    while found < _LD_JSON_BLOCKS:
        opened = _SCRIPT_OPEN.search(html, position)
        if opened is None:
            return
        tag_end = html.find(">", opened.end())
        if tag_end < 0:
            return
        if _LD_JSON_TYPE.search(html, opened.end(), tag_end) is None:
            position = tag_end + 1
            continue
        closed = _SCRIPT_CLOSE.search(html, tag_end)
        if closed is None:
            return
        position = closed.end()
        found += 1
        yield _unwrap_ld_json(html[tag_end + 1 : closed.start()])


def _unwrap_ld_json(block: str) -> str:
    """A block minus the ``<!-- ... -->`` or ``//<![CDATA[ ... //]]>`` wrapper some pages add for old browsers."""

    block = block.strip()
    if block.startswith("//"):
        block = block[2:].lstrip()
    for opener in ("<!--", "<![CDATA["):
        if block.startswith(opener):
            block = block[len(opener) :]
            break
    for closer in ("-->", "]]>"):
        if block.endswith(closer):
            block = block[: -len(closer)].rstrip()
            break
    if block.endswith("//"):
        block = block[:-2]
    return block


def _is_jobposting(node: dict) -> bool:
    kind = node.get("@type")
    return kind == "JobPosting" or (type(kind) is list and "JobPosting" in kind)


def _jobpostings_in(data: object) -> Iterator[dict]:
    """``JobPosting`` dicts in a decoded block, in document order: the block itself, list items, ``@graph`` items."""

    stack = [data]
    while stack:
        node = stack.pop()
        if type(node) is list:
            stack.extend(reversed(node))
        elif type(node) is dict:
            if _is_jobposting(node):
                yield node
            graph = node.get("@graph")
            if graph is not None:
                stack.append(graph)


def _flight_chunks(html: str) -> str:
    """The Flight string literals a Next.js page pushes, decoded and joined in page order (``""`` when none).

    One pass with ``str.find``; a literal the JSON decoder cannot read ends the
    read (the page's script is broken past it either way).
    """

    chunks: list[str] = []
    position = 0
    while True:
        start = html.find(_FLIGHT_PUSH, position)
        if start < 0:
            return "".join(chunks)
        quote = start + len(_FLIGHT_PUSH) - 1
        try:
            chunk, end = _JSON_DECODER.raw_decode(html, quote)
        except ValueError:
            return "".join(chunks)
        position = end
        if type(chunk) is str and html.startswith("])", end):
            chunks.append(chunk)


def _flight_jobpostings(html: str) -> Iterator[dict]:
    """``JobPosting`` objects in a Next.js page's Flight chunks."""

    flight = _flight_chunks(html)
    budget = _FLIGHT_SCAN_FACTOR * len(flight) + _FLIGHT_SCAN_SLACK
    tried: set[int] = set()
    matches = 0
    for match in _JOBPOSTING_TYPE.finditer(flight):
        matches += 1
        if matches > _FLIGHT_TYPE_MATCHES:
            return
        before = match.start()
        for _ in range(_FLIGHT_OBJECT_STARTS):
            start = flight.rfind("{", 0, before)
            if start < 0:
                break
            before = start
            if start in tried:
                continue
            tried.add(start)
            try:
                node, end = _JSON_DECODER.raw_decode(flight, start)
            except json.JSONDecodeError as exc:
                budget -= max(exc.pos - start, 1)
                if budget < 0:
                    return
                continue
            except (ValueError, RecursionError):  # a number past int's digit limit, or nesting past the stack
                budget -= len(flight)
                if budget < 0:
                    return
                continue
            budget -= end - start
            if type(node) is dict and _is_jobposting(node):
                yield node
                break
            if budget < 0:
                return


def _ld_encodable(text: str) -> str:
    """``text`` with any lone surrogate (unencodable, so a digest or a stored record would fail) replaced by ``?``."""

    return text.encode("utf-8", "replace").decode("utf-8")


def _ld_str(value: object) -> str:
    return _ld_encodable(value.strip()) if type(value) is str else ""


def _ld_name(value: object) -> str:
    """A schema.org thing given as its name or as ``{"name": ...}``."""

    return _ld_str(value.get("name")) if type(value) is dict else _ld_str(value)


def _ld_items(value: object) -> list[object]:
    return value if type(value) is list else [value]


def _ld_location(posting: dict) -> str:
    """``jobLocation`` addresses (locality, region, country) then ``applicantLocationRequirements`` names, de-duplicated,
    the first ``_LD_LOCATION_PARTS`` joined by ", " (then ", ..." when the list went on)."""

    parts: list[str] = []
    for place in _ld_items(posting.get("jobLocation")):
        address = place.get("address") if type(place) is dict else place  # a bare string names the place itself
        if type(address) is dict:
            parts.append(", ".join(part for part in (_ld_name(address.get(key)) for key in ("addressLocality", "addressRegion", "addressCountry")) if part))
        else:
            parts.append(_ld_name(address))
    for region in _ld_items(posting.get("applicantLocationRequirements")):
        parts.append(_ld_name(region))
    unique = list(dict.fromkeys(part for part in parts if part))
    if len(unique) > _LD_LOCATION_PARTS:
        unique = unique[:_LD_LOCATION_PARTS] + ["..."]
    return ", ".join(unique)


def _ld_salary_line(salary: object) -> str:
    """One ``Salary: ...`` line from ``baseSalary``'s plain amounts (a range, ``from``/``up to`` one bound, or a single
    figure; then currency and unit), else ``""``."""

    if type(salary) is not dict:
        return ""
    value = salary.get("value")
    amounts = value if type(value) is dict else salary
    low, high, single = (_ld_number(amounts.get(key)) for key in _LD_SALARY_KEYS)
    if low is not None and high is not None:
        figure = f"{low} - {high}"
    elif low is not None:
        figure = f"from {low}"
    elif high is not None:
        figure = f"up to {high}"
    elif single is not None:
        figure = str(single)
    else:
        return ""
    unit = _ld_str(amounts.get("unitText"))
    return " ".join(part for part in ("Salary:", figure, _ld_str(salary.get("currency")), f"per {unit.lower()}" if unit else "") if part)


def _ld_number(value: object) -> int | float | None:
    """A plain amount in ``(0, _LD_SALARY_MAX]`` (so never a bool, NaN, infinity, zero, a negative or an absurd figure),
    rounded to cents, whole amounts as ints; else ``None``."""

    if type(value) not in (int, float) or not 0 < value <= _LD_SALARY_MAX:
        return None
    rounded = round(value, 2)
    return int(rounded) if rounded == int(rounded) else rounded


def _fetch_page(client: "httpx.Client", url: str, *, trust: str = TRUST_USER) -> _Page:
    body, charset = _read_capped_stored(client, url) if trust == TRUST_STORED else _read_capped(client, url)
    html = _decode(body, charset)
    return _Page(title=_page_title(html), text=_posting_text(html), html=html)


def _greenhouse_single_job(
    client: "httpx.Client", token: str, job_id: str, *, source_url: str, normalized_url: str
) -> ResolvedJob:
    if not safe_path_segment(token) or not safe_path_segment(job_id):
        # Each is one path segment of the board's endpoint: a ``/``, ``?`` or ``..`` in it would name another address there.
        raise _FetchFailure("bad_board_name", "boards-api.greenhouse.io", "the board token or job id is not a plain name")
    endpoint = _GREENHOUSE_JOB_URL.format(token=token, job_id=job_id)
    body, charset = _read_capped(client, endpoint)
    host = _host_of(endpoint)
    try:
        payload = json.loads(_decode(body, charset))
    except ValueError:
        raise _FetchFailure("bad_json", host, "response was not JSON") from None
    if type(payload) is not dict or type(payload.get("title")) is not str or type(payload.get("content")) is not str:
        raise _FetchFailure("bad_json", host, "response was not a job object")
    text = html_to_text(payload["content"])
    if not text.strip():
        raise _FetchFailure("empty_content", host, "job object carried no posting text")
    location = payload.get("location")
    location_name = location["name"] if type(location) is dict and type(location.get("name")) is str else ""
    company = payload.get("company_name")
    return ResolvedJob(
        job_identity=normalized_url,
        source_url=source_url,
        normalized_url=normalized_url,
        fetch_kind="ats_single",
        title=payload["title"],
        company=company if type(company) is str and company else token,
        location=location_name,
        text=text,
        text_sha256=_text_digest(text),
    )


def _detail_single_job(
    client: "httpx.Client", provider: str, token: str, job_id: str, *, source_url: str, normalized_url: str
) -> ResolvedJob:
    """ONE GET of a two-phase provider's own detail endpoint for ONE posting (0.1.11.8 B1); never a loop over the board's list."""

    from .providers import spec

    found = spec(provider)
    if found is None or found.detail_url is None:
        raise _FetchFailure("bad_board_name", provider, "the provider has no detail endpoint")
    if not safe_path_segment(token) or not safe_path_segment(job_id):
        raise _FetchFailure("bad_board_name", provider, "the board token or job id is not a plain name")
    endpoint = found.detail_url.format(token=token, id=job_id)
    return _detail_payload(client, provider, token, endpoint, source_url=source_url, normalized_url=normalized_url)


def _detail_payload(
    client: "httpx.Client", provider: str, token: str, endpoint: str, *, source_url: str, normalized_url: str
) -> ResolvedJob:
    """ONE GET of ``endpoint``, a two-phase provider's single detail payload, read as that provider's text and title."""

    body, charset = _read_capped(client, endpoint)
    host = _host_of(endpoint)
    try:
        payload = json.loads(_decode(body, charset))
    except ValueError:
        raise _FetchFailure("bad_json", host, "response was not JSON") from None
    if type(payload) is not dict:
        raise _FetchFailure("bad_json", host, "response was not a job object")
    from .ats_feeds import detail_text, detail_title

    text = detail_text(provider, payload)
    if not text:
        raise _FetchFailure("empty_content", host, "job object carried no posting text")
    return ResolvedJob(
        job_identity=normalized_url,
        source_url=source_url,
        normalized_url=normalized_url,
        fetch_kind="ats_board",
        title=detail_title(provider, payload) or token,
        company=token,
        location="",
        text=text,
        text_sha256=_text_digest(text),
    )


def _workday_external_path(token: str, url: str) -> str | None:
    """A Workday posting URL's ``externalPath`` (``/job/<location>/<title>_<reqid>``: its path after the board's
    ``/<site>``, a locale segment before the site skipped), or ``None`` when ``url`` is not a posting of board ``token``.
    """

    parts = split_workday_token(token)
    if parts is None or parse_board_url(url) != ("workday", token):
        return None
    segments = tuple(part for part in urlsplit(url).path.split("/") if part)
    for at in (0, 1):
        if len(segments) > at + 1 and segments[at] == parts[2]:
            return "/" + "/".join(segments[at + 1 :])
    return None


def _workday_single_job(client: "httpx.Client", token: str, url: str, *, source_url: str, normalized_url: str) -> ResolvedJob:
    """ONE GET of a Workday posting's cxs detail (0.1.11.12 P6), addressed by the stored URL's own ``externalPath``
    (``url_rules.detail_url``); never the board's list. The site-level robots gate (``_board_clients``) is asked first:
    a tenant whose robots.txt disallows the board's pages raises ``ATSBoardClientError`` (``robots_disallowed``) and no
    cxs request is made.
    """

    from .providers import spec

    found = spec("workday")
    path = _workday_external_path(token, url)
    endpoint = found.url_rules.detail_url(token, {"externalPath": path}) if found is not None and found.url_rules is not None and path else None
    if endpoint is None:
        raise _FetchFailure("bad_board_name", "workday", "the URL is not a posting of this board")
    guarded = _board_clients("workday")._guard(client, "workday", token)
    return _detail_payload(guarded, "workday", token, endpoint, source_url=source_url, normalized_url=normalized_url)


def _has_detail_endpoint(provider: str) -> bool:
    from .providers import spec

    found = spec(provider)
    return found is not None and found.detail_url is not None and provider != "greenhouse"


def _breezy_job_page(client: "httpx.Client", url: str, token: str, *, normalized_url: str) -> ResolvedJob:
    """A Breezy posting's description (0.1.11.8 S4): ONE GET of the stored job page (the stored-URL guard), its JSON-LD ``description``."""

    from .ats_feeds import jobposting_from_page

    body, charset = _read_capped_stored(client, url)
    found = jobposting_from_page(_decode(body, charset))
    host = _host_of(url)
    if found is None:
        raise _FetchFailure("empty_content", host, "the job page carries no JSON-LD description")
    title, description = found
    text = html_to_text(description)
    if not text.strip():
        raise _FetchFailure("empty_content", host, "the job page description is empty")
    return ResolvedJob(
        job_identity=normalized_url,
        source_url=url,
        normalized_url=normalized_url,
        fetch_kind="ats_board",
        title=title or token,
        company=token,
        location="",
        text=text,
        text_sha256=_text_digest(text),
    )


def _url_posting_id(url: str) -> str | None:
    """The last path segment of a posting URL (a two-phase provider's id), or ``None``."""

    try:
        parts = [part for part in urlsplit(url).path.split("/") if part]
    except ValueError:
        return None
    return parts[-1] if parts else None


def _board_clients(provider: str) -> ATSBoardClients:
    """The board clients a single posting's request goes through (0.1.11.12 P6).

    Workday (``public_paths``): the sources update's site-level robots gate (``ATSBoardClients._guard``, the process's
    shared guard): a tenant whose robots.txt disallows the board's own pages is not asked through ``/wday/cxs/`` either.
    Every other provider keeps the per-URL check of the client's own hook (``robots_guard.install``) alone.
    """

    from .providers import spec
    from .robots_guard import shared_guard

    found = spec(provider)
    return ATSBoardClients(shared_guard(None) if found is not None and found.public_paths is not None else None)


def _match_board_row(
    client: "httpx.Client", provider: str, token: str, *, job_id: str | None, normalized_url: str
) -> PostingRow | None:
    rows = _board_clients(provider).list_board(client, provider, token, _PERMISSIVE_CONFIG)
    for row in rows:
        if row.normalized_url == normalized_url:
            return row
    if job_id is not None:
        for row in rows:
            if row.board_token == token and _row_job_id(row) == job_id:
                return row
    return None


def _row_job_id(row: PostingRow) -> str | None:
    found = job_id_from_url(row.url)
    if found is None and row.provider.value == "greenhouse":
        found = _greenhouse_path_job_id(row.url)
    return found


def _from_board_row(row: PostingRow, *, source_url: str, normalized_url: str) -> ResolvedJob:
    text = row.text or ""
    if not text.strip():
        raise FindJobsContractError(
            "job_text_unavailable",
            f"the {row.provider.value} board row for this URL carries no posting text; pass --job-text with the posting text instead",
        )
    return ResolvedJob(
        job_identity=normalized_url,
        source_url=source_url,
        normalized_url=normalized_url,
        fetch_kind="ats_board",
        title=row.title,
        company=row.company,
        location=row.location,
        text=text,
        text_sha256=_text_digest(text),
    )


#: 0110-8-02: why a posting's description could not be fetched on demand (``PostingTextUnavailable.reason``).
REASON_POSTING_REMOVED = "posting_removed"  # the board answers 404/410, or its list no longer has the posting
REASON_BOARD_REFUSED = "board_refused"  # any other HTTP refusal (403, 429, 5xx)
REASON_NO_TEXT = "no_text"  # the board answered and the posting carries no description
REASON_NETWORK_ERROR = "network_error"  # nothing answered (code ``job_fetch_failed``)
DESCRIPTION_UNAVAILABLE_REASONS: tuple[str, ...] = (REASON_POSTING_REMOVED, REASON_BOARD_REFUSED, REASON_NO_TEXT, REASON_NETWORK_ERROR)


class PostingTextUnavailable(FindJobsContractError):
    """The one request for a posting's description did not bring one; ``reason`` is one of ``DESCRIPTION_UNAVAILABLE_REASONS``."""

    def __init__(self, code: str, reason: str, message: str) -> None:
        super().__init__(code, message)
        self.reason = reason


def fetch_missing_description(
    client: "httpx.Client", *, provider: str, token: str, posting_id: str, url: str
) -> ResolvedJob:
    """A posting the index holds NO description for: ONE request for that posting's own detail, through GigAI's public board client.

    Greenhouse: the single-job endpoint (``?content=true``), by the provider's id (so an embedded board's ``gh_jid`` posting works too).
    Workday: ONE GET of the posting's cxs detail, addressed by the stored URL's own path (never the list), behind the site-level
    robots gate. Lever and Ashby: the board's list (their one public endpoint), the row matched by URL. No page is scraped, nothing
    else is asked, the body cap is ``MAX_BODY_BYTES``. Raises :class:`PostingTextUnavailable` with a named reason; never retries.
    """

    normalized = normalize_url(url)
    try:
        if provider == "greenhouse":
            found = _greenhouse_single_job(client, token, posting_id, source_url=url, normalized_url=normalized)
        elif provider == "workday":
            found = _workday_single_job(client, token, url, source_url=url, normalized_url=normalized)
        elif _has_detail_endpoint(provider):
            # B1: ONE GET of this posting's own detail, never the board's list plus a detail per posting.
            found = _detail_single_job(client, provider, token, posting_id, source_url=url, normalized_url=normalized)
        elif provider == "breezy":
            found = _breezy_job_page(client, url, token, normalized_url=normalized)
        else:
            row = _match_board_row(client, provider, token, job_id=None, normalized_url=normalized)
            if row is None:
                raise PostingTextUnavailable(
                    "job_text_unavailable", REASON_POSTING_REMOVED, f"the {provider} board no longer lists this posting"
                )
            if not (row.text or "").strip():
                raise PostingTextUnavailable("job_text_unavailable", REASON_NO_TEXT, f"the {provider} board row carries no posting text")
            found = _from_board_row(row, source_url=url, normalized_url=normalized)
    except _FetchFailure as exc:
        if exc.status in (404, 410):
            raise PostingTextUnavailable("job_text_unavailable", REASON_POSTING_REMOVED, f"the posting is no longer listed ({exc})") from None
        if exc.status is not None:
            raise PostingTextUnavailable("job_text_unavailable", REASON_BOARD_REFUSED, f"the board refused the request ({exc})") from None
        if exc.code == "network_error":
            raise PostingTextUnavailable("job_fetch_failed", REASON_NETWORK_ERROR, f"the board did not answer ({exc})") from None
        reason = REASON_NO_TEXT if exc.code == "empty_content" else REASON_BOARD_REFUSED
        raise PostingTextUnavailable("job_text_unavailable", reason, f"the board gave no posting text ({exc})") from None
    except ATSBoardClientError as exc:
        if exc.code == "network_error":
            raise PostingTextUnavailable("job_fetch_failed", REASON_NETWORK_ERROR, f"the {provider} board did not answer") from None
        raise PostingTextUnavailable("job_text_unavailable", REASON_BOARD_REFUSED, f"the {provider} board refused the request ({exc.code})") from None
    # The text is the board's own (the same html_to_text a board row uses), so its digest is comparable with the row's:
    # an assessment of it reads as ``ats_board`` text (``job_state.quick_assessment_fact``).
    return replace(found, fetch_kind="ats_board")


__all__ = [
    "DESCRIPTION_UNAVAILABLE_REASONS",
    "MAX_BODY_BYTES",
    "MIN_POSTING_TEXT_CHARS",
    "PostingTextUnavailable",
    "TRUST_STORED",
    "TRUST_USER",
    "fetch_missing_description",
    "job_fetch_client",
    "resolve_job",
]
