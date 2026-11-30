"""G2: ``CoreBudget`` meters exactly as ``steps.call`` does, over an unchanged ``GigBudget``.

The parity test drives one ten-call sequence twice: once with the reserve/settle calls ``steps.call`` makes on a
``GigBudget`` (its lines are mirrored here, not imported: the real ``steps.call`` needs a non-deterministic target
and a transport), once through core's ``budgeted`` wrapper over ``CoreBudget`` on a second home. The two
``spend.json`` files must be byte-identical and the run ledgers equal.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
import json
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest
from gigai.sdk.budget import BudgetExhausted, ClickCapExceeded, GigBudget, PriceUnknownError, SpendFileError
from gigai.sdk.core_budget import CoreBudget, RequestView
from gigai_core.budget import BudgetExceeded, CallCapExceeded, Reservation, budgeted
from gigai_core.providers import (
    CallSettings,
    Capability,
    ModelRequest,
    ModelResult,
    ProviderIdentity,
    TokenUsage,
    Turn,
)

PRICES = Path(__file__).resolve().parents[2] / "fixtures" / "budget" / "prices.json"
GIG = "core-budget-gig"
MANIFEST = {
    "keys": [
        {
            "service": "openrouter",
            "env": "OPENROUTER_API_KEY",
            "required": False,
            "alias": "core-budget",
            "spend_cap": {"usd_per_day": 1.0, "usd_per_run": 0.25, "calls_per_day": 20},
        }
    ]
}
MODEL = "fake/model-1"
SETTINGS = CallSettings(model=MODEL, max_output_tokens=64)
NOW = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture(autouse=True)
def no_price_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    """A missing ``prices.json`` must never reach the network from these tests."""

    def refuse(*args: object, **kwargs: object) -> object:
        raise AssertionError("fetch_prices was called")

    monkeypatch.setattr("gigai.sdk.budget.fetch_prices", refuse)


def _home(tmp_path: Path, name: str, *, prices: bool = True) -> Path:
    home = tmp_path / name
    (home / "gigs" / GIG).mkdir(parents=True)
    if prices:
        payload = json.loads(PRICES.read_text(encoding="utf-8"))
        payload["fetched_at"] = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        (home / "prices.json").write_text(json.dumps(payload), encoding="utf-8")
    return home


def _target(request: ModelRequest) -> SimpleNamespace:
    return SimpleNamespace(model=request.settings.model, max_output_tokens=request.settings.max_output_tokens)


def _request(prompt: str = "xxxx", *, system: str | None = None, earlier: Sequence[Turn] = ()) -> ModelRequest:
    turns: list[Turn] = [Turn(role="system", content=system)] if system else []
    turns.extend(earlier)
    turns.append(Turn(role="user", content=prompt))
    return ModelRequest(settings=SETTINGS, turns=tuple(turns))


def _result(cost_status: str, cost_usd: float | None) -> ModelResult:
    return ModelResult(
        text="answer",
        finish_reason="stop",
        resolved_model=MODEL,
        usage=TokenUsage(input_tokens=None, output_tokens=None, total_tokens=None),
        cost_status=cost_status,  # type: ignore[arg-type]
        cost_usd=cost_usd,
        latency_ms=1,
        started_at=NOW,
        completed_at=NOW,
    )


class _Outcome:
    """What one call of the sequence returns: a result, or an exception the provider raises."""

    def __init__(self, cost_status: str = "unavailable", cost_usd: float | None = None, *, fails: bool = False) -> None:
        self.cost_status = cost_status
        self.cost_usd = cost_usd
        self.fails = fails


class _Provider:
    """A core ``ModelProvider`` answering with one scripted outcome."""

    identity = ProviderIdentity(provider="scripted", endpoint="scripted", adapter="tests.scripted:1")
    capabilities: frozenset[Capability] = frozenset({"text"})

    def __init__(self, outcome: _Outcome) -> None:
        self.outcome = outcome

    def invoke(self, request: ModelRequest, *, cancel: threading.Event | None = None) -> ModelResult:
        if self.outcome.fails:
            raise RuntimeError("the call failed")
        return _result(self.outcome.cost_status, self.outcome.cost_usd)

    def close(self) -> None:
        pass


# The ten-call sequence: (per-click cap, outcome).
SEQUENCE: tuple[tuple[float | None, _Outcome], ...] = (
    (0.01, _Outcome("provider_reported", 0.002)),
    (None, _Outcome("unavailable", None)),
    (0.01, _Outcome("derived", 0.001)),
    (0.001, _Outcome("provider_reported", 0.0001)),  # over the cap: refused before the call
    (None, _Outcome("provider_reported", 0.0005)),
    (0.01, _Outcome(fails=True)),  # the estimate stays charged
    (None, _Outcome(fails=True)),
    (0.01, _Outcome("provider_reported", 0.0)),
    (0.01, _Outcome("unavailable", None)),
    (None, _Outcome("provider_reported", 0.003)),
)


def _steps_call_metering(budget: GigBudget, request: ModelRequest, cap: float | None, outcome: _Outcome) -> None:
    """``steps.call``'s own budget calls (``src/gigai/steps.py`` lines 436-449), verbatim in their order."""

    target = _target(request)
    estimate: float | None = None
    metered = cap is not None or budget.key is not None
    if metered:
        if cap is not None:
            estimate = budget.estimate(RequestView.of(request), target)
        budget.reserve(estimate or 0.0, cap_usd=cap)
    if outcome.fails:
        raise RuntimeError("the call failed")
    result = _result(outcome.cost_status, outcome.cost_usd)
    if metered:
        budget.settle(estimate or 0.0, result.cost_usd if result.cost_status == "provider_reported" else None)


def _parity(tmp_path: Path, manifest: dict[str, object], sequence: Sequence[tuple[float | None, _Outcome]]) -> tuple[GigBudget, CoreBudget, list[type[BaseException]], list[type[BaseException]]]:
    """``sequence`` once through ``steps.call``'s lines on home ``steps``, once through core's ``budgeted`` on home ``core``."""

    steps_budget = GigBudget.for_gig(_home(tmp_path, "steps"), GIG, manifest)
    core_budget = CoreBudget(GigBudget.for_gig(_home(tmp_path, "core"), GIG, manifest), target_for=_target)
    steps_errors: list[type[BaseException]] = []
    core_errors: list[type[BaseException]] = []
    for index, (cap, outcome) in enumerate(sequence):
        request = _request(f"question {index}")
        try:
            _steps_call_metering(steps_budget, request, cap, outcome)
        except (BudgetExhausted, RuntimeError) as exc:
            steps_errors.append(type(exc))
        try:
            budgeted(_Provider(outcome), core_budget, cap_usd=cap).invoke(request)
        except (BudgetExceeded, RuntimeError) as exc:
            core_errors.append(type(exc))
    assert (steps_budget.run.usd, steps_budget.run.model_calls) == (core_budget.budget.run.usd, core_budget.budget.run.model_calls)
    return steps_budget, core_budget, steps_errors, core_errors


def _spend_files(tmp_path: Path) -> tuple[Path, Path]:
    return tmp_path / "steps" / "gigs" / GIG / "spend.json", tmp_path / "core" / "gigs" / GIG / "spend.json"


def test_parity_with_steps_call_over_ten_calls(tmp_path: Path) -> None:
    steps_budget, core_budget, steps_errors, core_errors = _parity(tmp_path, MANIFEST, SEQUENCE)
    assert steps_errors == [ClickCapExceeded, RuntimeError, RuntimeError]
    assert core_errors == [CallCapExceeded, RuntimeError, RuntimeError]
    steps_file, core_file = _spend_files(tmp_path)
    assert steps_file.read_bytes() == core_file.read_bytes()
    spent = json.loads(steps_file.read_text(encoding="utf-8"))
    assert spent["calls"] == 9, "every reservation charged a call, failed calls included; only the over-cap one never reached the ledger"
    assert spent["usd"] > 0
    assert steps_budget.run.model_calls == 9 and core_budget.budget.run.model_calls == 9


def test_parity_on_a_key_less_manifest_meters_only_the_capped_calls(tmp_path: Path) -> None:
    """Without a key ``steps.call`` meters a call only under a per-call cap; the uncapped ones leave no trace."""

    steps_budget, core_budget, steps_errors, core_errors = _parity(tmp_path, {"keys": []}, SEQUENCE)
    assert steps_budget.key is None
    assert steps_errors == [ClickCapExceeded, RuntimeError, RuntimeError]
    assert core_errors == [CallCapExceeded, RuntimeError, RuntimeError]
    steps_file, core_file = _spend_files(tmp_path)
    assert steps_file.read_bytes() == core_file.read_bytes()
    assert json.loads(steps_file.read_text(encoding="utf-8"))["calls"] == 5, "the five capped calls that passed the cap; the uncapped four are unmetered"
    assert steps_budget.run.model_calls == 5 and core_budget.budget.run.model_calls == 5


def test_parity_on_a_key_less_manifest_without_caps_writes_nothing(tmp_path: Path) -> None:
    uncapped = tuple((None, outcome) for _, outcome in SEQUENCE) + ((None, _Outcome("provider_reported", 0.004)),)
    steps_budget, core_budget, _, _ = _parity(tmp_path, {"keys": []}, uncapped)
    steps_file, core_file = _spend_files(tmp_path)
    assert not steps_file.exists() and not core_file.exists()
    assert (steps_budget.run.usd, steps_budget.run.model_calls) == (0.0, 0)
    assert (core_budget.budget.run.usd, core_budget.budget.run.model_calls) == (0.0, 0)


def test_a_free_target_is_never_metered(tmp_path: Path) -> None:
    home = _home(tmp_path, "home")
    budget = CoreBudget(GigBudget.for_gig(home, GIG, MANIFEST), target_for=lambda request: SimpleNamespace(model="fixture-v1", max_output_tokens=64, free=True))
    for cap in (None, 0.01):
        reservation = budget.reserve(_request(), cap_usd=cap)
        assert reservation == Reservation(estimate_usd=0.0, calls=0)
        budget.settle(reservation, _result("provider_reported", 0.004))
    assert not (home / "gigs" / GIG / "spend.json").exists()
    assert (budget.budget.run.usd, budget.budget.run.model_calls) == (0.0, 0)


def test_settle_only_a_provider_reported_cost_replaces_the_estimate(tmp_path: Path) -> None:
    budget = CoreBudget(GigBudget.for_gig(_home(tmp_path, "home"), GIG, MANIFEST), target_for=_target)
    reservation = budget.reserve(_request(), cap_usd=0.01)
    assert reservation == Reservation(estimate_usd=0.00321)
    assert budget.budget.run.usd == 0.00321
    budget.settle(reservation, _result("derived", 0.0001))
    assert budget.budget.run.usd == 0.00321, "a derived cost keeps the estimate"
    budget.settle(reservation, None)
    assert budget.budget.run.usd == 0.00321, "a failed call keeps the estimate"
    budget.settle(reservation, _result("provider_reported", 0.0001))
    assert budget.budget.run.usd == 0.0001


def test_reserve_without_a_cap_estimates_nothing_and_needs_no_price_table(tmp_path: Path) -> None:
    home = _home(tmp_path, "home", prices=False)
    budget = CoreBudget(GigBudget.for_gig(home, GIG, MANIFEST), target_for=_target)
    assert budget.reserve(_request()) == Reservation(estimate_usd=0.0)
    assert not (home / "prices.json").exists()
    assert budget.budget.run.model_calls == 1


def test_request_view_carries_prompt_system_messages_and_max_output_tokens() -> None:
    view = RequestView.of(_request("last", system="sys", earlier=(Turn(role="user", content="u1"), Turn(role="assistant", content="a1"))))
    assert view == RequestView(prompt="last", system="sys", messages=({"role": "user", "content": "u1"}, {"role": "assistant", "content": "a1"}), max_output_tokens=64)
    assert RequestView.of(_request("only")) == RequestView(prompt="only", system=None, messages=(), max_output_tokens=64)


def test_estimate_counts_system_and_earlier_turns(tmp_path: Path) -> None:
    budget = CoreBudget(GigBudget.for_gig(_home(tmp_path, "home"), GIG, MANIFEST), target_for=_target)
    plain = budget.estimate(_request("x" * 4))
    longer = budget.estimate(_request("x" * 4, system="s" * 4, earlier=(Turn(role="user", content="u" * 4),)))
    assert longer == pytest.approx(plain + 2 * 0.00001)


@pytest.mark.parametrize(
    ("cap", "expected", "fragment"),
    [
        (0.001, CallCapExceeded, "estimated $0.0032 > cap $0.0010"),
        (0.01, BudgetExceeded, "does not fit the remaining"),
    ],
)
def test_refusals_become_core_errors_chained_to_gigais(tmp_path: Path, cap: float, expected: type[BudgetExceeded], fragment: str) -> None:
    gig = GigBudget.for_gig(_home(tmp_path, "home"), GIG, MANIFEST)
    budget = CoreBudget(gig, target_for=_target)
    if expected is BudgetExceeded:
        gig.charge(0.249)  # 0.001 of the 0.25 per run remains
    with pytest.raises(expected) as caught:
        budget.reserve(_request(), cap_usd=cap)
    assert fragment in str(caught.value)
    assert isinstance(caught.value.__cause__, BudgetExhausted)
    assert gig.run.model_calls == (1 if expected is BudgetExceeded else 0), "nothing was charged by the refusal"


def test_an_unknown_price_is_budget_exceeded(tmp_path: Path) -> None:
    budget = CoreBudget(GigBudget.for_gig(_home(tmp_path, "home"), GIG, MANIFEST), target_for=lambda request: SimpleNamespace(model="fake/unpriced", max_output_tokens=64))
    with pytest.raises(BudgetExceeded) as caught:
        budget.reserve(_request(), cap_usd=1.0)
    assert isinstance(caught.value.__cause__, PriceUnknownError)


def test_plan_refuses_an_unpriced_model_under_a_usd_cap(tmp_path: Path) -> None:
    budget = CoreBudget(GigBudget.for_gig(_home(tmp_path, "home"), GIG, MANIFEST), target_for=lambda request: SimpleNamespace(model="fake/unpriced", max_output_tokens=64))
    with pytest.raises(BudgetExceeded, match="no price for model 'fake/unpriced'") as caught:
        budget.plan([_request()])
    assert isinstance(caught.value.__cause__, PriceUnknownError)


def test_plan_counts_a_free_target_as_zero_without_a_price(tmp_path: Path) -> None:
    budget = CoreBudget(GigBudget.for_gig(_home(tmp_path, "home"), GIG, MANIFEST), target_for=lambda request: SimpleNamespace(model="fixture-v1", max_output_tokens=64, free=True))
    assert budget.plan([_request()] * 3) == 0.0
    budget = CoreBudget(GigBudget.for_gig(_home(tmp_path, "other"), GIG, MANIFEST), target_for=lambda request: SimpleNamespace(model="fixture-v1", max_output_tokens=64, free=False))
    with pytest.raises(BudgetExceeded):
        budget.plan([_request()])


def test_an_unreadable_spend_file_is_budget_exceeded(tmp_path: Path) -> None:
    home = _home(tmp_path, "home")
    (home / "gigs" / GIG / "spend.json").write_text("{not json", encoding="utf-8")
    budget = CoreBudget(GigBudget.for_gig(home, GIG, MANIFEST), target_for=_target)
    with pytest.raises(BudgetExceeded) as caught:
        budget.reserve(_request())
    assert isinstance(caught.value.__cause__, SpendFileError)


def test_plan_sums_estimates_and_charges_nothing(tmp_path: Path) -> None:
    home = _home(tmp_path, "home")
    budget = CoreBudget(GigBudget.for_gig(home, GIG, MANIFEST), target_for=_target)
    assert budget.plan([_request(), _request()]) == pytest.approx(2 * 0.00321)
    assert not (home / "gigs" / GIG / "spend.json").exists()
    assert budget.budget.run.model_calls == 0 and budget.budget.run.usd == 0.0


def test_plan_refuses_a_run_the_usd_cap_cannot_fit(tmp_path: Path) -> None:
    budget = CoreBudget(GigBudget.for_gig(_home(tmp_path, "home"), GIG, MANIFEST), target_for=_target)
    with pytest.raises(BudgetExceeded, match="does not fit the remaining"):
        budget.plan([_request()] * 100)  # 0.321 > the 0.25 per run


def test_plan_refuses_a_run_the_calls_cap_cannot_fit(tmp_path: Path) -> None:
    budget = CoreBudget(GigBudget.for_gig(_home(tmp_path, "home"), GIG, MANIFEST), target_for=_target)
    with pytest.raises(BudgetExceeded, match="21 calls do not fit the remaining 20"):
        budget.plan([_request()] * 21)


def test_plan_under_a_calls_only_cap_needs_no_price_table(tmp_path: Path) -> None:
    home = _home(tmp_path, "home", prices=False)
    manifest = {"keys": [{**MANIFEST["keys"][0], "spend_cap": {"calls_per_day": 2}}]}
    budget = CoreBudget(GigBudget.for_gig(home, GIG, manifest), target_for=_target)
    assert budget.plan([_request(), _request()]) == 0.0
    with pytest.raises(BudgetExceeded):
        budget.plan([_request()] * 3)
