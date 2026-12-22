"""Run model-written regexes in a separate process, with a time limit.

The patterns of a specification are ORed, use Python `re` without flags, and see the whole file.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class SlowPattern(ValueError):
    pass


def source_files(directory, extensions):
    for path in directory.rglob("*"):
        if path.is_file() and path.suffix in extensions and ".git" not in path.parts:
            yield path


def _child():
    job = json.load(sys.stdin)
    root = Path(job["root"])
    patterns = [re.compile(p) for p in job["patterns"]]
    result = {}
    if job["files"] is None:
        for path in source_files(root / job["scan_dir"], job["extensions"]):
            text = path.read_text(errors="ignore")
            found = [p.pattern for p in patterns if p.search(text)]
            if found:
                result[path.relative_to(root).as_posix()] = found
    else:
        for name in job["files"]:
            text = (root / name).read_text(errors="ignore")
            hits = []
            for p in patterns:
                for m in p.finditer(text):
                    first = text.count("\n", 0, m.start()) + 1
                    last = text.count("\n", 0, max(m.start(), m.end() - 1)) + 1
                    hits.append([first, last, p.pattern])
            result[name] = hits
    json.dump(result, sys.stdout)


def scan(patterns, root, *, files=None, scan_dir=".", extensions=(".c", ".h"), timeout=300):
    """{path: [[first_line, last_line, pattern], ...]} for `files`, or {path: [pattern, ...]} for a directory."""
    job = {"patterns": patterns, "root": str(Path(root).resolve()), "files": files, "scan_dir": scan_dir,
           "extensions": list(extensions)}
    try:
        done = subprocess.run([sys.executable, "-m", "bugatlas.scan"], input=json.dumps(job), cwd=ROOT,
                              capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise SlowPattern(f"regex scan exceeded {timeout}s: {patterns}") from exc
    if done.returncode:
        raise ValueError(f"regex scan failed: {done.stderr.strip()[-300:]}")
    return json.loads(done.stdout)


if __name__ == "__main__":
    _child()
