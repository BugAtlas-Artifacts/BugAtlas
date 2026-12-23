"""Model calls for the pipeline: retries, output checks, logging and an on-disk cache.

A call that cannot produce a usable answer raises CallFailed. Callers must never read a failed call as "no bug".
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import tempfile
import threading
import time
from pathlib import Path

from .model import READ_TOOLS, ModelError, extract_json, run_model

PROMPTS = Path(__file__).resolve().parents[1] / "prompts"
BUSY = re.compile(r"\b(429|529)\b|overloaded|rate.?limit", re.I)


class CallFailed(RuntimeError):
    """No usable answer after all retries."""


class BadAnswer(CallFailed):
    """The model replied, but never with a usable answer."""


def build_prompt(names, payload):
    """One or more prompt files followed by the input as JSON."""
    return "\n".join((PROMPTS / name).read_text() for name in names) + "\n\nInput JSON:\n" + json.dumps(
        payload, ensure_ascii=False)


def own_result(path, root):
    """A long tool result of this very session, which the client stores in a file for the agent to read."""
    project = re.sub(r"[^A-Za-z0-9]", "-", str(root))
    return re.search(r"/\.claude/projects/" + re.escape(project) + r"/[0-9a-f-]{36}/tool-results/[\w.-]+$",
                     path) is not None


def escaped_paths(events, root):
    """Paths outside the snapshot that the agent opened. Denied attempts revealed nothing."""
    root = Path(root).resolve()

    def outside(value):
        path = Path(value)
        return not (path if path.is_absolute() else root / path).resolve().is_relative_to(root)

    found, denied = [], set()
    for event in events:
        content = event.get("message", {}).get("content") if event.get("type") == "user" else None
        denied.update(b.get("tool_use_id") for b in content or [] if isinstance(b, dict) and b.get("is_error"))
    for event in events:
        if event.get("type") != "assistant":
            continue
        for block in event.get("message", {}).get("content", []):
            if block.get("type") != "tool_use" or block.get("id") in denied:
                continue
            if block.get("name") not in READ_TOOLS:
                found.append(f"tool {block.get('name')}")
                continue
            args = block.get("input") or {}
            values = [args.get("file_path"), args.get("path")]
            if block["name"] == "Glob":
                values.append(args.get("pattern"))
            found.extend(v for v in values if isinstance(v, str) and v and outside(v) and not own_result(v, root))
    return found


class Agent:
    def __init__(self, directory, model, *, effort, timeout=1800, limit=None, run=run_model, sleep=time.sleep,
                 busy_attempts=25, attempts=3):
        self.directory = Path(directory)
        (self.directory / "calls").mkdir(parents=True, exist_ok=True)
        self.model, self.effort, self.timeout = model, effort, timeout
        self.run, self.sleep = run, sleep
        self.busy_attempts, self.attempts = busy_attempts, attempts
        self.limit = limit or threading.Semaphore(10)
        self.lock = threading.Lock()

    def ask(self, stage, prompt, *, tree=None, check=None, sample=0):
        """Return the JSON answer, or check(answer).

        `tree` gives read-only access to that snapshot. `sample` distinguishes deliberate repetitions of one prompt.
        A `check` that raises ValueError makes the call count as failed, and it is retried.
        """
        key = hashlib.sha256(json.dumps(
            [stage, prompt, self.model, self.effort, tree.key if tree else None, sample]).encode()).hexdigest()
        cached = self.directory / "calls" / f"{key}.json"
        if cached.exists():
            saved = json.loads(cached.read_text())
        else:
            saved = self._call(stage, prompt, tree, check, sample, key)
            temporary = cached.with_suffix(f".{threading.get_ident()}.tmp")
            temporary.write_text(json.dumps(saved, ensure_ascii=False))
            temporary.replace(cached)
        answer = extract_json(saved["text"])
        return check(answer) if check else answer

    def _log(self, record):
        with self.lock, (self.directory / "calls.jsonl").open("a") as stream:
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _call(self, stage, prompt, tree, check, sample, key):
        failures = busy = 0
        while True:
            started = time.time()
            record = {"stage": stage, "call": key[:16], "sample": sample, "model": self.model, "effort": self.effort,
                      "tree": tree.key[:16] if tree else None, "started_at": round(started, 1)}
            try:
                with self.limit:
                    result = self._run(prompt, tree)
                record.update(seconds=round(time.time() - started, 1), usage=result.raw.get("usage"),
                              turns=result.raw.get("num_turns"), cost_usd=result.cost_usd,
                              reported_models=list(result.raw.get("modelUsage") or {}))
                wrong = [m for m in record["reported_models"] if m.split("[")[0] != self.model]
                if wrong:
                    self._log(dict(record, status="wrong_model"))
                    raise CallFailed(f"{stage}: reply came from {wrong}, expected {self.model}")
                if tree:
                    outside = escaped_paths(result.events, tree.path)
                    if outside:
                        raise ValueError(f"agent left its snapshot: {outside[:3]}")
                answer = extract_json(result.text)
                if check:
                    check(answer)
                self._log(dict(record, status="completed"))
                return {"stage": stage, "text": result.text}
            except (ModelError, ValueError, KeyError, TypeError, AttributeError) as exc:
                reason = f"{type(exc).__name__}: {exc}"[:500]
                self._log(dict(record, status="failed", reason=reason))
                if isinstance(exc, ModelError) and BUSY.search(reason):
                    busy += 1
                    if busy < self.busy_attempts:
                        self.sleep(min(30 * 2 ** min(busy - 1, 4), 300) + random.uniform(0, 30))
                        continue
                else:
                    failures += 1
                    if failures < self.attempts:
                        self.sleep(5 * failures)
                        continue
                kind = CallFailed if isinstance(exc, ModelError) and "no parseable JSON" not in reason else BadAnswer
                raise kind(f"{stage}: {reason}") from exc

    def _run(self, prompt, tree):
        options = {"model": self.model, "effort": self.effort, "timeout": self.timeout}
        if tree:
            return self.run(prompt, cwd=tree.path, tools=READ_TOOLS, **options)
        with tempfile.TemporaryDirectory() as empty:
            return self.run(prompt, cwd=empty, tools=[], **options)
