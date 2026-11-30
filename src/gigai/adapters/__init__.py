"""Model adapter port and factory boundary."""

from .factory import AdapterFactoryError, ModelAdapterBinding, resolve_model_adapter
from .port import (
    CapabilityMismatchError,
    InvocationRequest,
    InvocationResult,
    ModelInvocationCancelled,
    ModelInvocationError,
    ModelInvocationPort,
    NormalizedUsage,
)
from .providers import (
    AdapterCallFailed,
    AdapterProvider,
    ClaudeCLIProvider,
    CodexCLIProvider,
    DeterministicProvider,
    OllamaLocalProvider,
    OpenAIAPIProvider,
    OpenRouterAPIProvider,
)

__all__ = [
    "AdapterCallFailed",
    "AdapterFactoryError",
    "AdapterProvider",
    "CapabilityMismatchError",
    "ClaudeCLIProvider",
    "CodexCLIProvider",
    "DeterministicProvider",
    "InvocationRequest",
    "InvocationResult",
    "ModelInvocationCancelled",
    "ModelAdapterBinding",
    "ModelInvocationError",
    "ModelInvocationPort",
    "NormalizedUsage",
    "OllamaLocalProvider",
    "OpenAIAPIProvider",
    "OpenRouterAPIProvider",
    "resolve_model_adapter",
]
