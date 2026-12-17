"""The real ``seekrelay-mcp`` process over stdio, against a local fake SearXNG."""

from __future__ import annotations

import importlib.util
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import mcp_types as types
import pytest
from mcp import Client, StdioServerParameters

from seekrelay_mcp.server import _config_message

from .conftest import FakeSearXNG

COMMAND = [sys.executable, "-m", "seekrelay_mcp"]
# With seekrelay[extract] installed, SeekRelay enables its provider "local" by default:
# it extracts pages and cannot search.
EXTRACT_EXTRA = importlib.util.find_spec("trafilatura") is not None
needs_extract = pytest.mark.skipif(not EXTRACT_EXTRA, reason="seekrelay[extract] not installed")
without_extract = pytest.mark.skipif(EXTRACT_EXTRA, reason="seekrelay[extract] is installed")
EMAIL = "jane.roe@example.net"


def clean_env(**values: str) -> dict[str, str]:
    """Only what Python needs: no API key or proxy from the developer's shell gets in."""
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "SYSTEMROOT", "LANG")}
    env["PYTHONUNBUFFERED"] = "1"
    env.update(values)
    return env


def searxng_env(server: FakeSearXNG, **values: str) -> dict[str, str]:
    return clean_env(SEARXNG_BASE_URL=server.url, SEEKRELAY_PROVIDERS="searxng", **values)


def run(args: list[str], env: dict[str, str], stdin: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        COMMAND + args, input=stdin, env=env, capture_output=True, text=True, timeout=60
    )


# ---------------------------------------------------------------------- smoke via the SDK


@pytest.mark.parametrize("mode", ["legacy", "2026-07-28"])
async def test_smoke_through_the_sdk_client(searxng: FakeSearXNG, mode: str) -> None:
    params = StdioServerParameters(command=COMMAND[0], args=COMMAND[1:], env=searxng_env(searxng))
    async with Client(params, mode=mode) as client:
        expected = "2025-11-25" if mode == "legacy" else "2026-07-28"
        assert client.protocol_version == expected
        names = [t.name for t in (await client.list_tools()).tools]
        found = await client.call_tool(
            "web_search", {"query": "open source search", "max_results": 2}
        )
        rejected = await client.call_tool("web_search", {"query": f"mail {EMAIL}"})
    assert names == ["web_search"]
    assert not found.is_error
    assert isinstance(found.structured_content, dict)
    assert found.structured_content["provider"] == "searxng"
    urls = [r["url"] for r in found.structured_content["results"]]
    assert urls == ["https://example.com/one", "https://example.org/two"]
    assert found.structured_content["results"][0]["source_engines"] == ["duckduckgo"]
    assert rejected.is_error
    item = rejected.content[0]
    assert isinstance(item, types.TextContent)
    assert item.text == "query_rejected: query contains email; remove it and retry"
    assert all(EMAIL.split("@")[0] not in q for q in searxng.queries)


# ---------------------------------------------------------------------- the raw wire


def rpc(id_: int | None, method: str, params: dict[str, Any] | None = None) -> str:
    message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
    if id_ is not None:
        message["id"] = id_
    if params is not None:
        message["params"] = params
    return json.dumps(message) + "\n"


INIT_PARAMS = {
    "protocolVersion": "2025-11-25",
    "capabilities": {},
    "clientInfo": {"name": "test", "version": "0"},
}


def test_stdout_is_protocol_only_and_stderr_has_no_query(searxng: FakeSearXNG) -> None:
    stdin = (
        rpc(
            1,
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "0"},
            },
        )
        + rpc(None, "notifications/initialized")
        + rpc(2, "tools/call", {"name": "web_search", "arguments": {"query": f"x {EMAIL}"}})
        + rpc(3, "tools/call", {"name": "web_search", "arguments": {"query": "find me"}})
        + rpc(4, "tools/call", {"name": "web_search", "arguments": {"query": "q", "bad": 1}})
    )
    # Closing stdin right after the requests: the server answers what it read, then exits.
    proc = subprocess.Popen(
        COMMAND,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=searxng_env(searxng),
        text=True,
    )
    assert proc.stdin is not None and proc.stdout is not None
    proc.stdin.write(stdin)
    proc.stdin.flush()
    answers: dict[int, Any] = {}
    while len(answers) < 4:
        line = proc.stdout.readline()
        assert line, "the server closed stdout early"
        message = json.loads(line)  # every stdout line is a JSON-RPC message
        if "id" in message:
            answers[message["id"]] = message
    proc.stdin.close()
    assert proc.stderr is not None
    out, err = proc.stdout.read(), proc.stderr.read()
    assert proc.wait(timeout=30) == 0
    for line in out.splitlines():
        json.loads(line)
    assert answers[2]["result"]["isError"] is True
    assert answers[3]["result"]["isError"] is False
    assert answers[4]["result"]["content"][0]["text"] == "invalid_arguments: unknown argument"
    for secret in (EMAIL, "jane.roe", "find me", "example.com"):
        assert secret not in err
    assert "Traceback" not in err
    assert err.splitlines() == [
        "seekrelay-mcp: serving web_search over stdio with 1 provider(s)",
        "seekrelay-mcp: stopped (end of input)",
    ]


# ---------------------------------------------------------------------- lifecycle


def test_end_of_input_exits_0_with_empty_stdout(searxng: FakeSearXNG) -> None:
    done = run([], searxng_env(searxng))
    assert done.returncode == 0
    assert done.stdout == ""
    assert "Traceback" not in done.stderr


def spawn(env: dict[str, str]) -> subprocess.Popen[str]:
    return subprocess.Popen(
        COMMAND,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        text=True,
    )


def wait_open(proc: subprocess.Popen[str], timeout: float) -> tuple[int, str, str]:
    """Wait for the exit with stdin still open, as a runner stopping the server would."""
    try:
        code = proc.wait(timeout=timeout)
    finally:
        proc.kill()
        assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
        proc.stdin.close()
        out, err = proc.stdout.read(), proc.stderr.read()
        proc.wait(timeout=30)
    return code, out, err


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_a_signal_exits_0_while_stdin_stays_open(
    searxng: FakeSearXNG, signum: signal.Signals
) -> None:
    proc = spawn(searxng_env(searxng))
    assert proc.stderr is not None
    assert "serving" in proc.stderr.readline()
    time.sleep(0.3)  # let the signal watcher start
    proc.send_signal(signum)
    code, out, err = wait_open(proc, timeout=5)
    assert code == 0, err
    assert out == ""
    assert err == f"seekrelay-mcp: stopped ({signum.name})\n"


def _catches(pid: int, signum: signal.Signals) -> bool:
    """True once the process has its own handler for ``signum`` (Linux /proc)."""
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        if line.startswith("SigCgt:"):
            return bool(int(line.split()[1], 16) >> (signum - 1) & 1)
    return False


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc/<pid>/status")
@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_a_signal_during_start_exits_0_without_a_traceback(
    searxng: FakeSearXNG, signum: signal.Signals
) -> None:
    proc = spawn(searxng_env(searxng))
    # Python itself catches SIGINT from the start, but not SIGTERM: a caught SIGTERM means
    # the entry point has set its handlers and is now loading mcp, jsonschema and seekrelay.
    deadline = time.monotonic() + 10
    while not _catches(proc.pid, signal.SIGTERM):
        assert time.monotonic() < deadline, "the handlers were never set"
        time.sleep(0.001)
    proc.send_signal(signum)
    code, out, err = wait_open(proc, timeout=5)
    assert code == 0, err
    assert out == ""
    assert "Traceback" not in err
    assert err.endswith(f"seekrelay-mcp: stopped ({signum.name})\n")


def test_a_closed_stdout_exits_0_with_one_line_while_stdin_stays_open(
    searxng: FakeSearXNG,
) -> None:
    proc = spawn(searxng_env(searxng))
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    assert "serving" in proc.stderr.readline()
    proc.stdout.close()  # the client stops reading; the reply hits a broken pipe
    proc.stdin.write(rpc(1, "initialize", INIT_PARAMS) + rpc(2, "tools/list"))
    proc.stdin.flush()
    try:
        code = proc.wait(timeout=5)
    finally:
        proc.kill()
        err = proc.stderr.read()
        proc.stdin.close()
        proc.wait(timeout=30)
    assert code == 0, err
    assert err == "seekrelay-mcp: stopped (connection lost)\n"


def test_an_unknown_provider_is_not_quoted(searxng: FakeSearXNG) -> None:
    env = clean_env(SEARXNG_BASE_URL=searxng.url, SEEKRELAY_PROVIDERS="searxng,Tvly-Looks-Like-Key")
    done = run([], env)
    assert done.returncode == 2
    assert done.stderr.startswith(
        "seekrelay-mcp: configuration error: SEEKRELAY_PROVIDERS names an unknown provider;"
    )
    assert "tvly-looks-like-key" not in done.stderr.lower()


def test_config_message_hides_secret_values() -> None:
    env = {"TAVILY_API_KEY": "tvly-Secret123", "SEARXNG_AUTH_HEADER": "Bearer abcd", "X": "abc"}
    message = _config_message(ValueError("got TVLY-SECRET123 and bearer ABCD and abc"), env)
    assert message == "got <hidden> and <hidden> and abc"


def test_the_package_loads_no_heavy_module() -> None:
    code = (
        "import sys, seekrelay_mcp, seekrelay_mcp._entry; "
        "print(sorted(m for m in ('mcp', 'jsonschema', 'seekrelay', 'anyio') if m in sys.modules))"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=True
    )
    assert done.stdout.strip() == "[]"

    import seekrelay_mcp
    from seekrelay_mcp import tools

    assert seekrelay_mcp.SeekRelayTools is tools.SeekRelayTools
    assert (seekrelay_mcp.SEARCH_TOOL, seekrelay_mcp.EXTRACT_TOOL) == ("web_search", "web_extract")
    with pytest.raises(AttributeError):
        seekrelay_mcp.nothing_here  # noqa: B018


@pytest.mark.parametrize(
    "env",
    [
        pytest.param({}, marks=without_extract, id="nothing-set"),
        pytest.param({"SEEKRELAY_PROVIDERS": "tavily,searxng"}, id="named-without-settings"),
    ],
)
def test_no_provider_exits_2_with_one_line(env: dict[str, str]) -> None:
    done = run([], clean_env(**env))
    assert done.returncode == 2
    assert done.stdout == ""
    assert len(done.stderr.splitlines()) == 1
    assert done.stderr.startswith("seekrelay-mcp: configuration error:")


@without_extract
def test_local_without_the_extract_extra_exits_2() -> None:
    done = run([], clean_env(SEEKRELAY_PROVIDERS="local"))
    assert done.returncode == 2
    assert done.stderr == (
        "seekrelay-mcp: configuration error: No search provider is configured: "
        "local (the extract extra is not installed).\n"
    )


@needs_extract
@pytest.mark.parametrize(
    "env", [{}, {"SEEKRELAY_PROVIDERS": "local"}], ids=["nothing-set", "local-named"]
)
def test_local_alone_serves_web_extract_only(env: dict[str, str]) -> None:
    done = run([], clean_env(**env))
    assert done.returncode == 0
    assert done.stderr == (
        "seekrelay-mcp: serving web_extract over stdio with 1 provider(s)\n"
        "seekrelay-mcp: stopped (end of input)\n"
    )


@needs_extract
@pytest.mark.parametrize("mode", ["legacy", "2026-07-28"])
async def test_local_alone_lists_web_extract_only(mode: str) -> None:
    env = clean_env(SEEKRELAY_PROVIDERS="local")
    params = StdioServerParameters(command=COMMAND[0], args=COMMAND[1:], env=env)
    async with Client(params, mode=mode) as client:
        names = [t.name for t in (await client.list_tools()).tools]
        res = await client.call_tool("web_search", {"query": "open source search"})
    assert names == ["web_extract"]
    assert res.is_error


@needs_extract
def test_web_search_alone_with_local_only_exits_2() -> None:
    done = run(["--tools", "web_search"], clean_env(SEEKRELAY_PROVIDERS="local"))
    assert done.returncode == 2
    assert done.stderr == (
        "seekrelay-mcp: no tool to offer: no configured provider supports web_search\n"
    )


def test_a_disabled_pii_guard_needs_the_flag(searxng: FakeSearXNG) -> None:
    env = searxng_env(searxng, SEEKRELAY_PII_GUARD="off")
    refused = run([], env)
    assert refused.returncode == 2
    assert refused.stderr == "seekrelay-mcp: SEEKRELAY_PII_GUARD=false needs --allow-no-pii-guard\n"
    allowed = run(["--allow-no-pii-guard"], env)
    assert allowed.returncode == 0


@pytest.mark.parametrize("value", ["true", "1", "YES", " on "])
def test_unmasked_text_needs_the_flag(searxng: FakeSearXNG, value: str) -> None:
    env = searxng_env(searxng, SEEKRELAY_ALLOW_PII=value)
    refused = run([], env)
    assert refused.returncode == 2
    assert refused.stdout == ""
    assert refused.stderr == "seekrelay-mcp: SEEKRELAY_ALLOW_PII=true needs --allow-pii\n"
    allowed = run(["--allow-pii"], env)
    assert allowed.returncode == 0


@pytest.mark.parametrize("value", ["false", "0", ""])
def test_masked_text_needs_no_flag(searxng: FakeSearXNG, value: str) -> None:
    done = run([], searxng_env(searxng, SEEKRELAY_ALLOW_PII=value))
    assert done.returncode == 0


def test_env_file_is_read_and_the_environment_wins(searxng: FakeSearXNG, tmp_path: Path) -> None:
    env_file = tmp_path / "test.env"
    env_file.write_text(
        f"SEARXNG_BASE_URL={searxng.url}\nSEEKRELAY_PROVIDERS=searxng\nSEEKRELAY_PII_GUARD=false\n"
    )
    from_file = run(["--env-file", str(env_file)], clean_env())
    assert from_file.returncode == 2  # the file turned the guard off
    overridden = run(["--env-file", str(env_file)], clean_env(SEEKRELAY_PII_GUARD="true"))
    assert overridden.returncode == 0
    assert "with 1 provider(s)" in overridden.stderr


def test_a_missing_env_file_exits_2(tmp_path: Path) -> None:
    done = run(["--env-file", str(tmp_path / "missing.env")], clean_env())
    assert done.returncode == 2
    assert done.stderr == "seekrelay-mcp: cannot read the env file\n"


def test_web_extract_alone_without_a_provider_for_it_exits_2(searxng: FakeSearXNG) -> None:
    done = run(["--tools", "web_extract"], searxng_env(searxng))
    assert done.returncode == 2
    assert done.stderr == (
        "seekrelay-mcp: no tool to offer: no configured provider supports web_extract\n"
    )


@pytest.mark.parametrize(
    "args",
    [["--tools", "web_fetch"], ["--search-budget", "0"], ["--max-concurrent", "0"], ["--bad"]],
)
def test_bad_options_exit_2(args: list[str]) -> None:
    done = run(args, clean_env())
    assert done.returncode == 2
    assert done.stdout == ""
