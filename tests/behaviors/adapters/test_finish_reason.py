"""G2: every adapter says why the model stopped, in gigai-core's words, on ``InvocationResult.finish_reason``.

One row per adapter × (normal, truncated, unknown, malformed reply) through the real adapter over a fake transport:
loopback-free ``httpx.MockTransport`` for OpenRouter, OpenAI and Ollama, a shell script for the Claude and Codex
CLIs, the standard pack for the deterministic adapter. A reply the slice model cannot read is metadata lost
(``None`` or ``"unknown"``), never an error: no adapter behaviour other than the new field changes.
"""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import stat

import httpx
import pytest

from gigai.adapters.claude_cli import ClaudeCLIAdapter
from gigai.adapters.codex_cli import CodexCLIAdapter
from gigai.adapters.deterministic import DeterministicAdapter
from gigai.adapters.ollama_local import OllamaLocalResponseError
from gigai.adapters.openai_api import OpenAIAPIAdapter
from gigai.adapters.openrouter_api import OpenRouterAPIAdapter
from gigai.adapters.port import FINISH_REASONS, InvocationRequest, InvocationResult, NormalizedUsage
from gigai.config import CredentialReference
from tests.behaviors.runtime_model_boundary.test_ollama_local_adapter import (
    _adapter as _ollama_adapter,
    _identity_handler as _ollama_handler,
    _request as _ollama_request,
)

TOOL = {"type": "function", "function": {"name": "lookup_posting", "parameters": {"type": "object"}}}


def _request(**settings: object) -> InvocationRequest:
    return InvocationRequest(
        target_name="offline-default",
        endpoint_name="offline",
        model="fixture-v1",
        role="reviewer",
        prompt="Summarise the synthetic source.",
        target_capabilities=frozenset({"text"}),
        **settings,  # type: ignore[arg-type]
    )


def _http_adapter(kind: type[OpenRouterAPIAdapter] | type[OpenAIAPIAdapter], reply: dict[str, object]):
    transport = httpx.MockTransport(lambda _request: httpx.Response(200, json=reply))
    return kind(
        credential=CredentialReference("remote", "environment", "G2_TEST_TOKEN"),
        base_url="http://fake.invalid/v1",
        credential_resolver=lambda _reference: "test-token",
        client=httpx.Client(transport=transport, trust_env=False),
    )


# --- OpenRouter: ``choices[0].finish_reason`` ------------------------------------------------------------------------


def _openrouter_reply(finish_reason: object, *, tool_calls: bool = False) -> dict[str, object]:
    message: dict[str, object] = {"role": "assistant", "content": "synthetic answer"}
    if tool_calls:
        message = {"role": "assistant", "content": None, "tool_calls": [{"id": "call_1", "type": "function", "function": {"name": "lookup_posting", "arguments": "{}"}}]}
    choice: dict[str, object] = {"message": message}
    if finish_reason is not ...:
        choice["finish_reason"] = finish_reason
    return {"model": "fake/model-1", "choices": [choice], "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}}


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        pytest.param(_openrouter_reply("stop"), "stop", id="normal"),
        pytest.param(_openrouter_reply("length"), "length", id="truncated"),
        pytest.param(_openrouter_reply("error"), "unknown", id="unknown"),
        pytest.param(_openrouter_reply(7), "unknown", id="malformed"),
        pytest.param(_openrouter_reply(...), "unknown", id="absent"),
        pytest.param(_openrouter_reply("content_filter"), "content_filter", id="content-filter"),
        pytest.param(_openrouter_reply("tool_calls", tool_calls=True), "tool_calls", id="tool-calls"),
    ],
)
def test_openrouter_finish_reason(reply: dict[str, object], expected: str) -> None:
    adapter = _http_adapter(OpenRouterAPIAdapter, reply)
    result = adapter.invoke(_request(tools=[TOOL]) if reply["choices"][0]["message"].get("tool_calls") else _request())  # type: ignore[index]
    assert result.finish_reason == expected
    assert result.adapter_version == "openrouter_api:2"


# --- OpenAI ``/responses``: ``status`` and ``incomplete_details.reason`` ---------------------------------------------


def _openai_reply(status: object, reason: object = ..., *, function_call: bool = False) -> dict[str, object]:
    output: list[dict[str, object]] = [{"type": "message", "content": [{"type": "output_text", "text": "synthetic answer"}]}]
    if function_call:
        output = [{"type": "function_call", "call_id": "call_1", "name": "lookup_posting", "arguments": "{}"}]
    reply: dict[str, object] = {"model": "fake/model-1", "output": output, "usage": {"input_tokens": 5, "output_tokens": 2, "total_tokens": 7}}
    if status is not ...:
        reply["status"] = status
    if reason is not ...:
        reply["incomplete_details"] = {"reason": reason}
    return reply


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        pytest.param(_openai_reply("completed"), "stop", id="normal"),
        pytest.param(_openai_reply("incomplete", "max_output_tokens"), "length", id="truncated"),
        pytest.param(_openai_reply("queued"), None, id="unknown"),
        pytest.param(_openai_reply(["completed"]), None, id="malformed"),
        pytest.param(_openai_reply(...), None, id="absent"),
        pytest.param(_openai_reply("incomplete", "content_filter"), "content_filter", id="content-filter"),
        pytest.param(_openai_reply("incomplete", "took_too_long"), None, id="incomplete-unknown-reason"),
        pytest.param(_openai_reply("incomplete"), None, id="incomplete-without-details"),
        pytest.param(_openai_reply("completed", function_call=True), "tool_calls", id="tool-calls"),
    ],
)
def test_openai_finish_reason(reply: dict[str, object], expected: str | None) -> None:
    adapter = _http_adapter(OpenAIAPIAdapter, reply)
    has_call = any(item.get("type") == "function_call" for item in reply["output"])  # type: ignore[union-attr]
    result = adapter.invoke(_request(tools=[{"type": "function", "name": "lookup_posting", "parameters": {"type": "object"}}]) if has_call else _request())
    assert result.finish_reason == expected
    assert result.adapter_version == "openai_api:2"


# --- Ollama: what is not ``stop`` was already refused ---------------------------------------------------------------


def _ollama_chat(done_reason: object) -> dict[str, object]:
    chat: dict[str, object] = {
        "model": "qwen3.8:latest",
        "created_at": "2026-01-01T00:00:00Z",
        "message": {"role": "assistant", "content": "fit: strong\ngaps: none"},
        "done": True,
        "prompt_eval_count": 12,
        "eval_count": 9,
    }
    if done_reason is not ...:
        chat["done_reason"] = done_reason
    return chat


@pytest.mark.parametrize(
    ("chat", "expected"),
    [
        pytest.param(_ollama_chat("stop"), "stop", id="normal"),
        pytest.param(_ollama_chat("length"), OllamaLocalResponseError, id="truncated"),
        pytest.param(_ollama_chat("weird"), OllamaLocalResponseError, id="unknown"),
        pytest.param(_ollama_chat(7), OllamaLocalResponseError, id="malformed"),
        pytest.param(_ollama_chat(...), "stop", id="absent"),
    ],
)
def test_ollama_finish_reason(chat: dict[str, object], expected: object) -> None:
    adapter = _ollama_adapter(_ollama_handler([], chat=chat))
    try:
        if isinstance(expected, type):
            with pytest.raises(expected, match="truncated or stopped unexpectedly"):
                adapter.invoke(_ollama_request())
        else:
            assert adapter.invoke(_ollama_request()).finish_reason == expected
    finally:
        adapter.close()


# --- Claude CLI: ``stop_reason`` of the JSON result ----------------------------------------------------------------


def _fake_cli(directory: Path, name: str, stdout: str, *, probe: str) -> Path:
    """``directory/<name>``: answers the adapter's probe lines, swallows stdin and prints ``stdout``."""

    directory.mkdir(parents=True, exist_ok=True)
    answer = directory / f"{name}.answer"
    answer.write_text(stdout, encoding="utf-8")
    executable = directory / name
    executable.write_text(f"#!/bin/sh\n{probe}\ncat >/dev/null\ncat '{answer}'\n", encoding="utf-8")
    executable.chmod(executable.stat().st_mode | stat.S_IXUSR)
    return executable


def _claude_payload(stop_reason: object) -> str:
    payload: dict[str, object] = {"type": "result", "subtype": "success", "result": "fake answer", "usage": {"input_tokens": 3, "output_tokens": 2}, "total_cost_usd": 0.0}
    if stop_reason is not ...:
        payload["stop_reason"] = stop_reason
    return json.dumps(payload)


_CLAUDE_PROBE = 'if [ "$1" = "--help" ]; then echo "--setting-sources --strict-mcp-config --tools"; exit 0; fi'


@pytest.mark.parametrize(
    ("stdout", "expected"),
    [
        pytest.param(_claude_payload("end_turn"), "stop", id="normal"),
        pytest.param(_claude_payload("max_tokens"), "length", id="truncated"),
        pytest.param(_claude_payload("refusal"), None, id="unknown"),
        pytest.param(_claude_payload(5), None, id="malformed"),
        pytest.param(_claude_payload(...), None, id="absent"),
        pytest.param(_claude_payload("stop_sequence"), "stop", id="stop-sequence"),
        pytest.param(_claude_payload("tool_use"), "tool_calls", id="tool-use"),
    ],
)
def test_claude_finish_reason(stdout: str, expected: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIGAI_HOME", str(tmp_path / "home"))
    executable = _fake_cli(tmp_path / "bin", "claude", stdout, probe=_CLAUDE_PROBE)
    result = ClaudeCLIAdapter(executable=str(executable)).invoke(_request())
    assert result.finish_reason == expected
    assert (result.output_text, result.cost_status, result.cost_usd) == ("fake answer", "provider_reported", 0.0)


# --- Codex CLI: its JSONL carries no stop reason --------------------------------------------------------------------


def _codex_stdout(*extra: dict[str, object]) -> str:
    events: list[dict[str, object]] = [
        {"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}},
        *extra,
        {"type": "turn.completed", "usage": {"input_tokens": 3, "output_tokens": 1}},
    ]
    return "".join(json.dumps(event) + "\n" for event in events)


_CODEX_PROBE = (
    'if [ "$1" = "--version" ]; then echo "codex-cli 0.160.0"; exit 0; fi\n'
    'if [ "$1" = "exec" ] && [ "$2" = "--help" ]; then echo "Usage: codex exec"; exit 0; fi\n'
    'if [ "$1" = "features" ]; then exit 0; fi'
)


@pytest.mark.parametrize(
    "stdout",
    [
        pytest.param(_codex_stdout(), id="normal"),
        pytest.param(_codex_stdout({"type": "turn.completed", "stop_reason": "max_tokens"}), id="truncated"),
        pytest.param(_codex_stdout({"type": "turn.completed", "finish_reason": "weird"}), id="unknown"),
        pytest.param(_codex_stdout({"type": "item.completed", "finish_reason": 7}), id="malformed"),
    ],
)
def test_codex_finish_reason_is_never_known(stdout: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from gigai.adapters.cli_probe import CodexLockdown

    monkeypatch.setenv("GIGAI_HOME", str(tmp_path / "home"))
    monkeypatch.setattr("gigai.adapters.codex_cli.codex_lockdown", lambda _exe: CodexLockdown(features=(), mcp_servers=()))
    executable = _fake_cli(tmp_path / "bin", "codex", stdout, probe=_CODEX_PROBE)
    result = CodexCLIAdapter(executable=str(executable)).invoke(InvocationRequest("codex-default", "codex", "default", "assess", "p", frozenset({"text"})))
    assert result.finish_reason is None
    assert result.output_text == "ok"


# --- deterministic: the pack never truncates ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        pytest.param({}, "stop", id="normal"),
        pytest.param({"max_output_tokens": 1}, "stop", id="truncated-request-is-still-whole"),
        pytest.param({"temperature": 0.0}, "stop", id="unknown-settings-echoed"),
        pytest.param({"tools": [TOOL]}, "stop", id="malformed-never-with-text-and-a-tool-call"),
    ],
)
def test_deterministic_finish_reason(settings: dict[str, object], expected: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "gigai.adapters.deterministic.pack_bytes",
        lambda: json.dumps({"responses": {"Summarise the synthetic source.": "canned synthetic answer"}}).encode("utf-8"),
    )
    assert DeterministicAdapter().invoke(_request(**settings)).finish_reason == expected


def test_deterministic_canned_responses_lay_over_the_pack(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "gigai.adapters.deterministic.pack_bytes",
        lambda: json.dumps({"responses": {"a": "pack a", "b": "pack b"}}).encode("utf-8"),
    )
    plain, canned = DeterministicAdapter(), DeterministicAdapter({"b": "canned b", "c": "canned c"})
    assert plain._responses == {"a": "pack a", "b": "pack b"}, "no argument is the pack, as before"
    assert canned._responses == {"a": "pack a", "b": "canned b", "c": "canned c"}
    assert canned.invoke(replace(_request(), prompt="c")).output_text == "canned c"


# --- the field itself ----------------------------------------------------------------------------------------------


def test_finish_reason_defaults_to_none_and_only_takes_core_words() -> None:
    base = dict(status="success", output_text="x", resolved_model="m", raw_usage={}, normalized_usage=NormalizedUsage(None, None, None), cost_status="unavailable")
    assert InvocationResult(**base).finish_reason is None  # type: ignore[arg-type]
    assert FINISH_REASONS == {"stop", "length", "tool_calls", "content_filter", "error", "unknown"}
    for word in sorted(FINISH_REASONS):
        assert InvocationResult(**base, finish_reason=word).finish_reason == word  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="finish_reason must be one of"):
        InvocationResult(**base, finish_reason="max_tokens")  # type: ignore[arg-type]
