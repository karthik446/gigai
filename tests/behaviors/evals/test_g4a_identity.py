"""Every output a statistic reaches is byte-identical to gigai 0.3.6's (G4a: ``gigai_core.stats`` replaced
``gigai.evals.stats``).

The goldens under ``tests/fixtures/evals/identity/`` were generated **once from the 0.3.6 base worktree** (the tree
at ``fa1c3618``, before the swap), not from this tree, with this module's own generator; this tree must reproduce
them byte for byte. Covered: ``eval compare`` JSON (``json.dumps`` without ``sort_keys``, so the key order of the
dicts ``measure`` builds is checked too) and text for a k = 1 pair, a k = 2 pair (noise bound) and ``--correction
bh``; ``eval gate`` for the ci, release (pass and fail) and upgrade (variance components) suites with exit codes;
``eval report`` text and JSON; ``report.summarise``; an ``ablate`` Holm family; ``canary_verdict`` and
``noise_gate``; ``judge.agreement`` (the kappa path of ``validate_judge``).

Generator (repo root; the base worktree's ``src`` first on the path so ``gigai`` is 0.3.6 while ``tests`` is this tree)::

    PYTHONPATH=/private/tmp/g4a-base/src .venv/bin/python -m tests.behaviors.evals.test_g4a_identity --write

Run ids are uuids and tmp paths differ per run: both are replaced by stable placeholders before comparison.

The goldens were written on macOS arm64. A float that goes through ``math.pow`` or ``log`` (the MDE bisection) differs
in the 16th-17th digit on Linux, for gigai 0.3.6 itself too (0.3.6 and gigai-core 0.1.0 both print
0.7019046756344691 there, 0.7019046756344689 on macOS; CI run 46539480486, 2026-11-30). So the comparison rounds every
float literal to 12 significant digits: a changed formula, rounding rule or key order still fails.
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

from gigai.adapters.deterministic import DeterministicAdapter
from gigai.evals import ablate as eval_ablate
from gigai.evals import base, compare, gates, judge, report
from gigai.evals import run as eval_run
from gigai.sdk import GigContext
from tests.behaviors.evals import test_compare
from tests.behaviors.evals.test_compare import ACC_A, ACC_B, CLUSTERS, ITEMS, MARKER, MATCH, SCORE_A, SCORE_B, fake_run
from tests.behaviors.evals.test_run import GIG, PACKAGE
from tests.behaviors.gigs.test_loader import FIXTURES, _add_fixture, _run
from tests.behaviors.sdk.test_ctx_model import MANIFEST, make_home

GOLDEN = Path(__file__).resolve().parents[2] / "fixtures" / "evals" / "identity"
PREREG = Path(__file__).resolve().parents[2] / "fixtures" / "evals" / "prereg.toml"
NAMES = (
    "compare_k1.json",
    "compare_k1.txt",
    "compare_k1_bh.json",
    "compare_k2.json",
    "compare_k2.txt",
    "gate_ci.txt",
    "gate_release.txt",
    "gate_upgrade.txt",
    "report_summarise.json",
    "ablate.json",
    "ablate.txt",
    "base_gates.json",
    "judge_agreement.json",
    "cli_gate_release_refused.txt",
    "cli_compare_json.txt",
    "cli_compare_text.txt",
    "cli_gate_ci.txt",
    "cli_gate_release_pass.txt",
    "cli_gate_release_fail.txt",
    "cli_report_text.txt",
    "cli_report_json.txt",
)
_RUN_ID = re.compile(r"\b(run|trace|score)_[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")
#: k = 2 scores: match flips once on r04-r06 between repeats, the marker moves by item and repeat.
ACC_A2 = {item: [v[0], 0.0 if 3 <= n < 6 else v[0]] for n, (item, v) in enumerate(ACC_A.items())}
ACC_B2 = {item: [v[0], 1.0 if 3 <= n < 6 else v[0]] for n, (item, v) in enumerate(ACC_B.items())}
SCORE_A2 = {item: [0.5, 0.5 + 0.02 * (n % 3)] for n, item in enumerate(ITEMS)}
SCORE_B2 = {item: [0.5 + 0.05 * (n % 4), 0.55 + 0.03 * (n % 5)] for n, item in enumerate(ITEMS)}
AGREEMENT_PAIRS = {
    "mixed": [(1, 1), (1, 0), (0, 0), (0, 1), (1, 1), (1, 1), (0, 0), (0, 0), (1, 1), (0, 1), (1, 0), (1, 1)],
    "perfect": [(1, 1), (0, 0), (1, 1), (0, 0), (1, 1)],
    "one_category": [(1, 1), (1, 1), (1, 1), (1, 1)],
    "all_disagree": [(1, 0), (0, 1), (1, 0), (0, 1)],
    "empty": [],
}


def _normalise(text: str, aliases: dict[str, str], tmp: Path) -> str:
    def alias(match: re.Match[str]) -> str:
        return aliases.setdefault(match.group(0), f"{match.group(1)}_{len(aliases) + 1}")

    return _RUN_ID.sub(alias, text.replace(str(tmp), "<tmp>"))


def _cli(tmp: Path, site: Path, home: Path, *argv: str) -> str:
    done = _run(tmp, site, GIG, "eval", *argv, env_extra={"GIGAI_HOME": str(home)})
    return f"exit {done.returncode}\n--- stdout ---\n{done.stdout}--- stderr ---\n{done.stderr}"


def _dumps(value: Any) -> str:
    return json.dumps(value, indent=2) + "\n"


def _gig(home: Path) -> GigContext:
    make_home(home)
    return GigContext(home, GIG, MANIFEST, logging.getLogger("gigai.gig.eval-fixture"))


def produce(tmp: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Every covered output, by golden name, built from scratch under ``tmp``."""

    monkeypatch.syspath_prepend(str(FIXTURES / GIG))
    monkeypatch.setattr(eval_run, "_package_dir", lambda name: PACKAGE if name == GIG else None)
    importlib.import_module("gig_eval_fixture")
    monkeypatch.setattr(test_compare, "_STAMP", iter(range(100_000)))  # the run stamps restart, whatever ran before
    try:
        return _produce(tmp, monkeypatch)
    finally:
        for name in [name for name in sys.modules if name.split(".")[0] == "gig_eval_fixture"]:
            sys.modules.pop(name)


def _produce(tmp: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    out: dict[str, str] = {}
    aliases: dict[str, str] = {}
    home = tmp / "home"
    gig = _gig(home)
    site = tmp / "site"
    _add_fixture(site, GIG)

    # compare: k = 1 (McNemar + Wilcoxon, Holm and BH), k = 2 (noise bound).
    a1 = fake_run(home, {MATCH: ACC_A, MARKER: SCORE_A})
    b1 = fake_run(home, {MATCH: ACC_B, MARKER: SCORE_B})
    k1 = compare.compare(gig, a1, b1)
    out["compare_k1.json"] = _dumps(k1)
    out["compare_k1.txt"] = "\n".join(compare.report(k1)) + "\n"
    out["compare_k1_bh.json"] = _dumps(compare.compare(gig, a1, b1, correction="bh"))
    a2 = fake_run(home, {MATCH: ACC_A2, MARKER: SCORE_A2})
    b2 = fake_run(home, {MATCH: ACC_B2, MARKER: SCORE_B2})
    k2 = compare.compare(gig, a2, b2)
    out["compare_k2.json"] = _dumps(k2)
    out["compare_k2.txt"] = "\n".join(compare.report(k2)) + "\n"
    out["cli_compare_json.txt"] = _cli(tmp, site, home, "compare", a1, b1, "--json")
    out["cli_compare_text.txt"] = _cli(tmp, site, home, "compare", a2, b2)

    # gates: ci (snapshot replay), release (pass on the pair, fail once the newest run regresses), upgrade (k = 2).
    failures: list[str] = []
    out["gate_ci.txt"] = "\n".join(gates.apply(gig, "ci", None, failures)) + f"\nfailures {failures!r}\n"
    out["cli_gate_ci.txt"] = _cli(tmp, site, home, "gate", "--suite", "ci")
    failures = []
    out["gate_release.txt"] = "\n".join(gates.apply(gig, "release", "solve", failures)) + f"\nfailures {failures!r}\n"
    out["cli_gate_release_pass.txt"] = _cli(tmp, site, home, "gate", "--suite", "release", "--step", "solve")
    doubled_a = {MATCH: {i: v * 2 for i, v in ACC_A.items()}}
    doubled_b = {MATCH: {i: v * 2 for i, v in ACC_B.items()}}
    fake_run(home, doubled_a, suite="upgrade")
    fake_run(home, doubled_b, suite="upgrade", model="deterministic-b")
    failures = []
    out["gate_upgrade.txt"] = "\n".join(gates.apply(gig, "upgrade", "solve", failures)) + f"\nfailures {failures!r}\n"

    # report: every run so far, text and JSON, and the summary dict as built.
    out["cli_report_text.txt"] = _cli(tmp, site, home, "report")
    out["cli_report_json.txt"] = _cli(tmp, site, home, "report", "--json")
    values = {item: [v for v in SCORE_B2[item]] for item in ITEMS}
    out["report_summarise.json"] = _dumps(
        [report.summarise(values, CLUSTERS), report.summarise({i: ACC_B[i] for i in ITEMS}, CLUSTERS), report.summarise(values, {i: i for i in ITEMS})]
    )

    # the release gate fails once the newest release run falls back to the baseline's k = 2 scores (exit 1), then
    # refuses to pair a k = 1 run with it (exit 2)
    fake_run(home, {MATCH: ACC_A2, MARKER: SCORE_A2})
    out["cli_gate_release_fail.txt"] = _cli(tmp, site, home, "gate", "--suite", "release")
    fake_run(home, {MATCH: ACC_A, MARKER: SCORE_A})
    out["cli_gate_release_refused.txt"] = _cli(tmp, site, home, "gate", "--suite", "release")

    # ablate: three offline runs over temperature in their own home, Holm over the registered pairs.
    invoke = DeterministicAdapter.invoke

    def sensitive(self: DeterministicAdapter, request: Any) -> Any:
        result = invoke(self, request)
        return dataclasses.replace(result, output_text="ANSWER: -1") if request.temperature == 1.0 else result

    monkeypatch.setattr(DeterministicAdapter, "invoke", sensitive)
    ablated = eval_ablate.ablate(_gig(tmp / "ablate-home"), ["temperature"], "ofat", PREREG)
    out["ablate.json"] = _dumps(ablated["comparisons"])
    out["ablate.txt"] = "\n".join(eval_ablate.report(ablated)) + "\n"

    # base.py gates b and c, judge.agreement (validate_judge's kappa).
    rows = [(f"set{n % 2}", [1.0 if n % 3 else 0.0, 1.0 if n % 4 else 0.0, 1.0 if n % 5 else 0.0]) for n in range(12)]
    out["base_gates.json"] = _dumps(
        {
            "canary_drop": base.canary_verdict("drop", [1.0] * 8 + [0.0] * 4, [1.0] * 2 + [0.0] * 10, min_drop=10.0, max_p=0.05),
            "canary_flat": base.canary_verdict("flat", [1.0, 0.0, 1.0, 1.0], [1.0, 0.0, 1.0, 1.0], min_drop=10.0, max_p=0.05),
            "canary_empty": base.canary_verdict("empty", [], [], min_drop=10.0, max_p=0.05),
            "noise": base.noise_gate(rows, max_sd_points=5.0, max_flip_rate=0.2),
            "noise_one_repeat": base.noise_gate([(n, [v[0]]) for n, v in rows], max_sd_points=5.0, max_flip_rate=0.2),
        }
    )
    out["judge_agreement.json"] = _dumps({name: judge.agreement(pairs) for name, pairs in AGREEMENT_PAIRS.items()})
    return {name: _normalise(text, aliases, tmp) for name, text in out.items()}


@pytest.fixture(scope="module")
def produced(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, str]]:
    with pytest.MonkeyPatch.context() as monkeypatch:
        yield produce(tmp_path_factory.mktemp("identity"), monkeypatch)


def test_every_golden_is_produced_and_nothing_else(produced: dict[str, str]) -> None:
    assert sorted(produced) == sorted(NAMES)
    assert sorted(path.name for path in GOLDEN.iterdir()) == sorted(NAMES)


_FLOAT = re.compile(r"-?\d+\.\d+(?:[eE][+-]?\d+)?")


def _to_12_digits(text: str) -> str:
    return _FLOAT.sub(lambda match: f"{float(match.group()):.12g}", text)


@pytest.mark.parametrize("name", NAMES)
def test_output_is_byte_identical_to_0_3_6(produced: dict[str, str], name: str) -> None:
    assert _to_12_digits(produced[name]) == _to_12_digits((GOLDEN / name).read_text(encoding="utf-8"))


def write_goldens() -> None:
    with tempfile.TemporaryDirectory() as scratch, pytest.MonkeyPatch.context() as monkeypatch:
        outputs = produce(Path(scratch), monkeypatch)
    GOLDEN.mkdir(parents=True, exist_ok=True)
    for name, text in outputs.items():
        (GOLDEN / name).write_text(text, encoding="utf-8")
    print(f"wrote {len(outputs)} goldens to {GOLDEN} from gigai at {Path(compare.__file__).resolve().parents[2]}")


if __name__ == "__main__":
    if sys.argv[1:] != ["--write"]:
        raise SystemExit("usage: python -m tests.behaviors.evals.test_g4a_identity --write")
    write_goldens()
