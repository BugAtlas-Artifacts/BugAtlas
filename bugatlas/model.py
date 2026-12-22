"""Headless runs of the Claude Code CLI with read-only tools confined to one directory."""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_MODEL = "claude-sonnet-5-5"
DEFAULT_EFFORT = "high"
READ_TOOLS = ["Read", "Grep", "Glob"]
JSON_BLOCK = re.compile(r"```json\s*(.*?)\s*```", re.DOTALL)


class ModelError(RuntimeError):
    """The CLI failed or returned unusable output."""


@dataclass
class ModelResult:
    text: str
    raw: dict
    cost_usd: float | None = None
    events: list = field(default_factory=list)


def run_model(prompt, *, cwd, model, effort, timeout, tools):
    """Run one prompt in `cwd`. `tools` may be empty. The client loads no user, project or MCP settings, and the
    prompt goes through stdin because it can exceed the size limit of one argument."""
    allowed = ",".join(tools)
    command = ["claude", "-p", "--model", model, "--restricted", "--tools", allowed, "--permission-mode", "dontAsk",
               "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--setting-sources", "",
               "--disable-slash-commands", "--no-session-persistence"]
    if allowed:
        command += ["--allowedTools", allowed]
    command += ["--output-format", "stream-json", "--verbose"]
    env = dict(os.environ, CLAUDE_CODE_EFFORT_LEVEL=effort, CLAUDE_CODE_DISABLE_AUTO_MEMORY="1",
               ANTHROPIC_DEFAULT_HAIKU_MODEL=model, ANTHROPIC_DEFAULT_SONNET_MODEL=model,
               ANTHROPIC_DEFAULT_OPUS_MODEL=model)
    try:
        done = subprocess.run(command, cwd=str(Path(cwd).resolve()), env=env, input=prompt, capture_output=True,
                              text=True, timeout=timeout)
    except FileNotFoundError as exc:
        raise ModelError("`claude` CLI not found on PATH; install Claude Code first") from exc
    except subprocess.TimeoutExpired as exc:
        raise ModelError(f"claude timed out after {timeout}s") from exc
    events, result = [], None
    for line in done.stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        events.append(event)
        if isinstance(event, dict) and event.get("type") == "result":
            result = event
    if done.returncode:
        detail = done.stderr.strip() or (result or {}).get("result") or done.stdout[-500:]
        raise ModelError(f"claude exited {done.returncode}: {detail[:500]}")
    if result is None:
        raise ModelError("the output contained no result event")
    if result.get("is_error"):
        raise ModelError(f"claude reported an error: {str(result.get('result'))[:500]}")
    return ModelResult(result.get("result", ""), result, result.get("total_cost_usd"), events)


def extract_json(text):
    """The first parseable ```json block, or else a bare JSON object or array."""
    for block in JSON_BLOCK.findall(text):
        try:
            return json.loads(block)
        except json.JSONDecodeError:
            continue
    for opener, closer in ("{}", "[]"):
        start, end = text.find(opener), text.rfind(closer)
        if start != -1 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                continue
    raise ModelError("no parseable JSON found in the response")
