"""G2: core's ``run`` over gigai's providers and budget, end to end, with no network and no real CLI.

A ``build_config`` home with the deterministic target, ``ProviderResolver`` for the provider and settings,
``CoreBudget`` over a ``GigBudget`` on that home, core's ``run`` for the loop. The adapter is never touched by a
run the budget refuses; a wall-time bound and a ``"length"`` stop both come out the core side with their names.
"""

from __future__ import annotations

from datetime import UTC, datetime
import json
from pathlib import Path
import threading
import time

import pytest
from gigai.adapters.factory import ModelAdapterBinding
from gigai.adapters.port import InvocationRequest, InvocationResult, NormalizedUsage
from gigai.adapters.providers import DeterministicProvider
from gigai.config import Endpoint, ModelTarget
from gigai.model_targets import ResolvedModelTarget
from gigai.provider_resolver import ProviderResolver
from gigai.sdk.budget import GigBudget
from gigai.sdk.core_budget import CoreBudget
from gigai.setup import build_config
from gigai_core.budget import BudgetExceeded
from gigai_core.dataset import Dataset, DatasetItem
from gigai_core.graders.lifted import includes, match
from gigai_core.providers import CallSettings, CallTimedOut, ModelRequest, Turn, bounded
from gigai_core.run import run
from gigai_core.trace import ModelSpan

PRICES = Path(__file__).resolve().parents[2] / "fixtures" / "budget" / "prices.json"
GIG = "seam-gig"
MANIFEST = {
    "keys": [
        {
            "service": "openrouter",
            "env": "OPENROUTER_API_KEY",
            "required": False,
            "alias": "seam",
            "spend_cap": {"usd_per_day": 1.0, "usd_per_run": 0.25, "calls_per_day": 20},
        }
    ]
}
ANSWERS = {f"question {n}": "yes" for n in range(10)}


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / "gigs" / GIG).mkdir(parents=True)
    payload = json.loads(PRICES.read_text(encoding="utf-8"))
    payload["fetched_at"] = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    (home / "prices.json").write_text(json.dumps(payload), encoding="utf-8")
    return home


def _resolver(home: Path) -> ProviderResolver:
    config = build_config(
        home_root=home,
        workpad_root=home / "workpads",
        editor_argv=("/usr/bin/true",),
        open_with_target=False,
        endpoints=(Endpoint("offline", "deterministic"),),
        model_targets=(ModelTarget("offline-default", "offline", "fixture-v1", ("text",), 64),),
    )
    return ProviderResolver(config, home_root=home, canned={"offline-default": ANSWERS})


def _budget(home: Path, manifest: dict[str, object] = MANIFEST) -> CoreBudget:
    return CoreBudget(GigBudget.for_gig(home, GIG, manifest), target_for=_resolver(home).target_for)


def _dataset(count: int) -> Dataset:
    items = [DatasetItem(id=f"item-{n}", cluster_id=f"cluster-{n}", prompt=f"question {n}", expected="yes") for n in range(count)]
    return Dataset.of("ten", items)


@pytest.fixture(autouse=True)
def no_price_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> object:
        raise AssertionError("fetch_prices was called")

    monkeypatch.setattr("gigai.sdk.budget.fetch_prices", refuse)


def test_run_over_the_deterministic_target_records_ten_samples_from_the_adapter(tmp_path: Path) -> None:
    home = _home(tmp_path)
    resolver = _resolver(home)
    provider = resolver.resolve("offline-default")
    budget = _budget(home)
    try:
        result = run(_dataset(10), provider, [includes(), match()], settings=resolver.settings_for("offline-default"), budget=budget, trace_dir=tmp_path / "traces")
    finally:
        provider.close()
    assert result.record.calls_made == 10
    assert [sample.outcome for sample in result.samples] == ["succeeded"] * 10
    assert result.values("includes") == {f"item-{n}": 1.0 for n in range(10)}
    for sample in result.samples:
        assert sample.output_text == "yes"
        (span,) = [span for span in sample.spans if isinstance(span, ModelSpan)]
        assert span.finish_reason == "stop"
        assert span.call.resolved_model == "fixture-v1"
        assert span.call.cost_status == "provider_reported" and span.call.cost_usd == 0.0, "the offline adapter's own report"
        assert span.call.latency_ms >= 0
        assert span.call.identity.adapter == "gigai.adapters.deterministic.DeterministicAdapter:1"
    assert budget.budget.run.model_calls == 0, "a deterministic target is unmetered, as in steps.call"
    assert not (home / "gigs" / GIG / "spend.json").exists()


def test_a_run_the_budget_cannot_fit_never_reaches_the_adapter(tmp_path: Path) -> None:
    home = _home(tmp_path)
    resolver = _resolver(home)
    provider = resolver.resolve("offline-default")
    port = provider.binding.port
    invocations: list[InvocationRequest] = []
    original = port.invoke

    def counting(request: InvocationRequest) -> InvocationResult:
        invocations.append(request)
        return original(request)

    port.invoke = counting  # type: ignore[method-assign]
    manifest = {"keys": [{**MANIFEST["keys"][0], "spend_cap": {"calls_per_day": 1}}]}
    with pytest.raises(BudgetExceeded, match="2 calls do not fit the remaining 1"):
        run(_dataset(2), provider, [includes()], settings=resolver.settings_for("offline-default"), budget=_budget(home, manifest))
    provider.close()
    assert invocations == []
    assert not (home / "gigs" / GIG / "spend.json").exists()


class _SlowPort:
    """An adapter port that answers after a wait longer than the caller's bound."""

    request_fields = frozenset({"text"})

    def __init__(self, delay_seconds: float) -> None:
        self.delay_seconds = delay_seconds

    def invoke(self, request: InvocationRequest) -> InvocationResult:
        time.sleep(self.delay_seconds)
        return _result("late")

    def close(self) -> None:
        pass


class _TruncatingPort:
    """An adapter port whose reply hit the output ceiling."""

    request_fields = frozenset({"text"})

    def invoke(self, request: InvocationRequest) -> InvocationResult:
        return _result("yes but", finish_reason="length")

    def close(self) -> None:
        pass


def _result(text: str, **fields: object) -> InvocationResult:
    return InvocationResult(
        status="success",
        output_text=text,
        resolved_model="fixture-v1",
        raw_usage={},
        normalized_usage=NormalizedUsage(input_tokens=1, output_tokens=2, total_tokens=3),
        cost_status="unavailable",
        **fields,  # type: ignore[arg-type]
    )


def _provider(port: object) -> DeterministicProvider:
    target = ResolvedModelTarget(ModelTarget("offline-default", "offline", "fixture-v1", ("text",), 64), Endpoint("offline", "deterministic"))
    return DeterministicProvider(ModelAdapterBinding(target, port))  # type: ignore[arg-type]


def _request() -> ModelRequest:
    return ModelRequest(settings=CallSettings(model="fixture-v1", max_output_tokens=64), turns=(Turn(role="user", content="question 0"),))


def test_a_wall_time_bound_over_a_slow_adapter_is_call_timed_out(tmp_path: Path) -> None:
    provider = bounded(_provider(_SlowPort(0.2)), 1)
    with pytest.raises(CallTimedOut) as caught:
        provider.invoke(_request(), cancel=threading.Event())
    assert caught.value.code == "model_call_timed_out"
    result = run(_dataset(1), provider, [includes()], settings=CallSettings(model="fixture-v1", max_output_tokens=64), budget=_budget(_home(tmp_path)))
    (sample,) = result.samples
    assert sample.outcome == "failed"
    assert sample.error is not None and sample.error.code == "model_call_timed_out"


def test_a_length_stop_reaches_the_model_span_and_the_model_result(tmp_path: Path) -> None:
    provider = _provider(_TruncatingPort())
    assert provider.invoke(_request()).finish_reason == "length"
    budget = _budget(_home(tmp_path))
    result = run(_dataset(1), provider, [includes()], settings=CallSettings(model="fixture-v1", max_output_tokens=64), budget=budget)
    (sample,) = result.samples
    (span,) = [span for span in sample.spans if isinstance(span, ModelSpan)]
    assert span.finish_reason == "length"
    assert sample.output_text == "yes but"
