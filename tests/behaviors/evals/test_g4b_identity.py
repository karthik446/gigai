"""Every scorer, judge and template output is byte-identical to gigai 0.3.6's (G4b: ``gigai_core.graders`` replaced
``gigai.evals._vendor``).

The goldens under ``tests/fixtures/evals/identity-g4b/`` were generated **once from the 0.3.6 base worktree** (the
tree at ``10a1da7b``, before the swap), not from this tree, with this module's own generator; this tree must
reproduce them byte for byte. Covered: ``match`` (text and numeric targets), ``includes`` and three ``pattern``
scorers over a fixed table of (output, target) pairs, every ``Score`` field; ``judge_prompt`` text and
``judge_score`` for each reply shape; ``LIFTED_VERSION`` and ``JUDGE_PROMPT_SHA256``; the nine autoevals templates
(prompt, choices, a rendering, choice reading); ``eval validate-judge`` on the fixture gig with a fake judge (its
output, every prompt it was sent, the ``judge_validations`` rows); ``eval run`` + ``eval rescore`` over the fixture
gig's ``solve`` step and a judge-scored ``answer`` run, comparing the ``scores`` rows (scorer id, version, value,
explanation, judge fields).

Generator (repo root; the base worktree's ``src`` first on the path so ``gigai`` is 0.3.6 while ``tests`` is this tree)::

    PYTHONPATH=/private/tmp/g4b-base/src .venv/bin/python -m tests.behaviors.evals.test_g4b_identity --write

Run, trace and score ids are uuids and tmp paths differ per run: both are replaced by stable placeholders before
comparison.
"""

from __future__ import annotations

import dataclasses
import importlib
import json
import logging
import re
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from gigai.evals import contracts, judge
from gigai.evals import run as eval_run
from gigai.sdk import GigContext
from tests.behaviors.evals.test_judge_validation import fake_judge, labels_jsonl, validations, write_answer_runs
from tests.behaviors.evals.test_run import GIG, PACKAGE, query, validate
from tests.behaviors.gigs.test_loader import FIXTURES
from tests.behaviors.sdk.test_ctx_model import MANIFEST, make_home

GOLDEN = Path(__file__).resolve().parents[2] / "fixtures" / "evals" / "identity-g4b"
NAMES = (
    "scorers.json",
    "judge_prompts.json",
    "judge_scores.json",
    "versions.json",
    "templates.json",
    "validate_judge.txt",
    "eval_run_solve.json",
    "eval_run_answer.json",
)
_RUN_ID = re.compile(r"\b(run|trace|score|validation)_[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")

#: (output, target) pairs: text and numeric targets, lists, commas, signs, empty and unicode outputs, case.
CASES: tuple[tuple[str, Any], ...] = (
    ("ANSWER: 42", "42"),
    ("ANSWER: 42", 42),
    ("So the total is $42.00", "42"),
    ("So the total is $1,234.50", "1234.5"),
    ("ANSWER: 1,234", "1234"),
    ("the answer is -7", "-7"),
    ("the answer is -7.0", "-7"),
    ("I think ANSWER: 43", "42"),
    ("ANSWER: 42", ["41", "42"]),
    ("ANSWER: 42", ["forty-two", "42"]),
    ("ANSWER: forty-two", ["forty-two", "42"]),
    ("Paris is the capital.", "paris"),
    ("Paris is the capital.", "Paris"),
    ("PARIS", "paris"),
    ("", "42"),
    ("", ""),
    ("   ", "42"),
    ("Zürich über alles 42", "zürich"),
    ("答案是 42", "42"),
    ("answer: 1e3", "1000"),
    ("ANSWER: 0x2A", "42"),
    ("yes", True),
    ("3.14159", 3.14159),
    ("ANSWER: 42\nANSWER: 43", "43"),
    ("the answer is 42 and 43", "42"),
    ("ANSWER:42", "42"),
    ("ANSWER:  42  ", "42"),
    ("nan", "nan"),
    ("ANSWER: 42.", "42"),
    ("the answer is 42.", "42"),
)
SCORERS: dict[str, contracts.Scorer] = {
    "match": contracts.match,
    "includes": contracts.includes,
    "pattern_marker": contracts.pattern(r"ANSWER:\s*(\d+)"),
    "pattern_case": contracts.pattern(r"the answer is (\S+)", ignore_case=False),
    "pattern_all": contracts.pattern(r"(\d+)", match_all=True),
}
PROMPTS: tuple[tuple[str, str, Any], ...] = (
    ("What is 6 x 7?", "ANSWER: 42", "42"),
    ("What is 6 x 7?", "ANSWER: 42", ["42", "forty-two"]),
    ("Capital of Switzerland?", "Bern, not Zürich", "Bern"),
    ("", "", ""),
    ("A question with {braces} and %s", "an {answer} with %d", "{reference}"),
    ("q", "o", 42),
)
REPLIES = (
    "GRADE: C",
    "GRADE: I",
    "GRADE: Correct",
    "grade: incorrect",
    "The answer matches.\n\nGRADE: C",
    "GRADE: C\nGRADE: I",
    "GRADE: I\nGRADE: C",
    "GRADE: C\nFinal grade: I",
    "GRADE: C\nFinal grade: C",
    "GRADE: _C_",
    "GRADE: C.",
    "GRADE: X",
    "GRADE: CI",
    "GRADE: P",
    "GRADE: Partial",
    "no verdict here",
    "",
    "GRADE:",
    "GRADE: c",
    "**GRADE: C**",
    "GRADE: Incorrect\n\nGRADE: Correct",
    "the grade: C",
)
TEMPLATES = ("battle", "closed_q_a", "factuality", "humor", "possible", "security", "sql", "summary", "translation")
TEMPLATE_REPLIES = ("Yes", "no", "(A)", "A", "B.", "  'C'  ", "", "\n\nD\n", "1", "2", "Unsure")
#: Every placeholder any of the nine templates uses.
FIELDS = {
    "instructions": "<instructions>",
    "output": "<output>",
    "expected": "<expected>",
    "input": "<input>",
    "criteria": "<criteria>",
    "response": "<response>",
    "language": "<language>",
    "sql": "<sql>",
    "context": "<context>",
    "question": "<question>",
}


def _normalise(text: str, aliases: dict[str, str], tmp: Path) -> str:
    def alias(match: re.Match[str]) -> str:
        return aliases.setdefault(match.group(0), f"{match.group(1)}_{len(aliases) + 1}")

    return _RUN_ID.sub(alias, text.replace(str(tmp), "<tmp>"))


def _dumps(value: Any) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False) + "\n"


def _score(score: contracts.Score) -> dict[str, Any]:
    return dataclasses.asdict(score)


def _scores(home: Path, run: str) -> list[list[Any]]:
    rows = query(
        home,
        "SELECT traces.item_id, traces.repeat_index, scores.scorer_id, scores.scorer_version, scores.value, scores.explanation,"
        " scores.judge_model, scores.judge_prompt_sha256, scores.position_swapped"
        " FROM scores JOIN traces USING (trace_id) WHERE traces.run_id = ?",
        run,
    )
    return sorted([list(row) for row in rows], key=lambda row: [str(cell) for cell in row])


def _pure() -> dict[str, str]:
    out: dict[str, str] = {}
    out["scorers.json"] = _dumps(
        {name: [[output, target, _score(scorer(contracts.ScoredTrace("t", "s", "i", 0, "q", output, None, "ok"), target))] for output, target in CASES] for name, scorer in SCORERS.items()}
    )
    out["judge_prompts.json"] = _dumps([[*parts, contracts.judge_prompt(*parts)] for parts in PROMPTS])
    out["judge_scores.json"] = _dumps([[reply, _score(contracts.judge_score(reply))] for reply in REPLIES])
    out["versions.json"] = _dumps({"LIFTED_VERSION": contracts.LIFTED_VERSION, "JUDGE_PROMPT_SHA256": contracts.JUDGE_PROMPT_SHA256})
    templates: dict[str, Any] = {}
    for name in TEMPLATES:
        template = judge.load_template(name)
        fields = {field: FIELDS[field] for field in re.findall(r"\{\{\{?([a-zA-Z_]+)\}?\}\}", template.prompt)}
        templates[name] = {
            "prompt": template.prompt,
            "choice_scores": dict(template.choice_scores),
            "rendered": judge.render_template(template, **fields),
            "choices": [[reply, judge.template_choice(template, reply)] for reply in TEMPLATE_REPLIES],
        }
    for name, kwargs in (("nope", {}), ("battle", {"instructions": "x"})):
        try:
            if kwargs:
                judge.render_template(judge.load_template(name), **kwargs)
            else:
                judge.load_template(name)
        except ValueError as exc:
            templates[f"error:{name}"] = str(exc)
    out["templates.json"] = _dumps(templates)
    return out


def produce(tmp: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Every covered output, by golden name, built from scratch under ``tmp``."""

    monkeypatch.syspath_prepend(str(FIXTURES / GIG))
    monkeypatch.setattr(eval_run, "_package_dir", lambda name: PACKAGE if name == GIG else None)
    importlib.import_module("gig_eval_fixture")
    try:
        return _produce(tmp, monkeypatch)
    finally:
        for name in [name for name in sys.modules if name.split(".")[0] == "gig_eval_fixture"]:
            sys.modules.pop(name)


def _gig(home: Path) -> GigContext:
    make_home(home)
    return GigContext(home, GIG, MANIFEST, logging.getLogger("gigai.gig.eval-fixture"))


def _produce(tmp: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    out = _pure()
    aliases: dict[str, str] = {}

    # validate-judge with --swap: the scoring prompt for every labelled trace and Battle for every pair.
    home = tmp / "validate" / "home"
    gig = _gig(home)
    traces = write_answer_runs(gig, 4)
    labels = labels_jsonl(tmp / "validate" / "labels.jsonl", traces, unknown=2)
    with pytest.MonkeyPatch.context() as patch:
        prompts = fake_judge(patch)
        result = CliRunner().invoke(judge.validate_judge_command, ["--step", "judge", "--against", str(labels), "--swap"], obj=gig, catch_exceptions=False)
    rows = [list(row) for row in validations(home)]
    out["validate_judge.txt"] = f"exit {result.exit_code}\n--- output ---\n{result.output}--- rows ---\n{_dumps(rows)}--- prompts ---\n" + "".join(f"[{n}]\n{prompt}\n" for n, prompt in enumerate(prompts))

    # eval run + rescore over solve (match and the fixture's pattern scorer), then a judge-scored answer run.
    home = tmp / "run" / "home"
    gig = _gig(home)
    lines = eval_run.execute(gig, "solve", "ci")
    run = lines[0].split()[1].rstrip(":")
    before = _scores(home, run)
    again = eval_run.rescore(gig, run)
    out["eval_run_solve.json"] = _dumps({"run": lines, "scores": before, "rescore": again, "scores_after_rescore": _scores(home, run)})
    validate(home, kappa=0.8)
    lines = eval_run.execute(gig, "answer", "ci")
    run = lines[0].split()[1].rstrip(":")
    out["eval_run_answer.json"] = _dumps({"run": lines, "scores": _scores(home, run)})
    return {name: _normalise(text, aliases, tmp) for name, text in out.items()}


@pytest.fixture(scope="module")
def produced(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, str]]:
    with pytest.MonkeyPatch.context() as monkeypatch:
        yield produce(tmp_path_factory.mktemp("identity"), monkeypatch)


def test_every_golden_is_produced_and_nothing_else(produced: dict[str, str]) -> None:
    assert sorted(produced) == sorted(NAMES)
    assert sorted(path.name for path in GOLDEN.iterdir()) == sorted(NAMES)


@pytest.mark.parametrize("name", NAMES)
def test_output_is_byte_identical_to_0_3_6(produced: dict[str, str], name: str) -> None:
    assert produced[name] == (GOLDEN / name).read_text(encoding="utf-8")


def write_goldens() -> None:
    with tempfile.TemporaryDirectory() as scratch, pytest.MonkeyPatch.context() as monkeypatch:
        outputs = produce(Path(scratch), monkeypatch)
    GOLDEN.mkdir(parents=True, exist_ok=True)
    for name, text in outputs.items():
        (GOLDEN / name).write_text(text, encoding="utf-8")
    print(f"wrote {len(outputs)} goldens to {GOLDEN} from gigai at {Path(contracts.__file__).resolve().parents[2]}")


if __name__ == "__main__":
    if sys.argv[1:] != ["--write"]:
        raise SystemExit("usage: python -m tests.behaviors.evals.test_g4b_identity --write")
    write_goldens()
