"""G2: ``ProviderResolver`` turns a config.toml target into the matching core provider, and caches nothing."""

from __future__ import annotations

from pathlib import Path

import pytest
from gigai.adapters.deterministic import DeterministicAdapter
from gigai.adapters.providers import (
    AdapterProvider,
    ClaudeCLIProvider,
    CodexCLIProvider,
    DeterministicProvider,
    OllamaLocalProvider,
    OpenAIAPIProvider,
    OpenRouterAPIProvider,
)
from gigai.config import CredentialReference, Endpoint, GigAIConfig, ModelTarget
from gigai.model_targets import ModelTargetResolutionError
from gigai.provider_resolver import PricedTarget, ProviderResolver, UnknownTarget
from gigai.setup import build_config
from gigai_core.providers import CallSettings, ModelRequest, Turn


@pytest.fixture
def config(tmp_path: Path) -> GigAIConfig:
    """Six endpoints, one target each, plus a disabled one; no CLI, credential or socket is touched by resolving."""

    return build_config(
        home_root=tmp_path / "home",
        workpad_root=tmp_path / "workpads",
        editor_argv=("/usr/bin/true",),
        open_with_target=False,
        credentials=(
            CredentialReference("openrouter", "environment", "G2_FAKE_OPENROUTER_KEY"),
            CredentialReference("openai", "environment", "G2_FAKE_OPENAI_KEY"),
        ),
        endpoints=(
            Endpoint("offline", "deterministic"),
            Endpoint("claude", "claude_cli"),
            Endpoint("codex", "codex_cli"),
            Endpoint("openrouter", "openrouter_api", credential="openrouter"),
            Endpoint("openai", "openai_api", credential="openai"),
            Endpoint("ollama", "ollama_local", base_url="http://127.0.0.1:1"),
        ),
        model_targets=(
            ModelTarget("offline-default", "offline", "fixture-v1", ("text",), 64),
            ModelTarget("claude-t", "claude", "sonnet", ("text",), 128),
            ModelTarget("codex-t", "codex", "gpt-5", ("text",), 64),
            ModelTarget("openrouter-t", "openrouter", "fake/model-1", ("text",), 64),
            ModelTarget("openai-t", "openai", "gpt-4o-mini", ("text",), 64),
            ModelTarget(
                "ollama-t", "ollama", "llama3", ("text",), 64,
                model_digest="sha256:" + "c" * 64, context_tokens=4096, max_response_bytes=1024,
            ),
            ModelTarget("disabled-t", "offline", "fixture-v1", ("text",), 64, enabled=False),
        ),
    )


@pytest.fixture
def resolver(config: GigAIConfig, tmp_path: Path) -> ProviderResolver:
    return ProviderResolver(config, home_root=tmp_path / "home", executable_overrides={"claude": "/opt/bin/claude", "codex": "/opt/bin/codex"})


@pytest.mark.parametrize(
    ("target", "cls", "adapter"),
    [
        ("offline-default", DeterministicProvider, "gigai.adapters.deterministic.DeterministicAdapter:1"),
        ("claude-t", ClaudeCLIProvider, "gigai.adapters.claude_cli.ClaudeCLIAdapter:1"),
        ("codex-t", CodexCLIProvider, "gigai.adapters.codex_cli.CodexCLIAdapter:1"),
        ("openrouter-t", OpenRouterAPIProvider, "gigai.adapters.openrouter_api.OpenRouterAPIAdapter:1"),
        ("openai-t", OpenAIAPIProvider, "gigai.adapters.openai_api.OpenAIAPIAdapter:1"),
        ("ollama-t", OllamaLocalProvider, "gigai.adapters.ollama_local.OllamaLocalAdapter:1"),
    ],
)
def test_each_endpoint_adapter_resolves_to_its_provider_class(resolver: ProviderResolver, target: str, cls: type[AdapterProvider], adapter: str) -> None:
    provider = resolver.resolve(target)
    try:
        assert type(provider) is cls
        assert provider.identity.adapter == adapter
        assert provider.identity.provider == target
    finally:
        provider.close()


def test_claude_identity_carries_the_argv_and_the_others_none(resolver: ProviderResolver) -> None:
    claude = resolver.resolve("claude-t")
    assert claude.identity.argv[:2] == ("claude", "-p")
    assert claude.identity.argv[-2:] == ("--model", "sonnet")
    assert "/opt/bin/claude" not in claude.identity.argv
    for target in ("offline-default", "codex-t", "openrouter-t", "openai-t", "ollama-t"):
        provider = resolver.resolve(target)
        assert provider.identity.argv == ()
        provider.close()


def test_unknown_and_disabled_targets_are_unknown_target_with_the_resolvers_message(resolver: ProviderResolver) -> None:
    with pytest.raises(UnknownTarget, match="unknown model target 'nope'") as caught:
        resolver.resolve("nope")
    assert isinstance(caught.value, ValueError)
    assert isinstance(caught.value.__cause__, ModelTargetResolutionError)
    with pytest.raises(UnknownTarget, match="model target 'disabled-t' is disabled"):
        resolver.resolve("disabled-t")
    with pytest.raises(UnknownTarget, match="unknown model target 'nope'"):
        resolver.settings_for("nope")


def test_settings_for_sets_model_and_max_output_tokens_only(resolver: ProviderResolver) -> None:
    settings = resolver.settings_for("claude-t")
    assert settings == CallSettings(model="sonnet", max_output_tokens=128)
    assert settings.temperature is None and settings.output_mode == "text" and settings.timeout_seconds is None


def test_target_for_prices_the_requests_own_model_and_ceiling(resolver: ProviderResolver) -> None:
    request = ModelRequest(settings=resolver.settings_for("openrouter-t"), turns=(Turn(role="user", content="q"),))
    assert resolver.target_for(request) == PricedTarget(model="fake/model-1", max_output_tokens=64, free=False)


def test_target_for_marks_a_model_served_only_by_deterministic_endpoints_free(resolver: ProviderResolver, tmp_path: Path) -> None:
    offline = ModelRequest(settings=resolver.settings_for("offline-default"), turns=(Turn(role="user", content="q"),))
    assert resolver.target_for(offline) == PricedTarget(model="fixture-v1", max_output_tokens=64, free=True)
    unknown = ModelRequest(settings=CallSettings(model="not-configured", max_output_tokens=8), turns=offline.turns)
    assert resolver.target_for(unknown).free is False, "a model no target serves is not free"
    shared = build_config(
        home_root=tmp_path / "shared", workpad_root=tmp_path / "shared-pads", editor_argv=("/usr/bin/true",), open_with_target=False,
        endpoints=(Endpoint("offline", "deterministic"), Endpoint("claude", "claude_cli")),
        model_targets=(
            ModelTarget("offline-default", "offline", "sonnet", ("text",), 64),
            ModelTarget("paid", "claude", "sonnet", ("text",), 64),
        ),
    )
    paid_too = ModelRequest(settings=CallSettings(model="sonnet", max_output_tokens=64), turns=offline.turns)
    assert ProviderResolver(shared).target_for(paid_too).free is False, "a name a paid endpoint also serves stays priced"


def test_canned_responses_lay_over_the_pack_by_construction(config: GigAIConfig) -> None:
    resolver = ProviderResolver(config, canned={"offline-default": {"what is 2+2": "4"}})
    provider = resolver.resolve("offline-default")
    assert isinstance(provider, DeterministicProvider)
    port = provider.binding.port
    assert isinstance(port, DeterministicAdapter)
    assert port._responses["what is 2+2"] == "4"
    assert port._responses["doctor-probe"] == DeterministicAdapter()._responses["doctor-probe"], "the pack stays underneath"
    request = ModelRequest(settings=resolver.settings_for("offline-default"), turns=(Turn(role="user", content="what is 2+2"),))
    assert provider.invoke(request).text == "4"


def test_canned_responses_for_another_target_leave_this_one_alone(config: GigAIConfig) -> None:
    resolver = ProviderResolver(config, canned={"claude-t": {"x": "y"}})
    provider = resolver.resolve("offline-default")
    assert provider.binding.port._responses == DeterministicAdapter()._responses  # type: ignore[attr-defined]


def test_resolve_builds_a_fresh_provider_every_time(resolver: ProviderResolver) -> None:
    first, second = resolver.resolve("offline-default"), resolver.resolve("offline-default")
    assert first is not second
    assert first.binding is not second.binding and first.binding.port is not second.binding.port
    assert resolver.__dict__.keys() <= {"_config", "_home_root", "_credential_resolver", "_executable_overrides", "_transport_overrides", "_canned"}


def test_role_names_the_adapters_role(resolver: ProviderResolver) -> None:
    provider = resolver.resolve("offline-default", role="planner")
    request = ModelRequest(settings=resolver.settings_for("offline-default"), turns=(Turn(role="user", content="doctor-probe"),))
    assert provider.to_invocation_request(request).role == "planner"
