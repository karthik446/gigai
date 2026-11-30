"""gigai's adapters as gigai-core ``ModelProvider``s (G2).

One ``AdapterProvider`` wraps the ``ModelAdapterBinding`` the factory built and speaks core's seam over it: it
converts a ``ModelRequest`` into the adapter's ``InvocationRequest``, the adapter's ``InvocationResult`` into a core
``ModelResult`` and the adapter's errors into core's ``ProviderError`` family. No transport lives here; the six
subclasses only name which adapter they stand over.
"""

from __future__ import annotations

from collections.abc import Mapping
import dataclasses
from datetime import UTC, datetime
import json
import math
import threading
from typing import Any, ClassVar

from gigai_core.providers import (
    AuthenticationRequired,
    CallCancelled,
    Capability,
    ModelRequest,
    ModelResult,
    OutputNotJSON,
    ProviderError,
    ProviderIdentity,
    TokenUsage,
    ToolCall,
    ToolSpec,
    UnsupportedRequestField,
)

from .factory import ModelAdapterBinding, adapter_identity
from .port import (
    InvocationRequest,
    InvocationResult,
    ModelAuthenticationRequired,
    ModelInvocationCancelled,
    ModelInvocationError,
    ModelOutputNotJSONError,
    RetryPolicy,
    UnsupportedRequestFieldError,
)

#: Adapter ``request_fields`` to core ``Capability`` words. ``text`` is every adapter's; a field with no capability
#: of its own (``schema``, ``top_logprobs``, ``tool_choice``, ``timeout_seconds``, ``retry_policy``) adds none.
CAPABILITY_OF_REQUEST_FIELD: Mapping[str, tuple[Capability, ...]] = {
    "output_mode": ("json", "schema"),
    "system": ("system",),
    "messages": ("messages",),
    "tools": ("tools",),
    "logprobs": ("logprobs",),
    "seed": ("seed",),
    "temperature": ("temperature",),
    "top_p": ("top_p",),
}


class AdapterCallFailed(ProviderError):
    """A ``ModelInvocationError`` core has no word for; ``code`` is the adapter error's own."""

    def __init__(self, exc: ModelInvocationError) -> None:
        super().__init__(str(exc))
        self.code = str(getattr(exc, "code", ProviderError.code))


class AdapterProvider:
    """Core's ``ModelProvider`` over one resolved adapter binding.

    ``identity.argv`` is the binding's argv for a request of this provider's role: it depends on the target alone
    (Claude's model and effort; the prompt goes on stdin) so it is the same for every call, and core, which reads
    ``identity`` once per run and has no per-call argv slot in its trace, records it exactly. It is ``()`` for every
    adapter but Claude. Never a secret.
    """

    #: Chat-shaped adapters take ``{"type": "function", "function": {...}}``; the Responses API takes the flat form.
    nests_tool_function: ClassVar[bool] = True

    def __init__(self, binding: ModelAdapterBinding, *, role: str = "reviewer") -> None:
        self._binding = binding
        self._role = role
        self._closed = False
        current = binding.current
        self._identity = ProviderIdentity(
            provider=current.target.name,
            endpoint=current.endpoint.name,
            adapter=adapter_identity(binding.port),
            argv=binding.argv(binding.request(role=role, prompt="argv")),
        )
        fields = getattr(binding.port, "request_fields", frozenset())
        self._capabilities: frozenset[Capability] = frozenset(
            ("text", *(word for field in fields for word in CAPABILITY_OF_REQUEST_FIELD.get(field, ())))
        )

    @property
    def binding(self) -> ModelAdapterBinding:
        return self._binding

    @property
    def identity(self) -> ProviderIdentity:
        return self._identity

    @property
    def capabilities(self) -> frozenset[Capability]:
        return self._capabilities

    def invoke(self, request: ModelRequest, *, cancel: threading.Event | None = None) -> ModelResult:
        """One call through the adapter.

        ``cancel`` already set raises ``CallCancelled`` before anything is sent. The adapters take no cancel signal,
        so a cancel (or a deadline) during the call is ``gigai_core.providers.bounded``'s job: wrap this provider
        with it. ``request.settings.timeout_seconds`` reaches the CLI adapters as their per-call timeout; the
        adapters' own ``invoke_bounded`` wall-time rule is not applied here.
        """

        if cancel is not None and cancel.is_set():
            raise CallCancelled("call was cancelled before invocation")
        invocation = self.to_invocation_request(request)
        started = datetime.now(UTC)
        try:
            result = self._binding.port.invoke(invocation)
        except ModelAuthenticationRequired as exc:
            raise AuthenticationRequired(str(exc)) from exc
        except UnsupportedRequestFieldError as exc:
            raise UnsupportedRequestField(exc.fields) from exc
        except ModelOutputNotJSONError as exc:
            raise OutputNotJSON(str(exc)) from exc
        except ModelInvocationCancelled as exc:
            raise CallCancelled(str(exc)) from exc
        except ModelInvocationError as exc:
            raise AdapterCallFailed(exc) from exc
        return self.to_model_result(result, observed=(started, datetime.now(UTC)))

    def close(self) -> None:
        """Close the binding's transport once; a second call does nothing."""

        if self._closed:
            return
        self._closed = True
        self._binding.close()

    # --- request -------------------------------------------------------------------------------------------------

    def to_invocation_request(self, request: ModelRequest) -> InvocationRequest:
        """The adapter's request for ``request``: the binding's resolved request with the turns and settings laid on.

        The first ``system`` turn is ``system``, the last turn must be ``user`` and is ``prompt``, the turns between
        are ``messages``. A ``tool`` turn, an assistant turn carrying ``tool_calls`` or a conversation not ending on a
        user turn is ``UnsupportedRequestField`` naming the turn: the adapters' request has no slot for them and
        nothing is guessed. A core default that means "not set" (``output_mode`` ``text``, a one-try ``retry``, no
        ``logprobs``) is left unset so the adapters see exactly what the caller set.
        """

        settings = request.settings
        base = self._binding.request(role=self._role, prompt=_last_user_turn(request), timeout_seconds=settings.timeout_seconds)
        system, messages = _earlier_turns(request)
        values: dict[str, Any] = {
            "model": settings.model,
            "max_output_tokens": settings.max_output_tokens,
            "temperature": settings.temperature,
            "top_p": settings.top_p,
            "seed": settings.seed,
            "system": system,
            "messages": messages,
        }
        if settings.output_mode != "text":
            values["output_mode"] = settings.output_mode
        if settings.json_schema is not None:
            values["schema"] = dict(settings.json_schema)
        if settings.retry.attempts > 1 or settings.retry.backoff_seconds > 0:
            values["retry_policy"] = RetryPolicy(attempts=settings.retry.attempts, backoff_seconds=settings.retry.backoff_seconds)
        if settings.logprobs:
            values["logprobs"] = True
            values["top_logprobs"] = settings.top_logprobs
        if request.tools:
            values["tools"] = [self._tool_mapping(tool) for tool in request.tools]
            values["tool_choice"] = settings.tool_choice
        if request.metadata:
            values["metadata"] = dict(request.metadata)
        return dataclasses.replace(base, **values)

    def _tool_mapping(self, tool: ToolSpec) -> dict[str, object]:
        function = {"name": tool.name, "description": tool.description, "parameters": dict(tool.parameters)}
        return {"type": "function", "function": function} if self.nests_tool_function else {"type": "function", **function}

    # --- result --------------------------------------------------------------------------------------------------

    @staticmethod
    def to_model_result(result: InvocationResult, *, observed: tuple[datetime, datetime]) -> ModelResult:
        """Core's record of ``result``; ``observed`` (this wrapper's own clock) stands in when the adapter stamped none."""

        usage = result.normalized_usage
        started_at = _aware(result.started_at) or observed[0]
        completed_at = _aware(result.completed_at) or observed[1]
        latency = result.latency_ms if result.latency_ms is not None else max(0, round((observed[1] - observed[0]).total_seconds() * 1000))
        return ModelResult(
            text=result.output_text,
            finish_reason=result.finish_reason or "unknown",  # type: ignore[arg-type]
            resolved_model=result.resolved_model,
            usage=TokenUsage(
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                total_tokens=usage.total_tokens,
                raw=_json_safe(result.raw_usage),
            ),
            cost_status=result.cost_status,  # type: ignore[arg-type]
            cost_usd=None if result.cost_usd is None else float(result.cost_usd),
            latency_ms=latency,
            started_at=started_at,
            completed_at=completed_at,
            tool_calls=tuple(_tool_call(call) for call in result.tool_calls or ()),
            retry_count=result.retry_count or 0,
            last_error_class=result.last_error_class,
            unsupported=tuple(str(name) for name in result.raw_usage.get("unsupported", ())),  # type: ignore[union-attr]
        )


class ClaudeCLIProvider(AdapterProvider):
    """Over ``ClaudeCLIAdapter``: the one provider whose ``identity.argv`` is known."""


class CodexCLIProvider(AdapterProvider):
    """Over ``CodexCLIAdapter``."""


class DeterministicProvider(AdapterProvider):
    """Over ``DeterministicAdapter``: the standard pack's (and any canned) answers, no network."""


class OpenAIAPIProvider(AdapterProvider):
    """Over ``OpenAIAPIAdapter``: the Responses API takes tools in their flat form."""

    nests_tool_function = False


class OpenRouterAPIProvider(AdapterProvider):
    """Over ``OpenRouterAPIAdapter``."""


class OllamaLocalProvider(AdapterProvider):
    """Over ``OllamaLocalAdapter``."""


PROVIDER_OF_ADAPTER: Mapping[str, type[AdapterProvider]] = {
    "claude_cli": ClaudeCLIProvider,
    "codex_cli": CodexCLIProvider,
    "deterministic": DeterministicProvider,
    "openai_api": OpenAIAPIProvider,
    "openrouter_api": OpenRouterAPIProvider,
    "ollama_local": OllamaLocalProvider,
}


def _last_user_turn(request: ModelRequest) -> str:
    turns = request.turns
    for index, turn in enumerate(turns):
        if turn.role == "tool":
            raise UnsupportedRequestField((f"turns[{index}].role",))
        if turn.tool_calls:
            raise UnsupportedRequestField((f"turns[{index}].tool_calls",))
    if not turns or turns[-1].role != "user":
        raise UnsupportedRequestField(("turns[-1].role",))
    return turns[-1].content


def _earlier_turns(request: ModelRequest) -> tuple[str | None, list[dict[str, str]] | None]:
    earlier = list(request.turns[:-1])
    system = earlier.pop(0).content if earlier and earlier[0].role == "system" else None
    messages = [{"role": turn.role, "content": turn.content} for turn in earlier]
    return system, messages or None


def _tool_call(call: Mapping[str, object]) -> ToolCall:
    """Core's ``ToolCall`` from the adapter's provider-shaped mapping (chat ``function`` nesting or the flat form)."""

    function = call.get("function")
    inner: Mapping[str, object] = function if isinstance(function, Mapping) else call
    arguments = inner.get("arguments")
    if isinstance(arguments, Mapping):
        arguments = json.dumps(arguments, sort_keys=True, separators=(",", ":"))
    return ToolCall(
        id=str(call.get("id") or call.get("call_id") or ""),
        name=str(inner.get("name") or ""),
        arguments=arguments if isinstance(arguments, str) else "",
    )


def _aware(stamp: str | None) -> datetime | None:
    if stamp is None:
        return None
    parsed = datetime.fromisoformat(stamp)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _json_safe(value: object) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, frozenset, set)):
        return [_json_safe(item) for item in value]
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    return str(value)


__all__ = [
    "CAPABILITY_OF_REQUEST_FIELD",
    "PROVIDER_OF_ADAPTER",
    "AdapterCallFailed",
    "AdapterProvider",
    "ClaudeCLIProvider",
    "CodexCLIProvider",
    "DeterministicProvider",
    "OllamaLocalProvider",
    "OpenAIAPIProvider",
    "OpenRouterAPIProvider",
]
