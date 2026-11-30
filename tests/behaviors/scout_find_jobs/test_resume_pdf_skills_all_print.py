"""0.3.7 (gigai-8qg): the resume PDF prints EVERY skill, on the END outcome (the PDF pypdf reads back).

Since 0.1.11.5 (d) the Skills were set smaller to fit 4 lines and, too long for that even at 8pt, CUT from the end
with nothing to mark the cut: a 51-skill list lost about half its names, and the ATS reads the PDF.  Pinned here, on
synthetic resumes (an invented person, reserved domains, no real data):

- A 51-SKILL LIST PRINTS ALL 51, in its order, through ``render_markdown_pdf`` and the CLI (``resume pdf --in``);
- A SHORT LIST still prints at the body's size on one line (no shrink); a list that fits 4 lines at a smaller size
  prints whole at a size of ``skill-sizes``; an 80-skill list prints all 80, on more than 4 lines at the smallest size;
- THE PAGE ESTIMATE COUNTS THEM: ``measure_markdown`` / ``pages_at`` (what Auto fit and the selector read) agree with the
  pages of the PDF it prints, for the 51- and the 80-skill resume at every spacing;
- OVER-LIMIT HONESTY: a resume whose Skills push it from 2 pages to 3 at the tightest spacing says so with counts only
  (``over_limit_note``), names no skill, and ``pages_at`` agrees with the PDF's page count;
- THE 1,000-CHARACTER SUMMARY/SKILLS LINE (as in the master, ``master_edit.MAX_LONG_LINE_CHARS``): a stored summary
  or Skills line is accepted at 1,000 and refused at 1,001 characters, through ``resume store`` and the API's custom
  edit; a bullet is still refused at 401.
"""

from __future__ import annotations

import io
import json
import re
from datetime import datetime, timezone
from itertools import product
from pathlib import Path

import pytest
from click.testing import CliRunner
from pypdf import PdfReader

from gigai.cli import cli
from gigai.scout.resume_display import SPACING_MIN, form_header
from gigai.scout.resume_pdf import LENGTH_RULE, RenderedPdf, measure_markdown, over_limit_note, pages_at, render_markdown_pdf
from gigai.scout.tailored_resume import (
    LONG_TEXT_SECTIONS,
    MAX_CUSTOM_TEXT_CHARS,
    MAX_LONG_TEXT_CHARS,
    MAX_TEXT_CHARS,
    TailorError,
    TailoredEntry,
    TailoredLine,
    TailoredResume,
    TailoredSection,
    apply_line_edit,
    custom_line_text,
    text_limit,
)

from tests.behaviors.scout_find_jobs.test_assessment_v9_flow import _assess, _ids, _v9_answer
from tests.behaviors.scout_find_jobs.test_edited_resume_kept import (  # noqa: F401 - `fx` is the fixture
    _brief_resume, _pick, _store, _store_refused, fx,
)
from tests.behaviors.scout_find_jobs.test_tailored_line_edit import _stored
from tests.support.posting_fixtures import PostingsFixture

STAMP = datetime(2026, 11, 30, tzinfo=timezone.utc)
FORM = {
    "name": "Zora Quillfeather", "email": "zora.quillfeather@example.invalid", "phone": "+1 (555) 010-0142", "location": "Nowhere Springs, Colorado",
    "linkedin": "zora-quillfeather-staff-engineer",
}
HEADER = form_header(FORM)
#: The sizes the template sets the Skills at (``skill-sizes`` in resume.typ), largest first; the body's is the first.
SKILL_SIZES = (9.5, 9.0, 8.5, 8.3, 8.0)
#: 51 skills of mixed lengths, several long and descriptive (the shape of the list that lost about half its names).
SKILLS_51 = (
    "Python", "TypeScript", "Go", "SQL", "Kubernetes", "Terraform", "Postgres", "Redis", "Kafka", "AWS",
    "OpenAI- and Anthropic-compatible APIs (Chat Completions, Messages, Responses)", "LLM inference and model routing",
    "MCP servers and gateways", "MLflow ResponsesAgent", "OAuth 2.1 dynamic client registration", "RAG and memory",
    "Model-call tracing and cost tracking", "Retrieval-augmented generation with hybrid search and rerankers",
    "Prompt evaluation harnesses and offline graders", "Agents", "Atlassian", "Argo CD", "Helm", "Docker", "GitHub Actions",
    "Pulumi", "MinIO", "OpenTelemetry", "Prometheus", "Grafana", "Ruby", "Rails", "React", "Node.js", "FastAPI", "gRPC",
    "GraphQL", "Airflow", "dbt", "Snowflake", "Spark", "PyTorch", "vLLM", "Ollama", "LangGraph", "Vector search (pgvector, Qdrant)",
    "Fine-tuning with LoRA and QLoRA on small open models", "Structured outputs and JSON-schema validation", "CI/CD", "Observability",
    "Incident response",
)
#: A typical short list: one line at the body's size.
SKILLS_15 = SKILLS_51[:10] + ("Docker", "Helm", "React", "GraphQL", "CI/CD")
#: 8 short names: one line at the body's size.
SKILLS_8 = ("Python", "Go", "SQL", "Kubernetes", "Terraform", "Postgres", "Redis", "Kafka")
#: 80: more than 4 lines even at 8pt.
SKILLS_80 = SKILLS_51 + tuple(f"Toolkit {number:02d}" for number in range(29))
BULLET = "Role {role} line {line}: built the scheduling and billing pipeline that moved {n}0 million records a day across four regions with no data loss."
SUMMARY = "Engineer with twelve years building data platforms and inference services for regulated health products."


def resume(skills: tuple[str, ...], bullets: int = 20) -> str:
    """Resume markdown: a Summary, ``bullets`` two-line bullets under roles of five, Education, then the Skills on one line."""
    out = ["## Summary", "", SUMMARY, "", "## Experience", ""]
    for role in range(-(-bullets // 5)):
        out += [f"### Company {role} Systems", f"Staff Engineer | {2024 - 2 * role} - {2026 - 2 * role}", ""]
        out += ["- " + BULLET.format(role=role, line=line, n=line + 3) for line in range(5) if role * 5 + line < bullets]
        out += [""]
    out += ["## Education", "", "### Example State University", "BS Computer Science | 2010 - 2014", "", "## Skills", "", "- " + ", ".join(skills), ""]
    return "\n".join(out)


def _squashed(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _pages(pdf: bytes) -> list[str]:
    return [page.extract_text() for page in PdfReader(io.BytesIO(pdf)).pages]


def _printed(pdf: bytes, skills: tuple[str, ...]) -> list[str]:
    """The names of ``skills`` the PDF prints, in the PDF's order (whitespace dropped on both sides: a long name wraps)."""

    text = _squashed("".join(_pages(pdf)))
    found = sorted((text.index(_squashed(name)), name) for name in skills if _squashed(name) in text)
    return [name for _at, name in found]


def _skill_rows(pdf: bytes) -> list[tuple[int, float, float]]:
    """``(page, baseline, type size)`` of every run of text under the SKILLS title (to its section's end)."""

    rows: list[tuple[int, float, float, str]] = []
    for number, page in enumerate(PdfReader(io.BytesIO(pdf)).pages):
        def seen(text: str, cm: list[float], _tm: list[float], _font: object, size: float, number: int = number) -> None:
            if text.strip():
                rows.append((number, round(cm[5], 1), round(size, 1), text.strip()))

        page.extract_text(visitor_text=seen)
    start = next(index for index, row in enumerate(rows) if row[3] == "SKILLS") + 1
    end = next((index for index, row in enumerate(rows) if index > start and row[3] == "EDUCATION"), len(rows))
    return [(page, y, size) for page, y, size, _text in rows[start:end]]


def _render(markdown: str, **kw: object) -> RenderedPdf:
    return render_markdown_pdf(markdown, HEADER, timestamp=STAMP, **kw)


# --- every skill prints ------------------------------------------------------------------------------------------------


def test_a_fifty_one_skill_list_prints_every_name_in_order() -> None:
    rendered = _render(resume(SKILLS_51))
    assert _printed(rendered.pdf, SKILLS_51) == list(SKILLS_51), "a skill is missing from the PDF, or out of order (0.3.6 printed 24 of 51)"
    rows = _skill_rows(rendered.pdf)
    assert {size for _page, _y, size in rows} == {8.0} and len({(page, y) for page, y, _size in rows}) > 4, "the long list is not set at 8pt on more than 4 lines"
    text = "".join(_pages(rendered.pdf))
    assert "..." not in text and "…" not in text and "and more" not in text.casefold()


def test_the_cli_prints_every_name_too(tmp_path: Path) -> None:
    home, out, source, header = tmp_path / "home", tmp_path / "out.pdf", tmp_path / "resume.md", tmp_path / "my-header.json"
    home.mkdir()
    source.write_text(resume(SKILLS_51), encoding="utf-8")
    header.write_text(json.dumps(FORM), encoding="utf-8")
    header.chmod(0o600)
    run = CliRunner().invoke(cli, ["scout", "resume", "pdf", "--in", str(source), "--home", str(home), "--out", str(out), "--header", str(header), "--auto-fit", "--json"])
    assert run.exit_code == 0, run.output
    payload = json.loads(run.output)
    pdf = out.read_bytes()
    assert _printed(pdf, SKILLS_51) == list(SKILLS_51) and payload["pages"] == len(_pages(pdf)) == 2 and payload["note"] is None


def test_a_short_list_is_one_line_at_the_body_size_and_a_four_line_list_shrinks_before_it_wraps() -> None:
    short = _render(resume(SKILLS_8))
    rows = _skill_rows(short.pdf)
    assert _printed(short.pdf, SKILLS_8) == list(SKILLS_8)
    assert len({(page, y) for page, y, _size in rows}) == 1 and {size for _page, _y, size in rows} == {SKILL_SIZES[0]}, "a short list is not one line of the body's size"
    # 22 names: too long for 4 lines at the body's size, whole at a smaller size of the template's, on at most 4 lines.
    medium_list = SKILLS_51[:22]
    medium = _render(resume(medium_list))
    rows = _skill_rows(medium.pdf)
    assert _printed(medium.pdf, medium_list) == list(medium_list)
    sizes = {size for _page, _y, size in rows}
    assert len(sizes) == 1 and sizes < set(SKILL_SIZES[1:]) and len({(page, y) for page, y, _size in rows}) <= 4, (sizes, rows)


def test_an_eighty_skill_list_prints_all_eighty_on_more_than_four_lines() -> None:
    rendered = _render(resume(SKILLS_80))
    assert _printed(rendered.pdf, SKILLS_80) == list(SKILLS_80)
    rows = _skill_rows(rendered.pdf)
    assert {size for _page, _y, size in rows} == {SKILL_SIZES[-1]} and len({(page, y) for page, y, _size in rows}) > 4


# --- the page estimate and Auto fit count them ---------------------------------------------------------------------------


@pytest.mark.parametrize("skills", [SKILLS_51, SKILLS_80], ids=["51", "80"])
def test_the_page_estimate_counts_the_lines_the_skills_take(skills: tuple[str, ...]) -> None:
    markdown = resume(skills, bullets=30)
    for spacing in (SPACING_MIN, 0.85, 1.0, 1.4):
        rendered = _render(markdown, spacing_scale=spacing, auto_fit=False)
        assert rendered.pages == len(_pages(rendered.pdf)) == measure_markdown(markdown, spacing_scale=spacing, printed=True)[0], spacing
    fitted = _render(markdown)
    assert fitted.pages == len(_pages(fitted.pdf)) == measure_markdown(markdown, spacing_scale=fitted.spacing_scale, printed=True)[0]


def _as_result(markdown: str) -> TailoredResume:
    """The markdown as a stored result (every line custom), for ``pages_at``."""

    sections: list[TailoredSection] = []
    heading: str = ""
    entries: list[TailoredEntry] = []
    lines: list[TailoredLine] = []
    entry: list[str] = []
    bullets: list[TailoredLine] = []

    def line(text: str) -> TailoredLine:
        return TailoredLine("custom", text, (), None, None, "user", None, None)

    def close_entry() -> None:
        if entry:
            entries.append(TailoredEntry(tuple(line(part) for part in entry), tuple(bullets)))
        entry.clear()
        bullets.clear()

    def close_section() -> None:
        close_entry()
        if heading:
            sections.append(TailoredSection(heading, tuple(lines), tuple(entries)))
        lines.clear()
        entries.clear()

    for raw in markdown.splitlines():
        if raw.startswith("## "):
            close_section()
            heading = raw[3:].strip().lower()
        elif raw.startswith("### "):
            close_entry()
            entry.append(raw[4:].strip())
        elif not raw.strip():
            continue
        elif entry and not raw.startswith("- "):
            entry.append(raw.strip())
        elif entry:
            bullets.append(line(raw[2:].strip()))
        else:
            lines.append(line(raw[2:].strip() if raw.startswith("- ") else raw.strip()))
    close_section()
    return TailoredResume((), tuple(sections))


def test_a_resume_the_skills_push_past_the_limit_says_so_with_counts_only() -> None:
    limit = LENGTH_RULE.max_pages
    # 40 bullets: 2 pages at the tightest spacing with a short list; 3 with the 80-skill one.
    short, long = resume(SKILLS_15, bullets=40), resume(SKILLS_80, bullets=40)
    fits = _render(short)
    assert (fits.pages, fits.note) == (limit, None) and len(_pages(fits.pdf)) == limit
    over = _render(long)
    assert over.spacing_scale == SPACING_MIN and over.pages == len(_pages(over.pdf)) == limit + 1
    assert over.pages == pages_at(_as_result(long), SPACING_MIN, printed=True) and pages_at(_as_result(short), SPACING_MIN, printed=True) == limit
    said = re.search(r"leave out about (\d+) lines? in the resume, then generate the PDF again\.", over.note or "")
    assert said and int(said.group(1)) > 0, over.note
    assert over.note == over_limit_note(limit + 1, limit, lines=int(said.group(1)), where=None)
    assert over.note.isascii() and "\n" not in over.note
    for secret in (*SKILLS_80, *FORM.values(), "skill-sizes", "typst", "Skills"):
        assert secret not in over.note, secret
    assert _printed(over.pdf, SKILLS_80) == list(SKILLS_80), "the over-limit PDF does not print every skill"


# --- the 1,000-character summary and Skills line -------------------------------------------------------------------------


def test_the_limit_is_a_thousand_for_a_summary_or_skills_line_and_four_hundred_for_a_bullet() -> None:
    assert LONG_TEXT_SECTIONS == {"summary", "skills"} and MAX_LONG_TEXT_CHARS == 1000 and MAX_TEXT_CHARS == MAX_CUSTOM_TEXT_CHARS == 400
    assert text_limit("summary") == text_limit("skills") == MAX_LONG_TEXT_CHARS and text_limit("experience") == text_limit("other") == MAX_TEXT_CHARS
    assert custom_line_text("x" * 1000, limit=text_limit("skills")) == "x" * 1000
    with pytest.raises(TailorError, match="text is longer than 1000 characters"):
        custom_line_text("x" * 1001, limit=text_limit("summary"))
    with pytest.raises(TailorError, match="text is longer than 400 characters"):
        custom_line_text("x" * 401, limit=text_limit("experience"))
    # The API's custom edit (PUT /api/tailored-resumes/lines, use custom) reads the line's section: L1 is the summary, L3 a bullet.
    stored = _stored()
    assert apply_line_edit(stored, "L1", "y" * 1000).result.sections[0].lines[0].text == "y" * 1000
    with pytest.raises(TailorError, match="text is longer than 1000 characters"):
        apply_line_edit(stored, "L1", "y" * 1001)
    with pytest.raises(TailorError, match="text is longer than 400 characters"):
        apply_line_edit(stored, "L3", "y" * 401)


def _exact_skills_line(length: int) -> str:
    """A Skills line of exactly ``length`` characters made of the fixture master's own skills (so no fabrication guard trips)."""

    names = ("Python", "Terraform", "Kubernetes")
    for counts in product(range(120), range(12), range(12)):
        items = [name for name, count in zip(names, counts) for _ in range(count)]
        if items and len("Platform: " + ", ".join(items)) == length:
            return "Platform: " + ", ".join(items)
    raise AssertionError(f"no Skills line of {length} characters")


def _with_section_line(markdown: str, heading: str, text: str) -> str:
    """``markdown`` with the one line under ``## {heading}`` replaced by ``text``."""

    lines = markdown.splitlines()
    start = lines.index(f"## {heading}")
    at = next(index for index in range(start + 1, len(lines)) if lines[index].strip())
    lines[at] = f"- {text}" if lines[at].startswith("- ") else text
    return "\n".join(lines) + "\n"


def test_resume_store_takes_a_thousand_character_skills_or_summary_line_and_refuses_one_more(fx: PostingsFixture, tmp_path: Path) -> None:
    _assess(fx, _v9_answer(fx))
    _pick(fx)
    picked = _brief_resume(fx)
    picked = "\n".join(line for line in picked.splitlines() if not line.startswith("<!-- gigai-resume:")).lstrip("\n") + "\n"
    thousand = _exact_skills_line(MAX_LONG_TEXT_CHARS)
    assert len(thousand) == MAX_LONG_TEXT_CHARS
    stored = _store(fx, tmp_path, _with_section_line(picked, "Skills", thousand))
    assert stored["changed"] is True and thousand in _brief_resume(fx)
    refused = _store_refused(fx, tmp_path, _with_section_line(picked, "Skills", thousand + ", Python"))
    assert "1000 characters" in refused["message"] and "400 characters" not in refused["message"], refused
    master_summary = "Engineer with nine years on Python inference services."
    cite = f" <!-- src: {_ids(fx)[master_summary]} -->"
    summary = master_summary.rstrip(".") + ", " + "and kept every one of them running for the teams that depend on them, " * 20
    assert len(summary) > MAX_LONG_TEXT_CHARS
    refused = _store_refused(fx, tmp_path, _with_section_line(picked, "Summary", summary + cite))
    assert "1000 characters" in refused["message"], refused
    within = summary[: MAX_LONG_TEXT_CHARS - 1].rstrip(", ") + "."
    assert len(within) <= MAX_LONG_TEXT_CHARS and _store(fx, tmp_path, _with_section_line(picked, "Summary", within + cite))["changed"] is True
