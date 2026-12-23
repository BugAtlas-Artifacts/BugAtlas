"""Detection with a specification: the regexes select files, one agent per file checks every condition, and a second
agent that does not see the specification validates each report."""

from __future__ import annotations

import hashlib
import json
import random
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from .agent import PROMPTS, CallFailed, build_prompt
from .scan import scan
from .snapshots import read_source
from .spec import fields

MAX_SOURCE = 60_000  # characters of the file put in the prompt; the agent can read the rest
VERDICTS = ("TP", "FP", "UNCERTAIN")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def need(test, what):
    """Turn a condition on a model answer into a check callback."""
    def check(answer):
        if not isinstance(answer, dict) or not test(answer):
            raise ValueError(f"missing or invalid {what}")
        return answer
    return check


class Detector:
    """The one detection step, used by the dry runs and by the final scan."""

    def __init__(self, agent, workers=10):
        self.agent, self.workers = agent, workers
        self.cache, self.lock = {}, threading.Lock()

    def file(self, spec, tree, path):
        """Places in one file, each with the conditions that do not hold ("failed"); none of them means a report."""
        key = digest([fields(spec), tree.key, path])
        with self.lock:
            if key in self.cache:
                return self.cache[key]
        conditions = spec["semantic_specification"]
        hits = scan(spec["syntactic_specification"], tree.path, files=[path], timeout=60)[path]

        def check(answer):
            if not isinstance(answer, dict) or not isinstance(answer.get("places"), list):
                raise ValueError("expected a places array")
            for place in answer["places"]:
                if type(place.get("line")) is not int or not isinstance(place.get("comment"), str):
                    raise ValueError("a place needs a line and a comment")
                checks = place.get("checks")
                if not isinstance(checks, list) or sorted(c.get("condition") for c in checks) != list(
                        range(1, len(conditions) + 1)) or any(type(c.get("holds")) is not bool for c in checks):
                    raise ValueError("each place needs one check for every condition")
            return answer

        answer = self.agent.ask("detect", build_prompt(["detect.md"], {
            "name": spec["name"], "scope": spec["scope"], "description": spec["description"],
            "conditions": {str(i): c for i, c in enumerate(conditions, 1)}, "path": path,
            "lines_selected_by_regex": sorted({h[0] for h in hits})[:200],
            "source": read_source(tree, path)[:MAX_SOURCE]}), tree=tree, check=check)
        places = [dict(p, file=path, failed=sorted(c["condition"] for c in p["checks"] if not c["holds"]))
                  for p in answer["places"]]
        with self.lock:
            self.cache[key] = places
        return places

    def files(self, spec, tree, paths):
        """{path: places}, and {path: reason} for the files whose call failed. A failure is never "no bug"."""
        def one(path):
            try:
                return path, self.file(spec, tree, path), None
            except CallFailed as exc:
                return path, None, str(exc)

        with ThreadPoolExecutor(max(1, self.workers)) as pool:
            results = list(pool.map(one, paths))
        return {p: r for p, r, e in results if e is None}, {p: e for p, _, e in results if e is not None}


def validate(agent, place, tree, *, rules="validate.md", sample=0):
    """Whether a reported bug can really occur. The validator sees the report only, not the specification. The dry runs
    use the rules of validate_refine.md, which also say which triggers count."""
    report = json.dumps({k: place.get(k) for k in ("file", "line", "comment")}, indent=2)
    prompt = f"""{(PROMPTS / rules).read_text()}

---

## Bug Report Under Validation

```json
{report}
```

The codebase is your current working directory. Use the Read and Grep tools to
open `{place["file"]}` around line {place["line"]},
trace callers and data flow as the rubric requires, then output your verdict in
the exact JSON format specified above.
"""
    return agent.ask("validate", prompt, tree=tree, sample=sample,
                     check=need(lambda a: a.get("verdict") in VERDICTS, "verdict"))


def detect_bugs(agent, tree, spec, *, scan_dir, extensions, workers, max_files, rng_seed, used_files=()):
    """Scan one directory of a snapshot with a fixed specification."""
    matched = sorted(scan(spec["syntactic_specification"], tree.path, scan_dir=scan_dir, extensions=extensions,
                          timeout=900))
    files = matched if not max_files or len(matched) <= max_files else sorted(
        random.Random(rng_seed).sample(matched, max_files))
    found, failed = Detector(agent, workers).files(spec, tree, files)
    used = set(used_files)

    def judge(place):
        row = {"place": place, "used_in_refinement": place["file"] in used}
        try:
            vote = validate(agent, place, tree)
            return dict(row, validation=vote["verdict"], vote=vote)
        except CallFailed as exc:
            return dict(row, validation="FAILED", reason=str(exc))

    places = [p for path in files for p in found.get(path, [])]
    with ThreadPoolExecutor(max(1, workers)) as pool:
        reports = list(pool.map(judge, [p for p in places if not p["failed"]]))
    return {"spec_digest": digest(spec), "scan_dir": scan_dir, "files_matched": len(matched),
            "files_sampled": len(files), "files_reviewed": len(found),
            "failed_files": [{"file": p, "reason": e} for p, e in failed.items()],
            "validation": Counter(r["validation"] for r in reports), "reports": reports}
