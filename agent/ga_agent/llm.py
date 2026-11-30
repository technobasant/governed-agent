"""Chat models behind one small interface: Ollama by default, OpenAI and Anthropic optional.

`hosted-json:<model>` drives a local model runner once per call. The runner is the program
named by `GA_HOSTED_BIN`; it takes a JSON schema for structured output and prints a JSON
result, for runs that go through a local runner instead of an API key.

Plus two wrappers that make the agent testable without a model in CI: `RecordingModel`
writes every reply to a cassette keyed by the exact request, and `ReplayModel` serves
them back. A cassette miss is an error, not a fallback — if the prompt changed, the
recording is stale and should be redone, not silently approximated.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

import httpx
from pydantic import BaseModel, Field

Message = dict[str, Any]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]


class ToolCall(BaseModel):
    id: str = ""
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class ModelReply(BaseModel):
    content: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0


class ModelError(RuntimeError):
    pass


class ChatModel(Protocol):
    name: str

    async def chat(
        self,
        messages: list[Message],
        tools: list[ToolSpec],
        *,
        schema: dict[str, Any] | None = None,
    ) -> ModelReply: ...


def _parse_args(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return {"_unparsed": raw}
        return parsed if isinstance(parsed, dict) else {"_value": parsed}
    return {}


class OllamaModel:
    """Ollama's /api/chat with native tool calling. Deterministic options by default."""

    def __init__(
        self,
        model: str,
        *,
        base_url: str | None = None,
        options: dict[str, Any] | None = None,
        think: bool = False,
        timeout_s: float = 300.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.name = f"ollama:{model}"
        self.model = model
        self.base_url = (
            base_url or os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
        ).rstrip("/")
        self.options = {"temperature": 0, "seed": 0, "num_ctx": 16384, **(options or {})}
        self.think = think
        self._client = client or httpx.AsyncClient(timeout=timeout_s)

    @staticmethod
    def _messages(messages: list[Message]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for m in messages:
            if m["role"] == "assistant":
                item: dict[str, Any] = {"role": "assistant", "content": m.get("content", "")}
                if m.get("tool_calls"):
                    item["tool_calls"] = [
                        {"function": {"name": c["name"], "arguments": c["arguments"]}}
                        for c in m["tool_calls"]
                    ]
                out.append(item)
            elif m["role"] == "tool":
                out.append(
                    {"role": "tool", "content": m["content"], "tool_name": m.get("name", "")}
                )
            else:
                out.append({"role": m["role"], "content": m["content"]})
        return out

    async def chat(
        self,
        messages: list[Message],
        tools: list[ToolSpec],
        *,
        schema: dict[str, Any] | None = None,
    ) -> ModelReply:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": self._messages(messages),
            "stream": False,
            "options": self.options,
            "think": self.think,
        }
        if tools and schema is None:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.parameters,
                    },
                }
                for t in tools
            ]
        if schema is not None:
            body["format"] = schema
        try:
            resp = await self._client.post(f"{self.base_url}/api/chat", json=body)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise ModelError(f"ollama request failed: {exc}") from exc
        data = resp.json()
        msg = data.get("message") or {}
        calls = [
            ToolCall(
                name=c["function"]["name"], arguments=_parse_args(c["function"].get("arguments"))
            )
            for c in msg.get("tool_calls") or []
        ]
        return ModelReply(
            content=msg.get("content") or "",
            tool_calls=calls,
            tokens_in=int(data.get("prompt_eval_count") or 0),
            tokens_out=int(data.get("eval_count") or 0),
        )


class OpenAIModel:
    """OpenAI-compatible chat completions with tools. Optional; needs OPENAI_API_KEY."""

    def __init__(self, model: str, *, client: httpx.AsyncClient | None = None) -> None:
        self.name = f"openai:{model}"
        self.model = model
        self.base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        key = os.environ.get("OPENAI_API_KEY", "")
        self._client = client or httpx.AsyncClient(
            timeout=120, headers={"Authorization": f"Bearer {key}"}
        )

    @staticmethod
    def _messages(messages: list[Message]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for m in messages:
            if m["role"] == "assistant" and m.get("tool_calls"):
                out.append(
                    {
                        "role": "assistant",
                        "content": m.get("content") or None,
                        "tool_calls": [
                            {
                                "id": c["id"],
                                "type": "function",
                                "function": {
                                    "name": c["name"],
                                    "arguments": json.dumps(c["arguments"]),
                                },
                            }
                            for c in m["tool_calls"]
                        ],
                    }
                )
            elif m["role"] == "tool":
                out.append(
                    {"role": "tool", "tool_call_id": m["tool_call_id"], "content": m["content"]}
                )
            else:
                out.append({"role": m["role"], "content": m["content"]})
        return out

    async def chat(
        self,
        messages: list[Message],
        tools: list[ToolSpec],
        *,
        schema: dict[str, Any] | None = None,
    ) -> ModelReply:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": self._messages(messages),
            "temperature": 0,
        }
        if tools and schema is None:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.parameters,
                    },
                }
                for t in tools
            ]
        if schema is not None:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "finding", "schema": schema},
            }
        try:
            resp = await self._client.post(f"{self.base_url}/chat/completions", json=body)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise ModelError(f"openai request failed: {exc}") from exc
        data = resp.json()
        msg = data["choices"][0]["message"]
        usage = data.get("usage") or {}
        return ModelReply(
            content=msg.get("content") or "",
            tool_calls=[
                ToolCall(
                    id=c["id"],
                    name=c["function"]["name"],
                    arguments=_parse_args(c["function"].get("arguments")),
                )
                for c in msg.get("tool_calls") or []
            ],
            tokens_in=int(usage.get("prompt_tokens") or 0),
            tokens_out=int(usage.get("completion_tokens") or 0),
        )


class AnthropicModel:
    """Anthropic Messages API with tools. Optional; needs ANTHROPIC_API_KEY."""

    def __init__(self, model: str, *, client: httpx.AsyncClient | None = None) -> None:
        self.name = f"anthropic:{model}"
        self.model = model
        self._client = client or httpx.AsyncClient(
            timeout=120,
            headers={
                "x-api-key": os.environ.get("ANTHROPIC_API_KEY", ""),
                "anthropic-version": "2023-06-01",
            },
        )

    @staticmethod
    def _messages(messages: list[Message]) -> tuple[str, list[dict[str, Any]]]:
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        out: list[dict[str, Any]] = []
        for m in messages:
            if m["role"] == "system":
                continue
            if m["role"] == "assistant":
                blocks: list[dict[str, Any]] = []
                if m.get("content"):
                    blocks.append({"type": "text", "text": m["content"]})
                blocks += [
                    {"type": "tool_use", "id": c["id"], "name": c["name"], "input": c["arguments"]}
                    for c in m.get("tool_calls") or []
                ]
                out.append(
                    {"role": "assistant", "content": blocks or [{"type": "text", "text": ""}]}
                )
            elif m["role"] == "tool":
                out.append(
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": m["tool_call_id"],
                                "content": m["content"],
                            }
                        ],
                    }
                )
            else:
                out.append({"role": "user", "content": m["content"]})
        return system, out

    async def chat(
        self,
        messages: list[Message],
        tools: list[ToolSpec],
        *,
        schema: dict[str, Any] | None = None,
    ) -> ModelReply:
        system, msgs = self._messages(messages)
        body: dict[str, Any] = {
            "model": self.model,
            "max_tokens": 2048,
            "system": system,
            "messages": msgs,
            "temperature": 0,
        }
        specs = tools
        if schema is not None:
            specs = [ToolSpec("emit", "Return the result.", schema)]
            body["tool_choice"] = {"type": "tool", "name": "emit"}
        if specs:
            body["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.parameters}
                for t in specs
            ]
        try:
            resp = await self._client.post("https://api.anthropic.com/v1/messages", json=body)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise ModelError(f"anthropic request failed: {exc}") from exc
        data = resp.json()
        text = "".join(b.get("text", "") for b in data["content"] if b["type"] == "text")
        uses = [b for b in data["content"] if b["type"] == "tool_use"]
        usage = data.get("usage") or {}
        if schema is not None and uses:
            return ModelReply(
                content=json.dumps(uses[0]["input"]),
                tokens_in=int(usage.get("input_tokens") or 0),
                tokens_out=int(usage.get("output_tokens") or 0),
            )
        return ModelReply(
            content=text,
            tool_calls=[ToolCall(id=b["id"], name=b["name"], arguments=b["input"]) for b in uses],
            tokens_in=int(usage.get("input_tokens") or 0),
            tokens_out=int(usage.get("output_tokens") or 0),
        )


_RUNNER_TRANSIENT_STATUSES = frozenset({429, 500, 502, 503, 529})
_RUNNER_RETRY_DELAYS_S = (5.0, 20.0)
_RUNNER_MAX_ATTEMPTS = len(_RUNNER_RETRY_DELAYS_S) + 1
_RUNNER_TOOL_PROTOCOL = (
    "Reply only through the structured output. To call tools, put one or more calls in "
    "`tool_calls` (name and arguments exactly as the tool's parameters) and leave `content` "
    "empty. To answer without a tool, give `tool_calls` as an empty list and put the reply in "
    "`content`."
)
# `<binary> --version`, run once per process per binary and kept for the usage log.
_RUNNER_VERSIONS: dict[str, str] = {}
# A trailing parenthesised name after the version number, e.g. "2.1.322 (name)".
_VERSION_SUFFIX = re.compile(r"\s*\([^)]*\)\s*$")


async def _sleep(seconds: float) -> None:
    """The pause between retries; a module-level function so tests can patch it out."""
    await asyncio.sleep(seconds)


def _count(source: Any, *path: str) -> int:
    """An int at a nested key of a JSON object, 0 when any step is missing or not numeric."""
    for key in path:
        source = source.get(key) if isinstance(source, dict) else None
    return int(source) if isinstance(source, int | float) else 0


def _write_text(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")


def _append_line(path: str, line: str) -> None:
    with Path(path).open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def _result_event(stdout: bytes) -> dict[str, Any] | None:
    """The last `type == "result"` event of the runner's JSON output (one object or an array)."""
    try:
        data = json.loads(stdout)
    except ValueError:
        return None
    for event in reversed(data if isinstance(data, list) else [data]):
        if isinstance(event, dict) and event.get("type") == "result":
            return event
    return None


class HostedJsonModel:
    """A local model runner that accepts a JSON schema for structured output, run once per
    call, as a chat model.

    The runner is the program named by `GA_HOSTED_BIN`. It is stripped to a bare model call:
    no tools, no settings, no MCP servers, no slash commands, no session or memory, an empty
    working directory per call, and the API key variables removed from the child environment.
    Tool calls and structured output both go through `--json-schema`; the conversation is
    rendered as text on stdin.
    """

    def __init__(self, model: str, *, timeout_s: float = 300.0) -> None:
        self.name = f"hosted-json:{model}"
        self.model = model
        self.timeout_s = timeout_s

    @staticmethod
    def _system_text(
        messages: list[Message], tools: list[ToolSpec], schema: dict[str, Any] | None
    ) -> str:
        text = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        if tools and schema is None:
            listing = "\n\n".join(
                f"{t.name}: {t.description}\nparameters: {json.dumps(t.parameters)}" for t in tools
            )
            text += f"\n\n# Tools\n\n{listing}\n\n{_RUNNER_TOOL_PROTOCOL}"
        return text

    @staticmethod
    def _transcript(messages: list[Message]) -> str:
        blocks: list[str] = []
        for m in messages:
            if m["role"] == "system":
                continue
            if m["role"] == "assistant":
                block = f"[assistant]\n{m.get('content') or ''}"
                if m.get("tool_calls"):
                    calls = [
                        {"name": c["name"], "arguments": c["arguments"]} for c in m["tool_calls"]
                    ]
                    block += f"\ntool_calls: {json.dumps(calls, sort_keys=True)}"
                blocks.append(block)
            elif m["role"] == "tool":
                blocks.append(f"[tool result: {m.get('name', '')}]\n{m['content']}")
            else:
                blocks.append(f"[user]\n{m['content']}")
        return "\n\n".join(blocks)

    @staticmethod
    def _envelope(tools: list[ToolSpec]) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "tool_calls": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "enum": [t.name for t in tools]},
                            "arguments": {"type": "object"},
                        },
                        "required": ["name", "arguments"],
                    },
                },
                "content": {"type": "string"},
            },
            "required": ["tool_calls", "content"],
        }

    @staticmethod
    def _env() -> dict[str, str]:
        env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
        }
        env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
        return env

    async def _run(
        self, argv: list[str], stdin: bytes, cwd: str, env: dict[str, str]
    ) -> dict[str, Any]:
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=cwd,
                env=env,
            )
        except OSError as exc:
            raise ModelError(f"model runner could not start ({argv[0]!r}): {exc}") from exc
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(stdin), self.timeout_s)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
            raise ModelError(f"model runner timed out after {self.timeout_s:g}s") from None
        except asyncio.CancelledError:
            # The graph's deadline cancels the call; do not leave a model run behind.
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            raise
        event = _result_event(stdout)
        if event is not None:
            return event
        tail = stderr.decode("utf-8", "replace").strip()[-500:]
        if proc.returncode:
            raise ModelError(f"model runner exited {proc.returncode} with no result: {tail}")
        raise ModelError(f"model runner printed no result event; stderr: {tail}")

    @staticmethod
    async def _runner_version(binary: str, cwd: str, env: dict[str, str]) -> str:
        if binary not in _RUNNER_VERSIONS:
            version = "unknown"
            try:
                proc = await asyncio.create_subprocess_exec(
                    binary,
                    "--version",
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                    cwd=cwd,
                    env=env,
                )
                try:
                    stdout, _ = await asyncio.wait_for(proc.communicate(), 30)
                except TimeoutError:
                    proc.kill()
                    await proc.wait()
                else:
                    lines = stdout.decode("utf-8", "replace").strip().splitlines()
                    if lines:
                        version = _VERSION_SUFFIX.sub("", lines[0].strip()).strip() or version
            except OSError:
                pass
            _RUNNER_VERSIONS[binary] = version
        return _RUNNER_VERSIONS[binary]

    async def chat(
        self,
        messages: list[Message],
        tools: list[ToolSpec],
        *,
        schema: dict[str, Any] | None = None,
    ) -> ModelReply:
        binary = os.environ.get("GA_HOSTED_BIN")
        if not binary:
            raise ModelError("GA_HOSTED_BIN must point to the model runner (it is unset or empty)")
        mode = "schema" if schema is not None else "tools" if tools else "text"
        out_schema = schema if schema is not None else self._envelope(tools) if tools else None
        env = self._env()
        stdin = self._transcript(messages).encode("utf-8")
        with tempfile.TemporaryDirectory(prefix="ga-hosted-") as tmp:
            prompt_file = Path(tmp) / "system-prompt.txt"
            _write_text(prompt_file, self._system_text(messages, tools, schema))
            argv = [
                binary,
                "-p",
                "--output-format",
                "json",
                "--no-session-persistence",
                "--model",
                self.model,
                "--setting-sources",
                "",
                "--tools",
                "",
                "--strict-mcp-config",
                "--disable-slash-commands",
                "--system-prompt-file",
                str(prompt_file),
            ]
            if out_schema is not None:
                argv += ["--json-schema", json.dumps(out_schema)]
            attempt = 0
            while True:
                attempt += 1
                started = time.perf_counter()
                result = await self._run(argv, stdin, tmp, env)
                wall_ms = round((time.perf_counter() - started) * 1000)
                if not result.get("is_error"):
                    break
                # `subtype` stays "success" on API errors; only `is_error` is trusted.
                status = result.get("api_error_status")
                if status in _RUNNER_TRANSIENT_STATUSES and attempt < _RUNNER_MAX_ATTEMPTS:
                    await _sleep(_RUNNER_RETRY_DELAYS_S[attempt - 1])
                    continue
                raise ModelError(
                    f"model runner reported an error (status {status}): "
                    f"{str(result.get('result') or '')[:500]}"
                )
            usage_log = os.environ.get("GA_USAGE_LOG")
            version = await self._runner_version(binary, tmp, env) if usage_log else ""
        usage = result.get("usage") or {}
        reply = self._reply(result, mode)
        reply.tokens_in = (
            _count(usage, "input_tokens")
            + _count(usage, "cache_creation_input_tokens")
            + _count(usage, "cache_read_input_tokens")
        )
        reply.tokens_out = _count(usage, "output_tokens")
        if usage_log:
            by_model = result.get("modelUsage")
            resolved = self.model
            if isinstance(by_model, dict) and by_model:
                resolved = max(by_model, key=lambda k: _count(by_model, k, "outputTokens"))
            record = {
                "ts": datetime.now(UTC).isoformat(),
                "model_spec": self.name,
                "resolved_model": resolved,
                "runner_version": version,
                "mode": mode,
                "input_tokens": _count(usage, "input_tokens"),
                "cache_creation_input_tokens": _count(usage, "cache_creation_input_tokens"),
                "cache_creation_1h": _count(usage, "cache_creation", "ephemeral_1h_input_tokens"),
                "cache_creation_5m": _count(usage, "cache_creation", "ephemeral_5m_input_tokens"),
                "cache_read_input_tokens": _count(usage, "cache_read_input_tokens"),
                "output_tokens": _count(usage, "output_tokens"),
                "thinking_tokens": _count(usage, "output_tokens_details", "thinking_tokens"),
                "duration_ms": _count(result, "duration_ms"),
                "duration_api_ms": _count(result, "duration_api_ms"),
                # Wall time of the successful attempt; `attempts` says how many it took.
                "wall_ms": wall_ms,
                "num_turns": _count(result, "num_turns"),
                "total_cost_usd": result.get("total_cost_usd"),
                "attempts": attempt,
            }
            _append_line(usage_log, json.dumps(record))
        return reply

    @staticmethod
    def _reply(result: dict[str, Any], mode: str) -> ModelReply:
        text = str(result.get("result") or "")
        structured = result.get("structured_output")
        if mode == "schema":
            return ModelReply(content=text if structured is None else json.dumps(structured))
        if mode == "text" or not isinstance(structured, dict):
            # No tools offered, or the runner returned no envelope: the text is the reply.
            return ModelReply(content=text)
        try:
            calls = [
                # The id is "" like Ollama's: the graph replaces every id with its own
                # `q<n>` before it is stored or sent back, so an empty one is safe, and it
                # keeps replies (and so cassettes) deterministic.
                ToolCall(name=str(c["name"]), arguments=_parse_args(c.get("arguments")))
                for c in structured.get("tool_calls") or []
            ]
        except (KeyError, TypeError, AttributeError) as exc:
            raise ModelError(
                f"model runner returned a malformed tool_calls envelope: {exc}"
            ) from exc
        return ModelReply(content=str(structured.get("content") or ""), tool_calls=calls)


class ScriptedModel:
    """A deterministic model for tests and demos: a function from the request to a reply."""

    def __init__(
        self,
        handler: Callable[[list[Message], list[ToolSpec], dict[str, Any] | None], ModelReply],
        name: str = "scripted",
    ) -> None:
        self.name = name
        self._handler = handler

    async def chat(
        self,
        messages: list[Message],
        tools: list[ToolSpec],
        *,
        schema: dict[str, Any] | None = None,
    ) -> ModelReply:
        return self._handler(messages, tools, schema)


def request_key(
    model: str, messages: list[Message], tools: list[ToolSpec], schema: dict[str, Any] | None
) -> str:
    payload = {
        "model": model,
        "messages": messages,
        "tools": [[t.name, t.parameters] for t in tools],
        "schema": schema,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


class CassetteMiss(ModelError):
    pass


class RecordingModel:
    """Passes through to a real model and appends every exchange to a JSONL cassette."""

    def __init__(self, inner: ChatModel, cassette: Path) -> None:
        self.inner = inner
        self.name = inner.name
        self.cassette = cassette
        cassette.parent.mkdir(parents=True, exist_ok=True)

    async def chat(
        self,
        messages: list[Message],
        tools: list[ToolSpec],
        *,
        schema: dict[str, Any] | None = None,
    ) -> ModelReply:
        reply = await self.inner.chat(messages, tools, schema=schema)
        key = request_key(self.name, messages, tools, schema)
        with self.cassette.open("a") as fh:
            fh.write(json.dumps({"key": key, "reply": reply.model_dump()}) + "\n")
        return reply


class ReplayModel:
    """Serves recorded replies. Same request in, same reply out; anything else is an error."""

    def __init__(self, cassette: Path, name: str) -> None:
        self.name = name
        self._replies: dict[str, ModelReply] = {}
        for line in cassette.read_text().splitlines():
            if line.strip():
                item = json.loads(line)
                self._replies[item["key"]] = ModelReply.model_validate(item["reply"])

    async def chat(
        self,
        messages: list[Message],
        tools: list[ToolSpec],
        *,
        schema: dict[str, Any] | None = None,
    ) -> ModelReply:
        key = request_key(self.name, messages, tools, schema)
        try:
            return self._replies[key]
        except KeyError:
            raise CassetteMiss(
                f"no recorded reply for this request ({key[:12]}); the prompt or tool results "
                "changed since the cassette was recorded — re-record it"
            ) from None


def model_from_spec(spec: str) -> ChatModel:
    """`ollama:qwen3:8b`, `openai:<model>`, `anthropic:<model>`, `hosted-json:<model>` (a local
    model runner that takes a JSON schema, e.g. `hosted-json:claude-sonnet-5-5`),
    `replay:<cassette>@<model>` or `demo` (the deterministic stand-in used by the demo and the
    browser test)."""
    if spec == "demo":
        from ga_agent.demo_model import DemoModel

        return DemoModel()
    kind, _, rest = spec.partition(":")
    if kind == "ollama":
        return OllamaModel(rest, think=os.environ.get("GA_OLLAMA_THINK", "0") == "1")
    if kind == "openai":
        return OpenAIModel(rest)
    if kind == "anthropic":
        return AnthropicModel(rest)
    if kind == "hosted-json":
        return HostedJsonModel(rest)
    if kind == "replay":
        path, _, name = rest.partition("@")
        return ReplayModel(Path(path), name)
    raise ValueError(f"unknown model spec {spec!r}")
