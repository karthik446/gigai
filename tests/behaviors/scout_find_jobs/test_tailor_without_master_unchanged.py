"""0.1.10.9 master P4: WITHOUT a master resume, a tailoring is stored byte for byte as it was before.

The master resume changes what a tailoring reads only when a master is stored.
This file pins the other half: on a home with no master, the stored tailored
resume (its JSON and its markdown) is exactly what the commit before P4
(``eabd3725``) stored for the same resume, posting, answers and model answer.

``GOLDEN`` holds the digests of those stored files, taken by running this very
file on that commit's source (it uses nothing P4 adds).  Three synthetic
cases of the tailor eval's own fixtures (``tests/evals/fixtures/tailor_cases.json``),
so that every path P4 touched is on the way: a resume that fits (``control``),
an answer that adds a Skills line (``helm_terse_answer``), and a 3-page resume
with old roles (``over_long``: the old-role trim, the whole-role cut and its
record).  The model copies the resume (``tests.support.tailor_cases``).

What cannot be the same twice is taken out before the digest and nothing
else: the clock is frozen (which roles are "old" depends on the year), and
the home's own paths, the resume record's ids and the answers' revision ids
are replaced by placeholders.
"""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path

import pytest

from gigai_core.canonical import digest_imported_bytes
from gigai.scout.experience_answers import record_answer
from gigai.scout.find_jobs.assess_contracts import AssessJobInput
from gigai.scout.tailored_resume import TailorRequest, run_tailored_resume

from tests.support.scout_profile_fixtures import build_gig_with_resume
from tests.support.tailor_cases import CASES, copy_everything, install_scripted_model, ollama_config

#: sha256 of the normalized stored JSON and of the stored markdown, as ``eabd3725`` stores them.
GOLDEN: dict[str, tuple[str, str]] = {
    # 0.4.1 (gigai-910): ``tailor.md``'s BOUNDS line now says a summary or a Skills line may run to 1000 characters
    # (the store always allowed it).  The stored JSON carries ``instructions_digest``, so the JSON digest of every case
    # moved; the markdown digests below did not (the model's copy and the length rule are untouched).  JSON digests
    # before: control sha256:51f997bc..., helm_terse_answer sha256:f00c4f43..., over_long sha256:4a3e6dbf...
    "control": (
        "sha256:e06f9f782832f7d4332047168aa9021933ff53b7c1d03fb5d6996adfb9e7214b",
        "sha256:4ece1e982a259e3b2d004b486d21f8cccc4b0af466ad2dc332fdd9e81a3489e8",
    ),
    "helm_terse_answer": (
        "sha256:90590244604cfee1d965bb00e5f48fa57fda95da634466920fe56f9814a5df47",
        "sha256:6faa69d073dd991179abb5aa6ddd3f31b38c11f19102d6bd788b9ba820187a82",
    ),
    # 0.1.11.3 item 15, a deliberate change of this ONE case: the length rule's page estimate keeps room for the PDF's
    # header (``resume_pdf.HEADER_RESERVE_LINES``), so the 3-page resume loses a third old role (Harrow Analytics) to
    # print on 2 pages with the name and contact line on it.  Before (the commit before P4):
    # sha256:4a3e6dbf... (JSON), sha256:e2023da0... (markdown).  ``control`` and ``helm_terse_answer`` fit and are unchanged.
    # 0.1.11.5 (d), the same ONE case again: the PDF sets the Skills as plain lines and a degree on one line, so the
    # estimate has room for that third role and the case is back, byte for byte, at the digests of before item 15
    # (with item 15 they were sha256:41ddaf29... and sha256:06c4afce...).
    # 0.3.5 (gigai-lc3), the same ONE case a third time: the PDF's 4pt bullet gap, 12.5pt line floor and Regular 400
    # hold fewer lines on a page, so the estimate loses the third old role again and the case is byte for byte back at
    # the digests of item 15.  Before (0.3.4): sha256:4a3e6dbf... (JSON), sha256:e2023da0... (markdown).
    # 0.3.6 (gigai-3jj): 0.3.4's gaps and line floor again, so the third old role fits again and the case is back at
    # 0.3.4's digests (0.3.5's were sha256:41ddaf29... and sha256:06c4afce...).
    "over_long": (
        "sha256:65a248b3f7e0ff3adff65169a504347028e1b9d4cfb2d0fe49e3eebf12eaf9de",
        "sha256:e2023da068e589dc654ac7616b9eb380f5322a4b2146cb5b65fed47d5aa2af59",
    ),
}


class _Frozen(datetime):
    """The clock a tailoring reads, stopped: 2026-10-04, noon UTC."""

    @classmethod
    def now(cls, tz=None):  # noqa: ANN001, ANN206 - datetime.now's own signature
        return datetime(2026, 10, 4, 12, 0, 0, tzinfo=tz)


def _normalized(on_disk: dict) -> bytes:
    """The stored JSON without what differs between two homes: paths, the resume record's ids, the answers' revision ids."""

    value = json.loads(json.dumps(on_disk))
    for key in ("stored_path", "markdown_path"):
        assert isinstance(value[key], str) and value[key]
        value[key] = "<path>"
    resume = value["resume"]
    assert resume["profile_id"] and resume["pinned"]["record_id"] and resume["pinned"]["revision_id"]
    resume["profile_id"] = "<profile>"
    resume["pinned"]["record_id"], resume["pinned"]["revision_id"] = "<record>", "<revision>"
    for answer in value["sources"]["answers"]:
        assert answer["revision_id"]
        answer["revision_id"] = "<revision>"
    return json.dumps(value, indent=2, sort_keys=True).encode("utf-8")


def _tailor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case_id: str) -> tuple[str, str]:
    case = CASES[case_id]
    monkeypatch.setattr("gigai.scout.tailored_resume.datetime", _Frozen)
    fx = build_gig_with_resume(tmp_path, resume_text=case["resume"].encode("utf-8"))
    for answer in case["answers"]:
        record_answer(
            home_root=fx.home_root, requested_target=fx.target, gig_id=fx.resolved.gig_id,
            question_id=answer["question_id"], prompt=answer["prompt"], answer=answer["answer"],
        )
    install_scripted_model(monkeypatch, [copy_everything(case["resume"])])
    response = run_tailored_resume(
        TailorRequest(job=AssessJobInput(job_text=case["posting"], title=case["title"], company=case["company"])),
        home_root=fx.home_root, target=fx.target, config=ollama_config(fx.home_root),
    )
    on_disk = json.loads(Path(response.stored_path).read_text(encoding="utf-8"))
    markdown = Path(response.markdown_path).read_bytes()
    assert markdown.decode("utf-8") == on_disk["markdown"]
    return digest_imported_bytes(_normalized(on_disk)), digest_imported_bytes(markdown)


@pytest.mark.parametrize("case_id", sorted(GOLDEN))
def test_without_a_master_the_stored_tailoring_is_byte_for_byte_what_it_was(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case_id: str) -> None:
    assert _tailor(tmp_path, monkeypatch, case_id) == GOLDEN[case_id]


def test_the_cases_cover_the_length_rule_and_an_added_skill(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The pin is only worth what its cases exercise: say so in a test, so a fixture change cannot hollow it out."""

    monkeypatch.setattr("gigai.scout.tailored_resume.datetime", _Frozen)
    case = CASES["over_long"]
    fx = build_gig_with_resume(tmp_path, resume_text=case["resume"].encode("utf-8"))
    install_scripted_model(monkeypatch, [copy_everything(case["resume"])])
    response = run_tailored_resume(
        TailorRequest(job=AssessJobInput(job_text=case["posting"], title=case["title"], company=case["company"])),
        home_root=fx.home_root, target=fx.target, config=ollama_config(fx.home_root),
    )
    on_disk = json.loads(Path(response.stored_path).read_text(encoding="utf-8"))
    length = on_disk["result"]["length"]
    assert length["status"] == "cut" and length["cut"] and length["trimmed"], "over_long must exercise the role cut and the old-role trim"
    # Nothing of the master path is in a tailoring made without a master.
    assert "selection" not in on_disk and "master" not in on_disk["sources"]
    assert '"item_id"' not in Path(response.stored_path).read_text(encoding="utf-8")
