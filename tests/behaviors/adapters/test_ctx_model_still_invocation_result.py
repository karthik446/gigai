"""G2: the gig-facing surface is untouched. ``ctx.model`` and ``steps.call`` still hand out ``InvocationResult``.

The home and gig are the ones ``tests/behaviors/sdk/test_ctx_model.py`` uses (deterministic targets, the
``eval-fixture`` gig importable from ``tests/fixtures/gigs``).
"""

from __future__ import annotations

from collections.abc import Iterator
import importlib
import logging
from pathlib import Path
import sys
import inspect

import pytest
import gigai.sdk
from gigai.adapters.port import InvocationResult
from gigai.sdk import GigContext
from gigai.steps import call
from gigai_core.providers import ModelProvider, ModelResult
from tests.behaviors.sdk.test_ctx_model import FIXTURES, GIG, MANIFEST, make_home


@pytest.fixture
def ctx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[GigContext]:
    home = tmp_path / "home"
    make_home(home)
    monkeypatch.syspath_prepend(str(FIXTURES / GIG))
    importlib.import_module("gig_eval_fixture")
    yield GigContext(home, GIG, MANIFEST, logging.getLogger("gigai.gig.eval-fixture"))
    sys.modules.pop("gig_eval_fixture", None)


def test_steps_call_and_ctx_model_still_return_invocation_result_by_annotation() -> None:
    import gigai.sdk.context
    import gigai.steps

    for function, module in ((call, gigai.steps), (GigContext.model, gigai.sdk.context)):
        assert inspect.signature(function).return_annotation == "InvocationResult"
        assert "adapters.port import InvocationResult" in inspect.getsource(module), "the annotation names the adapters' class"
    assert f"{InvocationResult.__module__}.{InvocationResult.__qualname__}" == "gigai.adapters.port.InvocationResult"


def test_ctx_model_on_a_deterministic_target_returns_invocation_result_not_model_result(ctx: GigContext) -> None:
    answer = ctx.model("answer", "2+2")
    assert isinstance(answer, InvocationResult)
    assert not isinstance(answer, ModelResult)
    assert answer.finish_reason == "stop"


def test_the_sdk_exports_no_core_provider_type() -> None:
    exported = {name: getattr(gigai.sdk, name) for name in gigai.sdk.__all__}
    assert ModelProvider not in exported.values() and ModelResult not in exported.values()
    assert not any(getattr(value, "__module__", "").startswith("gigai_core") for value in exported.values())
