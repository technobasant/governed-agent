"""The hosted-json provider, against a fake model-runner executable.

The fake records its argv, stdin, environment and system-prompt file for every call and prints
a canned reply from a plan, so nothing here starts a real model runner or spends quota.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from ga_agent import llm
from ga_agent.llm import (
    HostedJsonModel,
    Message,
    ModelError,
    ModelReply,
    RecordingModel,
    ReplayModel,
    ToolSpec,
    model_from_spec,
)

FAKE_SCRIPT = r"""
import json
import os
import sys
import time

root = os.environ["FAKE_DIR"]
argv = sys.argv[1:]
if argv == ["--version"]:
    with open(os.path.join(root, "version_calls"), "a") as fh:
        fh.write("x\n")
    print("9.9.9 (fake runner)")
    print("second line is ignored")
    sys.exit(0)

system = ""
if "--system-prompt-file" in argv:
    with open(argv[argv.index("--system-prompt-file") + 1], encoding="utf-8") as fh:
        system = fh.read()
record = {
    "argv": sys.argv,
    "stdin": sys.stdin.buffer.read().decode("utf-8"),
    "env": dict(os.environ),
    "cwd": os.getcwd(),
    "system": system,
    "pid": os.getpid(),
}
with open(os.path.join(root, "calls.jsonl"), "a") as fh:
    fh.write(json.dumps(record) + "\n")

with open(os.path.join(root, "plan.json")) as fh:
    plan = json.load(fh)
done = sum(1 for _ in open(os.path.join(root, "calls.jsonl")))
step = plan[min(done, len(plan)) - 1]
if step.get("sleep"):
    time.sleep(step["sleep"])
if step.get("stderr"):
    sys.stderr.write(step["stderr"])
out = step.get("stdout")
if out is not None:
    sys.stdout.write(out if isinstance(out, str) else json.dumps(out))
sys.exit(step.get("exit", 0))
"""

TOOLS = [
    ToolSpec("query_warehouse", "Run a read-only query.", {"type": "object", "required": ["sql"]}),
    ToolSpec("propose_action", "Propose a change.", {"type": "object"}),
]
CONVERSATION: list[Message] = [
    {"role": "system", "content": "be careful"},
    {"role": "system", "content": "cite your rows"},
    {"role": "user", "content": "how many orders?"},
    {
        "role": "assistant",
        "content": "",
        "tool_calls": [{"id": "q1", "name": "query_warehouse", "arguments": {"sql": "SELECT 1"}}],
    },
    {"role": "tool", "tool_call_id": "q1", "name": "query_warehouse", "content": '{"rows": [[1]]}'},
    {"role": "assistant", "content": "one order"},
]
PROMPT_SECRET = "zebra-mauve-7731"


def result_event(**over: Any) -> dict[str, Any]:
    event: dict[str, Any] = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "api_error_status": None,
        "result": "plain answer",
        "duration_ms": 1200,
        "duration_api_ms": 1100,
        "num_turns": 1,
        "total_cost_usd": 0.0123,
        "usage": {
            "input_tokens": 3,
            "cache_creation_input_tokens": 100,
            "cache_read_input_tokens": 40,
            "output_tokens": 25,
            "output_tokens_details": {"thinking_tokens": 7},
            "cache_creation": {"ephemeral_1h_input_tokens": 60, "ephemeral_5m_input_tokens": 40},
        },
        "modelUsage": {
            "claude-haiku-x": {"outputTokens": 2},
            "claude-sonnet-x": {"outputTokens": 23},
        },
    }
    event.update(over)
    return event


def envelope(calls: list[dict[str, Any]], content: str = "") -> dict[str, Any]:
    return result_event(result="", structured_output={"tool_calls": calls, "content": content})


class FakeRunner:
    def __init__(self, root: Path) -> None:
        self.root = root

    def plan(self, *steps: dict[str, Any]) -> None:
        (self.root / "plan.json").write_text(json.dumps(list(steps)))

    def reply(self, stdout: Any) -> None:
        self.plan({"stdout": stdout})

    @property
    def calls(self) -> list[dict[str, Any]]:
        path = self.root / "calls.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    @property
    def version_calls(self) -> int:
        path = self.root / "version_calls"
        return len(path.read_text().splitlines()) if path.exists() else 0

    @staticmethod
    def flag(call: dict[str, Any], name: str) -> str:
        return str(call["argv"][call["argv"].index(name) + 1])


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeRunner:
    root = tmp_path / "fake"
    root.mkdir()
    (root / "fake_runner.py").write_text(FAKE_SCRIPT)
    wrapper = root / "runner"
    wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{root / "fake_runner.py"}" "$@"\n')
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("GA_HOSTED_BIN", str(wrapper))
    monkeypatch.setenv("FAKE_DIR", str(root))
    monkeypatch.delenv("GA_USAGE_LOG", raising=False)
    runner = FakeRunner(root)
    runner.reply(result_event())
    return runner


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    waited: list[float] = []

    async def no_sleep(seconds: float) -> None:
        waited.append(seconds)

    monkeypatch.setattr(llm, "_sleep", no_sleep)
    return waited


async def test_argv_carries_every_isolation_flag_and_the_model(fake: FakeRunner) -> None:
    await HostedJsonModel("claude-sonnet-5-5").chat(CONVERSATION, [])
    (call,) = fake.calls
    argv = call["argv"]  # argv[0] is the fake's own script: the wrapper at GA_HOSTED_BIN ran it
    assert argv[1:-1] == [
        "-p",
        "--output-format",
        "json",
        "--no-session-persistence",
        "--model",
        "claude-sonnet-5-5",
        "--setting-sources",
        "",
        "--tools",
        "",
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--system-prompt-file",
    ]
    assert "--json-schema" not in argv
    # The system file sits in the per-call working directory, which is gone afterwards.
    assert same_dir(argv[-1], call["cwd"])
    assert not exists(call["cwd"])


async def test_each_call_gets_a_fresh_working_directory(fake: FakeRunner) -> None:
    model = HostedJsonModel("m")
    await model.chat(CONVERSATION, [])
    await model.chat(CONVERSATION, [])
    first, second = fake.calls
    assert first["cwd"] != second["cwd"]


async def test_api_key_variables_are_stripped_and_auto_memory_is_off(
    fake: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-reach-the-runner")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "token-should-not-reach-the-runner")
    monkeypatch.setenv("GA_KEEP_ME", "yes")
    await HostedJsonModel("m").chat(CONVERSATION, [])
    env = fake.calls[0]["env"]
    assert "ANTHROPIC_API_KEY" not in env
    assert "ANTHROPIC_AUTH_TOKEN" not in env
    assert env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"
    assert env["GA_KEEP_ME"] == "yes"
    assert os.environ["ANTHROPIC_API_KEY"] == "sk-should-not-reach-the-runner"


async def test_system_file_lists_tools_only_when_there_are_tools_and_no_schema(
    fake: FakeRunner,
) -> None:
    model = HostedJsonModel("m")
    fake.reply(envelope([]))
    await model.chat(CONVERSATION, TOOLS)
    await model.chat(CONVERSATION, TOOLS, schema={"type": "object"})
    fake.reply(result_event())
    await model.chat(CONVERSATION, [])
    with_tools, with_schema, no_tools = (c["system"] for c in fake.calls)

    assert with_tools.startswith("be careful\n\ncite your rows\n\n")
    assert "query_warehouse: Run a read-only query." in with_tools
    assert 'parameters: {"type": "object", "required": ["sql"]}' in with_tools
    assert "propose_action: Propose a change." in with_tools
    assert with_tools.endswith(
        "Reply only through the structured output. To call tools, put one or more calls in "
        "`tool_calls` (name and arguments exactly as the tool's parameters) and leave "
        "`content` empty. To answer without a tool, give `tool_calls` as an empty list and put "
        "the reply in `content`."
    )
    assert with_schema == no_tools == "be careful\n\ncite your rows"


async def test_transcript_renders_user_assistant_with_tool_calls_and_tool_messages(
    fake: FakeRunner,
) -> None:
    conversation: list[Message] = [
        *CONVERSATION,
        {
            "role": "assistant",
            "content": "checking",
            "tool_calls": [
                {"id": "q2", "name": "query_warehouse", "arguments": {"sql": "b", "a": 1}}
            ],
        },
    ]
    await HostedJsonModel("m").chat(conversation, [])
    assert fake.calls[0]["stdin"] == (
        "[user]\nhow many orders?\n\n"
        "[assistant]\n\n"
        'tool_calls: [{"arguments": {"sql": "SELECT 1"}, "name": "query_warehouse"}]\n\n'
        '[tool result: query_warehouse]\n{"rows": [[1]]}\n\n'
        "[assistant]\none order\n\n"
        "[assistant]\nchecking\n"
        'tool_calls: [{"arguments": {"a": 1, "sql": "b"}, "name": "query_warehouse"}]'
    )


async def test_non_ascii_survives_the_round_trip(fake: FakeRunner) -> None:
    conversation: list[Message] = [{"role": "user", "content": "café — 日本"}]
    await HostedJsonModel("m").chat(conversation, [])
    assert fake.calls[0]["stdin"] == "[user]\ncafé — 日本"


async def test_the_envelope_schema_with_the_tool_name_enum_is_passed(fake: FakeRunner) -> None:
    fake.reply(envelope([]))
    await HostedJsonModel("m").chat(CONVERSATION, TOOLS)
    sent = json.loads(FakeRunner.flag(fake.calls[0], "--json-schema"))
    assert sent == {
        "type": "object",
        "properties": {
            "tool_calls": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "enum": ["query_warehouse", "propose_action"]},
                        "arguments": {"type": "object"},
                    },
                    "required": ["name", "arguments"],
                },
            },
            "content": {"type": "string"},
        },
        "required": ["tool_calls", "content"],
    }


async def test_tool_calls_are_mapped_with_empty_ids_and_token_totals(fake: FakeRunner) -> None:
    fake.reply(
        envelope(
            [
                {"name": "query_warehouse", "arguments": {"sql": "SELECT 2"}},
                {"name": "propose_action", "arguments": '{"reason": "x"}'},
                {"name": "query_warehouse"},
            ]
        )
    )
    out = await HostedJsonModel("m").chat(CONVERSATION, TOOLS)
    assert [(c.id, c.name, c.arguments) for c in out.tool_calls] == [
        ("", "query_warehouse", {"sql": "SELECT 2"}),
        ("", "propose_action", {"reason": "x"}),
        ("", "query_warehouse", {}),
    ]
    assert out.content == ""
    assert (out.tokens_in, out.tokens_out) == (3 + 100 + 40, 25)


async def test_an_envelope_with_no_calls_is_a_plain_answer(fake: FakeRunner) -> None:
    fake.reply(envelope([], content="There were 12 orders."))
    out = await HostedJsonModel("m").chat(CONVERSATION, TOOLS)
    assert out.tool_calls == []
    assert out.content == "There were 12 orders."


async def test_a_missing_envelope_falls_back_to_the_result_text(fake: FakeRunner) -> None:
    fake.reply(result_event(result="just words"))
    out = await HostedJsonModel("m").chat(CONVERSATION, TOOLS)
    assert out.content == "just words"
    assert out.tool_calls == []


async def test_a_malformed_envelope_is_a_model_error(fake: FakeRunner) -> None:
    fake.reply(envelope([{"arguments": {}}]))
    with pytest.raises(ModelError, match="malformed tool_calls"):
        await HostedJsonModel("m").chat(CONVERSATION, TOOLS)
    fake.reply(envelope(["query_warehouse"]))  # type: ignore[list-item]
    with pytest.raises(ModelError, match="malformed tool_calls"):
        await HostedJsonModel("m").chat(CONVERSATION, TOOLS)


async def test_schema_mode_returns_the_structured_output_as_json(fake: FakeRunner) -> None:
    schema = {"type": "object", "properties": {"status": {"type": "string"}}}
    fake.reply(result_event(result="ignored", structured_output={"status": "answered", "n": 2}))
    out = await HostedJsonModel("m").chat(CONVERSATION, TOOLS, schema=schema)
    assert json.loads(out.content) == {"status": "answered", "n": 2}
    assert out.tool_calls == []
    assert json.loads(FakeRunner.flag(fake.calls[0], "--json-schema")) == schema


async def test_schema_mode_falls_back_to_the_result_text(fake: FakeRunner) -> None:
    fake.reply(result_event(result='{"status": "x"}'))
    out = await HostedJsonModel("m").chat(CONVERSATION, [], schema={"type": "object"})
    assert out.content == '{"status": "x"}'


async def test_plain_mode_returns_the_result_text(fake: FakeRunner) -> None:
    out = await HostedJsonModel("m").chat(CONVERSATION, [])
    assert out == ModelReply(content="plain answer", tokens_in=143, tokens_out=25)
    assert "--json-schema" not in fake.calls[0]["argv"]


async def test_an_event_array_uses_the_last_result_event(fake: FakeRunner) -> None:
    fake.reply(
        [
            {"type": "system", "subtype": "init"},
            result_event(result="stale"),
            {"type": "assistant", "message": {}},
            result_event(result="final"),
            {"type": "log"},
        ]
    )
    assert (await HostedJsonModel("m").chat(CONVERSATION, [])).content == "final"


async def test_stdout_with_no_result_event_is_a_model_error(fake: FakeRunner) -> None:
    for stdout in ('[{"type": "system"}]', '{"type": "assistant"}', "not json at all", '"text"'):
        fake.reply(stdout)
        with pytest.raises(ModelError, match="no result event"):
            await HostedJsonModel("m").chat(CONVERSATION, [])


async def test_a_non_transient_error_raises_without_retrying(
    fake: FakeRunner, sleeps: list[float]
) -> None:
    fake.plan(
        {
            "stdout": result_event(is_error=True, api_error_status=400, result="bad request"),
            "exit": 1,
        }
    )
    with pytest.raises(ModelError, match=r"status 400.*bad request"):
        await HostedJsonModel("m").chat(CONVERSATION, [])
    assert len(fake.calls) == 1
    assert sleeps == []


async def test_an_error_with_no_status_is_not_retried(
    fake: FakeRunner, sleeps: list[float]
) -> None:
    fake.reply(result_event(is_error=True, result="Not authorized"))
    with pytest.raises(ModelError, match=r"status None.*Not authorized"):
        await HostedJsonModel("m").chat(CONVERSATION, [])
    assert len(fake.calls) == 1


async def test_a_transient_529_is_retried_then_succeeds(
    fake: FakeRunner, sleeps: list[float]
) -> None:
    overloaded = {
        "stdout": result_event(is_error=True, api_error_status=529, result="overloaded"),
        "exit": 1,
    }
    fake.plan(overloaded, {"stdout": result_event(result="recovered")})
    out = await HostedJsonModel("m").chat(CONVERSATION, [])
    assert out.content == "recovered"
    assert len(fake.calls) == 2
    assert sleeps == [5.0]


async def test_every_transient_status_is_retried(fake: FakeRunner, sleeps: list[float]) -> None:
    for status in (429, 500, 502, 503, 529):
        fake.plan(
            {"stdout": result_event(is_error=True, api_error_status=status, result="x")},
            {"stdout": result_event(result=f"ok {status}")},
        )
        (fake.root / "calls.jsonl").unlink(missing_ok=True)
        assert (await HostedJsonModel("m").chat(CONVERSATION, [])).content == f"ok {status}"
    assert sleeps == [5.0] * 5


async def test_retries_are_exhausted_after_three_attempts(
    fake: FakeRunner, sleeps: list[float]
) -> None:
    fake.plan(
        {
            "stdout": result_event(is_error=True, api_error_status=503, result="unavailable"),
            "exit": 1,
        }
    )
    with pytest.raises(ModelError, match=r"status 503.*unavailable"):
        await HostedJsonModel("m").chat(CONVERSATION, [])
    assert len(fake.calls) == 3
    assert sleeps == [5.0, 20.0]


async def test_a_non_zero_exit_with_no_result_reports_the_stderr_tail(fake: FakeRunner) -> None:
    fake.plan({"stderr": "x" * 2000 + "boom: bad flag", "exit": 2})
    with pytest.raises(ModelError, match=r"exited 2.*boom: bad flag") as caught:
        await HostedJsonModel("m").chat(CONVERSATION, [])
    assert len(str(caught.value)) < 700


async def test_a_binary_that_cannot_start_is_a_model_error(
    fake: FakeRunner, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("GA_HOSTED_BIN", str(tmp_path / "no-such-runner"))
    with pytest.raises(ModelError, match="could not start"):
        await HostedJsonModel("m").chat(CONVERSATION, [])


@pytest.mark.parametrize("value", [None, ""])
async def test_an_unset_or_empty_runner_variable_is_a_model_error(
    fake: FakeRunner, monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv("GA_HOSTED_BIN")
    else:
        monkeypatch.setenv("GA_HOSTED_BIN", value)
    with pytest.raises(ModelError, match="GA_HOSTED_BIN must point to the model runner"):
        await HostedJsonModel("m").chat(CONVERSATION, [])
    assert fake.calls == []


def same_dir(file: str, directory: str) -> bool:
    return Path(file).parent.resolve() == Path(directory).resolve()


def exists(path: str) -> bool:
    return Path(path).exists()


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def wait_until(condition: Any, seconds: float = 10.0) -> bool:
    for _ in range(int(seconds / 0.05)):
        if condition():
            return True
        await asyncio.sleep(0.05)
    return False


async def test_a_timeout_kills_the_process_and_raises(
    fake: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The pid comes from the parent's Process object, not from the fake's own
    # record: under load the fake can take longer than the 0.5 s timeout to
    # start, and is then killed before it writes calls.jsonl.
    spawned: list[int] = []
    real_exec = asyncio.create_subprocess_exec

    async def recording_exec(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
        proc = await real_exec(*args, **kwargs)
        if "--version" not in args:
            spawned.append(proc.pid)
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", recording_exec)
    fake.plan({"sleep": 60, "stdout": result_event()})
    with pytest.raises(ModelError, match=r"timed out after 0\.5s"):
        await HostedJsonModel("m", timeout_s=0.5).chat(CONVERSATION, [])
    assert len(spawned) == 1
    assert await wait_until(lambda: not alive(spawned[0]))


async def test_cancelling_the_call_kills_the_process(fake: FakeRunner) -> None:
    fake.plan({"sleep": 60, "stdout": result_event()})
    task = asyncio.create_task(HostedJsonModel("m").chat(CONVERSATION, []))
    assert await wait_until(lambda: bool(fake.calls))
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    pid = fake.calls[0]["pid"]
    assert await wait_until(lambda: not alive(pid))


async def test_the_usage_log_gets_one_line_per_call_without_prompt_text(
    fake: FakeRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "usage" / "log.jsonl"
    log.parent.mkdir()
    monkeypatch.setenv("GA_USAGE_LOG", str(log))
    secret_conversation: list[Message] = [
        {"role": "system", "content": f"system {PROMPT_SECRET}"},
        {"role": "user", "content": f"user {PROMPT_SECRET}"},
    ]
    model = HostedJsonModel("claude-sonnet-5-5")
    fake.reply(envelope([]))
    await model.chat(secret_conversation, TOOLS)
    fake.reply(result_event(structured_output={"a": 1}))
    await model.chat(secret_conversation, [], schema={"type": "object"})
    fake.reply(result_event(result=f"echo {PROMPT_SECRET}"))
    await model.chat(secret_conversation, [])

    raw = log.read_text()
    lines = [json.loads(line) for line in raw.splitlines()]
    assert [line["mode"] for line in lines] == ["tools", "schema", "text"]
    first = lines[0]
    assert set(first) == {
        "ts",
        "model_spec",
        "resolved_model",
        "runner_version",
        "mode",
        "input_tokens",
        "cache_creation_input_tokens",
        "cache_creation_1h",
        "cache_creation_5m",
        "cache_read_input_tokens",
        "output_tokens",
        "thinking_tokens",
        "duration_ms",
        "duration_api_ms",
        "wall_ms",
        "num_turns",
        "total_cost_usd",
        "attempts",
    }
    assert first["model_spec"] == "hosted-json:claude-sonnet-5-5"
    assert first["resolved_model"] == "claude-sonnet-x"
    assert first["runner_version"] == "9.9.9"
    assert (first["input_tokens"], first["cache_creation_input_tokens"]) == (3, 100)
    assert (first["cache_creation_1h"], first["cache_creation_5m"]) == (60, 40)
    assert (first["cache_read_input_tokens"], first["output_tokens"]) == (40, 25)
    assert first["thinking_tokens"] == 7
    assert (first["duration_ms"], first["duration_api_ms"], first["num_turns"]) == (1200, 1100, 1)
    assert first["total_cost_usd"] == 0.0123
    assert first["attempts"] == 1
    assert isinstance(first["wall_ms"], int) and first["wall_ms"] >= 0
    assert first["ts"].endswith("+00:00")
    # The reply text of the third call echoed the secret; the log must not carry it.
    assert PROMPT_SECRET not in raw
    assert str(tmp_path) not in raw
    # `--version` ran once for the three calls.
    assert fake.version_calls == 1


async def test_the_usage_log_records_attempts_and_falls_back_to_the_requested_model(
    fake: FakeRunner, sleeps: list[float], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "log.jsonl"
    monkeypatch.setenv("GA_USAGE_LOG", str(log))
    flaky = {"stdout": result_event(is_error=True, api_error_status=429, result="slow down")}
    bare = result_event()
    del bare["modelUsage"], bare["usage"]
    fake.plan(flaky, flaky, {"stdout": bare})
    await HostedJsonModel("my-model").chat(CONVERSATION, [])
    (line,) = (json.loads(entry) for entry in log.read_text().splitlines())
    assert line["attempts"] == 3
    assert line["resolved_model"] == "my-model"
    assert (line["input_tokens"], line["output_tokens"], line["cache_creation_1h"]) == (0, 0, 0)
    assert sleeps == [5.0, 20.0]


async def test_no_version_probe_when_the_usage_log_is_unset(fake: FakeRunner) -> None:
    await HostedJsonModel("m").chat(CONVERSATION, [])
    assert fake.version_calls == 0


async def test_an_unknown_runner_version_is_logged_as_unknown(
    fake: FakeRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "log.jsonl"
    monkeypatch.setenv("GA_USAGE_LOG", str(log))
    # A binary that prints nothing for --version: the version is "unknown", the call still works.
    wrapper = fake.root / "silent"
    wrapper.write_text(
        f'#!/bin/sh\n[ "$1" = "--version" ] && exit 0\nexec "{sys.executable}" '
        f'"{fake.root / "fake_runner.py"}" "$@"\n'
    )
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("GA_HOSTED_BIN", str(wrapper))
    await HostedJsonModel("m").chat(CONVERSATION, [])
    assert json.loads(log.read_text())["runner_version"] == "unknown"


def test_model_from_spec_builds_the_hosted_json_model() -> None:
    model = model_from_spec("hosted-json:x")
    assert isinstance(model, HostedJsonModel)
    assert model.name == "hosted-json:x"
    assert model.model == "x"
    assert model.timeout_s == 300.0
    assert model_from_spec("hosted-json:claude-sonnet-5-5").name == "hosted-json:claude-sonnet-5-5"


async def test_recording_and_replay_round_trip_under_the_new_name(
    fake: FakeRunner, tmp_path: Path
) -> None:
    fake.reply(envelope([{"name": "query_warehouse", "arguments": {"sql": "SELECT 5"}}]))
    cassette = tmp_path / "cassette.jsonl"
    recorder = RecordingModel(model_from_spec("hosted-json:x"), cassette)
    recorded = await recorder.chat(CONVERSATION, TOOLS)
    assert recorder.name == "hosted-json:x"
    assert len(fake.calls) == 1

    replay = ReplayModel(cassette, recorder.name)
    replayed = await replay.chat(CONVERSATION, TOOLS)
    assert replayed == recorded
    assert replayed.tool_calls[0].arguments == {"sql": "SELECT 5"}
    assert len(fake.calls) == 1
