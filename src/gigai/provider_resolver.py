"""``ProviderResolver``: a config.toml model target as a gigai-core ``ModelProvider`` (G2).

The one place core-facing code turns a target name into a provider. It holds its constructor arguments and nothing
else: every ``resolve`` builds a fresh binding through ``resolve_model_adapter`` (the same adapter objects
``steps.call`` uses) and wraps it in the matching ``AdapterProvider`` subclass.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from gigai_core.providers import CallSettings, ModelProvider, ModelRequest

from .adapters.deterministic import DeterministicAdapter
from .adapters.factory import ModelAdapterBinding, resolve_model_adapter
from .adapters.http import CredentialResolver
from .adapters.providers import PROVIDER_OF_ADAPTER, AdapterProvider
from .config import GigAIConfig
from .model_targets import ModelTargetResolutionError, ResolvedModelTarget, resolve_model_target


class UnknownTarget(ValueError):
    """A name ``resolve_model_target`` rejects: unknown, disabled or on a missing endpoint (its message kept)."""

    code = "unknown_target"


@dataclass(frozen=True)
class PricedTarget:
    """What ``GigBudget.estimate`` reads of a target: the priced model and its output ceiling.

    ``free`` marks a model served only by deterministic endpoints: ``CoreBudget.plan`` counts it as $0 instead of
    asking the price table, as ``steps.call`` never estimates a deterministic call.
    """

    model: str
    max_output_tokens: int
    free: bool = False


class ProviderResolver:
    """Targets of ``config`` as core providers.

    ``canned[target_name]`` lays extra prompt-to-answer pairs over a deterministic target's standard pack (the
    adapter is constructed with them). ``credential_resolver``, ``executable_overrides``, ``transport_overrides``
    and ``home_root`` go to ``resolve_model_adapter`` unchanged.
    """

    def __init__(
        self,
        config: GigAIConfig,
        *,
        home_root: Path | None = None,
        credential_resolver: CredentialResolver | None = None,
        executable_overrides: Mapping[str, str] | None = None,
        transport_overrides: Mapping[str, object] | None = None,
        canned: Mapping[str, Mapping[str, str]] | None = None,
    ) -> None:
        self._config = config
        self._home_root = home_root
        self._credential_resolver = credential_resolver
        self._executable_overrides = executable_overrides
        self._transport_overrides = transport_overrides
        self._canned = canned

    def resolve(self, target_name: str, *, role: str = "reviewer") -> ModelProvider:
        """A fresh provider over ``target_name``; ``UnknownTarget`` for a name the config does not resolve."""

        current = self._target(target_name)
        try:
            binding = resolve_model_adapter(
                self._config,
                target_name,
                executable_overrides=self._executable_overrides,
                transport_overrides=self._transport_overrides,
                home_root=self._home_root,
                credential_resolver=self._credential_resolver,
            )
        except ModelTargetResolutionError as exc:
            raise UnknownTarget(str(exc)) from exc
        canned = (self._canned or {}).get(target_name)
        if canned and isinstance(binding.port, DeterministicAdapter):
            binding = ModelAdapterBinding(current=binding.current, port=DeterministicAdapter(canned))
        provider: type[AdapterProvider] = PROVIDER_OF_ADAPTER[current.endpoint.adapter]
        return provider(binding, role=role)

    def settings_for(self, target_name: str) -> CallSettings:
        """The target's model and ``max_output_tokens``; nothing else set."""

        target = self._target(target_name).target
        return CallSettings(model=target.model, max_output_tokens=target.max_output_tokens)

    def target_for(self, request: ModelRequest) -> PricedTarget:
        """``CoreBudget``'s ``target_for``: the request's own model and output ceiling (``settings_for`` put them there).

        The model is ``free`` only when every enabled target of ``config`` that serves it sits on a deterministic
        endpoint; a name shared with a paid endpoint stays priced (fail closed).
        """

        model = request.settings.model
        adapters = {endpoint.name: endpoint.adapter for endpoint in self._config.endpoints}
        served_by = [adapters.get(target.endpoint) for target in self._config.model_targets if target.enabled and target.model == model]
        free = bool(served_by) and all(adapter == "deterministic" for adapter in served_by)
        return PricedTarget(model=model, max_output_tokens=request.settings.max_output_tokens, free=free)

    def _target(self, target_name: str) -> ResolvedModelTarget:
        try:
            return resolve_model_target(self._config, target_name)
        except ModelTargetResolutionError as exc:
            raise UnknownTarget(str(exc)) from exc


__all__ = ["PricedTarget", "ProviderResolver", "UnknownTarget"]
