"""G2: the six adapters as core ``ModelProvider``s.

Every test stands a provider over a scripted port (an ``InvocationResult`` or an adapter error) so the conversion in
both directions and the error map are checked without any transport.
"""

from __future__ import annotations

from datetime import UTC, datetime
import threading

import pytest
from gigai.adapters.claude_cli import ClaudeCLIAdapter
from gigai.adapters.codex_cli import CodexCLIAdapter
from gigai.adapters.deterministic import DeterministicAdapter, OfflineAdapterError
from gigai.adapters.factory import ModelAdapterBinding
from gigai.adapters.ollama_local import OllamaLocalAdapter
from gigai.adapters.openai_api import OpenAIAPIAdapter
from gigai.adapters.openrouter_api import OpenRouterAPIAdapter
from gigai.adapters.port import (
    InvocationRequest,
    InvocationResult,
    ModelAuthenticationRequired,
    ModelInvocationCancelled,
    ModelInvocationError,
    ModelOutputNotJSONError,
    NormalizedUsage,
    RetryPolicy,
    UnsupportedRequestFieldError,
)
from gigai.adapters.providers import (
    AdapterCallFailed,
    AdapterProvider,
    ClaudeCLIProvider,
    CodexCLIProvider,
    DeterministicProvider,
    OllamaLocalProvider,
    OpenAIAPIProvider,
    OpenRouterAPIProvider,
)
from gigai.config import Endpoint, ModelTarget
from gigai.model_targets import ResolvedModelTarget
from gigai_core.providers import (
    AuthenticationRequired,
    CallCancelled,
    CallSettings,
    ModelRequest,
    OutputNotJSON,
    ProviderError,
    ToolSpec,
    Turn,
    UnsupportedRequestField,
)
from gigai_core.providers import RetryPolicy as CoreRetryPolicy

ALL_CAPABILITIES = frozenset({"text", "json", "schema", "system", "messages", "tools", "logprobs", "seed", "temperature", "top_p"})

TARGET = ModelTarget(
    name="offline-default",
    endpoint="offline",
    model="fixture-v1",
    capabilities=("text", "json", "schema", "system", "messages", "tools", "logprobs", "seed", "temperature", "top_p"),
    max_output_tokens=64,
)
ENDPOINT = Endpoint(name="offline", adapter="deterministic")


def _result(**fields: object) -> InvocationResult:
    values: dict[str, object] = {
        "status": "success",
        "output_text": "gigai-offline-ok",
        "resolved_model": "fixture-v1",
        "normalized_usage": NormalizedUsage(input_tokens=3, output_tokens=5, total_tokens=8),
        "raw_usage": {"prompt_tokens": 3},
        "cost_status": "provider_reported",
        "cost_usd": 0.0001,
        "latency_ms": 7,
        "started_at": "2026-02-03T04:05:06.007Z",
        "completed_at": "2026-02-03T04:05:06.014Z",
        "finish_reason": "stop",
    }
    values.update(fields)
    return InvocationResult(**values)  # type: ignore[arg-type]


class ScriptedPort:
    """Records the request it gets and answers with a scripted result or raises a scripted error."""

    def __init__(self, outcome: InvocationResult | BaseException, *, request_fields: frozenset[str] = ALL_CAPABILITIES) -> None:
        self.outcome = outcome
        self.request_fields = request_fields
        self.requests: list[InvocationRequest] = []
        self.closed = 0

    def invoke(self, request: InvocationRequest) -> InvocationResult:
        self.requests.append(request)
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome

    def close(self) -> None:
        self.closed += 1


def _provider(outcome: InvocationResult | BaseException = _result(), *, cls: type[AdapterProvider] = DeterministicProvider) -> tuple[AdapterProvider, ScriptedPort]:
    port = ScriptedPort(outcome)
    return cls(ModelAdapterBinding(ResolvedModelTarget(TARGET, ENDPOINT), port)), port  # type: ignore[arg-type]


def _request(*turns: Turn, tools: tuple[ToolSpec, ...] = (), **settings: object) -> ModelRequest:
    return ModelRequest(
        settings=CallSettings(model="fixture-v1", **{"max_output_tokens": 64, **settings}),  # type: ignore[arg-type]
        turns=turns or (Turn(role="user", content="doctor-probe"),),
        tools=tools,
    )


# --- identity and capabilities -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("adapter", "expected"),
    [
        (DeterministicAdapter, ALL_CAPABILITIES),
        (OpenRouterAPIAdapter, ALL_CAPABILITIES),
        (OpenAIAPIAdapter, ALL_CAPABILITIES - {"seed"}),
        (OllamaLocalAdapter, frozenset({"text", "json", "schema", "system", "messages", "seed", "temperature", "top_p"})),
        (ClaudeCLIAdapter, frozenset({"text", "json", "schema", "system"})),
        (CodexCLIAdapter, frozenset({"text", "json", "schema", "system"})),
    ],
)
def test_capabilities_follow_each_adapters_request_fields(adapter: type, expected: frozenset[str]) -> None:
    port = ScriptedPort(_result(), request_fields=adapter.request_fields)
    provider = AdapterProvider(ModelAdapterBinding(ResolvedModelTarget(TARGET, ENDPOINT), port))  # type: ignore[arg-type]
    assert provider.capabilities == expected


def test_identity_names_target_endpoint_and_adapter_class() -> None:
    provider, _ = _provider()
    identity = provider.identity
    assert (identity.provider, identity.endpoint) == ("offline-default", "offline")
    assert identity.adapter == "tests.behaviors.adapters.test_providers.ScriptedPort:1"
    assert identity.argv == ()


def test_claude_identity_argv_is_the_child_argv_with_the_executable_named_by_file_name() -> None:
    binding = ModelAdapterBinding(ResolvedModelTarget(TARGET, Endpoint(name="claude", adapter="claude_cli")), ClaudeCLIAdapter(executable="/opt/bin/claude"))
    identity = ClaudeCLIProvider(binding).identity
    assert identity.argv[:2] == ("claude", "-p")
    assert "/opt/bin/claude" not in identity.argv
    assert identity.argv == binding.argv(binding.request(role="reviewer", prompt="anything"))


def test_six_provider_classes_exist() -> None:
    for cls in (ClaudeCLIProvider, CodexCLIProvider, DeterministicProvider, OpenAIAPIProvider, OpenRouterAPIProvider, OllamaLocalProvider):
        assert issubclass(cls, AdapterProvider)


# --- request conversion -------------------------------------------------------------------------------------------


def test_turns_become_system_messages_and_prompt() -> None:
    provider, port = _provider()
    provider.invoke(
        _request(
            Turn(role="system", content="Be brief."),
            Turn(role="user", content="first"),
            Turn(role="assistant", content="reply"),
            Turn(role="user", content="doctor-probe"),
        )
    )
    (sent,) = port.requests
    assert sent.system == "Be brief."
    assert sent.messages == [{"role": "user", "content": "first"}, {"role": "assistant", "content": "reply"}]
    assert sent.prompt == "doctor-probe"
    assert sent.role == "reviewer"
    assert (sent.target_name, sent.endpoint_name, sent.model) == ("offline-default", "offline", "fixture-v1")


def test_single_user_turn_leaves_system_and_messages_unset() -> None:
    provider, port = _provider()
    provider.invoke(_request())
    (sent,) = port.requests
    assert sent.system is None and sent.messages is None and sent.prompt == "doctor-probe"


def test_core_defaults_that_mean_unset_stay_unset() -> None:
    provider, port = _provider()
    provider.invoke(_request())
    (sent,) = port.requests
    assert sent.output_mode is None and sent.schema is None and sent.retry_policy is None
    assert sent.logprobs is None and sent.top_logprobs is None and sent.tools is None and sent.tool_choice is None
    assert sent.temperature is None and sent.top_p is None and sent.seed is None and sent.timeout_seconds is None
    assert sent.max_output_tokens == 64 and sent.metadata is None


def test_settings_map_one_to_one() -> None:
    provider, port = _provider()
    provider.invoke(
        _request(
            temperature=0.5,
            top_p=0.9,
            seed=7,
            max_output_tokens=128,
            output_mode="schema",
            json_schema={"type": "object"},
            retry=CoreRetryPolicy(attempts=3, backoff_seconds=0.25),
            logprobs=True,
            top_logprobs=4,
            timeout_seconds=9.5,
        )
    )
    (sent,) = port.requests
    assert (sent.temperature, sent.top_p, sent.seed, sent.max_output_tokens) == (0.5, 0.9, 7, 128)
    assert (sent.output_mode, sent.schema) == ("schema", {"type": "object"})
    assert sent.retry_policy == RetryPolicy(attempts=3, backoff_seconds=0.25)
    assert (sent.logprobs, sent.top_logprobs, sent.timeout_seconds) == (True, 4, 9.5)


def test_json_output_mode_is_sent_as_json() -> None:
    provider, port = _provider()
    provider.invoke(_request(output_mode="json"))
    assert port.requests[0].output_mode == "json"


def test_metadata_rides_along() -> None:
    provider, port = _provider()
    provider.invoke(ModelRequest(settings=CallSettings(model="fixture-v1"), turns=(Turn(role="user", content="x"),), metadata={"item": "1"}))
    assert port.requests[0].metadata == {"item": "1"}


TOOL = ToolSpec(name="lookup_posting", description="Find a posting.", parameters={"type": "object"})


def test_chat_shaped_adapters_get_nested_tools_and_the_tool_choice() -> None:
    for cls in (OpenRouterAPIProvider, DeterministicProvider):
        provider, port = _provider(cls=cls)
        provider.invoke(_request(tools=(TOOL,), tool_choice="required"))
        (sent,) = port.requests
        assert sent.tools == [
            {"type": "function", "function": {"name": "lookup_posting", "description": "Find a posting.", "parameters": {"type": "object"}}}
        ]
        assert sent.tool_choice == "required"


def test_openai_responses_adapter_gets_flat_tools() -> None:
    provider, port = _provider(cls=OpenAIAPIProvider)
    provider.invoke(_request(tools=(TOOL,)))
    (sent,) = port.requests
    assert sent.tools == [{"type": "function", "name": "lookup_posting", "description": "Find a posting.", "parameters": {"type": "object"}}]
    assert sent.tool_choice == "auto"


@pytest.mark.parametrize(
    ("turns", "field"),
    [
        ((Turn(role="user", content="q"), Turn(role="tool", content="r", tool_call_id="c1"), Turn(role="user", content="z")), "turns[1].role"),
        ((Turn(role="assistant", content="a", tool_calls=({"id": "c1", "name": "f", "arguments": "{}"},)), Turn(role="user", content="z")), "turns[0].tool_calls"),  # type: ignore[arg-type]
        ((Turn(role="user", content="q"), Turn(role="assistant", content="a")), "turns[-1].role"),
        ((), "turns[-1].role"),
    ],
)
def test_turn_shapes_the_adapters_cannot_carry_are_unsupported_request_field(turns: tuple[Turn, ...], field: str) -> None:
    provider, port = _provider()
    with pytest.raises(UnsupportedRequestField) as caught:
        provider.invoke(ModelRequest(settings=CallSettings(model="fixture-v1"), turns=turns))
    assert caught.value.fields == (field,)
    assert port.requests == [], "nothing is sent"


def test_adapter_request_validation_errors_propagate_as_value_error() -> None:
    provider, port = _provider()
    with pytest.raises(ValueError, match="NUL-free"):
        provider.invoke(_request(Turn(role="user", content="bad\0prompt")))
    assert port.requests == []


# --- result conversion --------------------------------------------------------------------------------------------


def test_result_fields_map_one_to_one() -> None:
    provider, _ = _provider(
        _result(
            raw_usage={"prompt_tokens": 3, "unsupported": ["seed"], "nested": {"ok": (1, 2)}},
            retry_count=2,
            last_error_class="TimeoutError",
            tool_calls=(
                {"id": "call_1", "type": "function", "function": {"name": "lookup_posting", "arguments": '{"q": 1}'}},
                {"type": "function_call", "call_id": "call_2", "name": "flat", "arguments": {"b": 1, "a": [2]}},
            ),
        )
    )
    result = provider.invoke(_request())
    assert result.text == "gigai-offline-ok"
    assert result.finish_reason == "stop"
    assert result.resolved_model == "fixture-v1"
    assert (result.usage.input_tokens, result.usage.output_tokens, result.usage.total_tokens) == (3, 5, 8)
    assert result.usage.raw == {"prompt_tokens": 3, "unsupported": ["seed"], "nested": {"ok": [1, 2]}}
    assert (result.cost_status, result.cost_usd, result.latency_ms) == ("provider_reported", 0.0001, 7)
    assert result.started_at == datetime(2026, 2, 3, 4, 5, 6, 7000, tzinfo=UTC)
    assert result.completed_at == datetime(2026, 2, 3, 4, 5, 6, 14000, tzinfo=UTC)
    assert result.started_at.tzinfo is not None
    assert [(call.id, call.name, call.arguments) for call in result.tool_calls] == [
        ("call_1", "lookup_posting", '{"q": 1}'),
        ("call_2", "flat", '{"a":[2],"b":1}'),
    ]
    assert (result.retry_count, result.last_error_class, result.unsupported) == (2, "TimeoutError", ("seed",))


def test_missing_finish_reason_is_unknown() -> None:
    provider, _ = _provider(_result(finish_reason=None))
    assert provider.invoke(_request()).finish_reason == "unknown"


@pytest.mark.parametrize("reason", ["stop", "length", "tool_calls", "content_filter", "error", "unknown"])
def test_every_adapter_finish_reason_is_a_core_finish_reason(reason: str) -> None:
    provider, _ = _provider(_result(finish_reason=reason))
    assert provider.invoke(_request()).finish_reason == reason


def test_an_unstamped_result_takes_the_wrappers_clock() -> None:
    provider, _ = _provider(_result(started_at=None, completed_at=None, latency_ms=None, cost_status="unavailable", cost_usd=None))
    before = datetime.now(UTC)
    result = provider.invoke(_request())
    after = datetime.now(UTC)
    assert before <= result.started_at <= result.completed_at <= after
    assert result.latency_ms >= 0
    assert (result.cost_status, result.cost_usd, result.retry_count) == ("unavailable", None, 0)


# --- error map ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raised", "expected", "code"),
    [
        (ModelAuthenticationRequired("no key"), AuthenticationRequired, "model_authentication_required"),
        (UnsupportedRequestFieldError("ollama_local", ["tools", "logprobs"]), UnsupportedRequestField, "model_request_field_unsupported"),
        (ModelOutputNotJSONError("not json"), OutputNotJSON, "model_output_not_json"),
        (ModelInvocationCancelled("stopped"), CallCancelled, "model_call_cancelled"),
    ],
)
def test_adapter_errors_map_to_core_errors(raised: ModelInvocationError, expected: type[ProviderError], code: str) -> None:
    provider, _ = _provider(raised)
    with pytest.raises(expected) as caught:
        provider.invoke(_request())
    assert caught.value.code == code
    assert caught.value.__cause__ is raised


def test_unsupported_request_field_keeps_the_field_names() -> None:
    provider, _ = _provider(UnsupportedRequestFieldError("ollama_local", ["tools", "logprobs"]))
    with pytest.raises(UnsupportedRequestField) as caught:
        provider.invoke(_request())
    assert caught.value.fields == ("tools", "logprobs")


def test_other_invocation_errors_become_adapter_call_failed_with_their_own_code() -> None:
    class Timeout(ModelInvocationError):
        code = "model_invocation_timeout"

    provider, _ = _provider(Timeout("too slow"))
    with pytest.raises(AdapterCallFailed) as caught:
        provider.invoke(_request())
    assert isinstance(caught.value, ProviderError)
    assert caught.value.code == "model_invocation_timeout"
    assert caught.value.retryable is False
    assert str(caught.value) == "too slow"


@pytest.mark.parametrize("raised", [OfflineAdapterError("no response"), RuntimeError("bug")])
def test_errors_outside_the_adapter_family_propagate_unchanged(raised: BaseException) -> None:
    provider, _ = _provider(raised)
    with pytest.raises(type(raised)) as caught:
        provider.invoke(_request())
    assert caught.value is raised


# --- cancel and close ---------------------------------------------------------------------------------------------


def test_a_cancel_already_set_refuses_before_sending() -> None:
    provider, port = _provider()
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(CallCancelled):
        provider.invoke(_request(), cancel=cancel)
    assert port.requests == []
    provider.invoke(_request(), cancel=threading.Event())
    assert len(port.requests) == 1


def test_close_is_idempotent_and_reaches_the_binding() -> None:
    provider, port = _provider()
    provider.close()
    provider.close()
    assert port.closed == 1
