"""Git access, parsing of fix commits, and JSON files."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path


class Incomplete(ValueError):
    """The available patch evidence cannot support this assessment."""


def write_json(directory, name, value):
    target = directory / name
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    temp.replace(target)


def git(root, *args):
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
    if result.returncode:
        raise ValueError(result.stderr.strip())
    return result.stdout


def patch_evidence(root, revision):
    fix = git(root, "rev-parse", "--verify", "--end-of-options", revision + "^{commit}").strip()
    parent = git(root, "rev-parse", fix + "^1").strip()
    subject = git(root, "show", "-s", "--format=%B", fix).strip()
    changes = iter(git(root, "diff", "--find-renames", "--name-status", "-z", parent, fix).split("\0")[:-1])
    hunks, changed, skipped = [], set(), []
    for status in changes:
        old = next(changes)
        new = next(changes) if status.startswith("R") else old
        changed.update([old, new])
        if status != "M" and not status.startswith("R"):
            skipped.append(new)
            continue
        paths = list(dict.fromkeys([":(literal)" + old, ":(literal)" + new]))
        diff = git(root, "diff", "--no-ext-diff", "--no-textconv", "--find-renames",
                   "--unified=4", parent, fix, "--", *paths)
        heads = list(re.finditer(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@[^\n]*", diff, re.M))
        for i, header in enumerate(heads):
            a, na, b, nb = (int(n or 1) for n in header.groups())
            if min(a, na, b, nb) < 1 or not Path(new).suffix or not Path(old).suffix:
                continue
            hunks.append({"id": len(hunks) + 1, "old_path": old, "path": new,
                          "parent_lines": [a, a + na - 1], "fixed_lines": [b, b + nb - 1],
                          "diff": diff[header.start():heads[i + 1].start() if i + 1 < len(heads) else len(diff)]})
    if not hunks:
        raise Incomplete("No reviewable operation with source on both sides of the fix.")
    if sum(len(h["diff"]) for h in hunks) > 90000:
        raise Incomplete("Patch exceeds the single-case input window.")
    return {"fix": fix, "parent": parent, "message": subject, "hunks": hunks,
            "changed": sorted(changed), "one_sided_paths": skipped}


def change_lines(hunk):
    """Include adjacent surviving lines on the empty side of an insertion/deletion."""
    old, new = hunk["parent_lines"][0], hunk["fixed_lines"][0]
    removed, added, before, after = set(), set(), set(), set()
    for line in hunk["diff"].splitlines()[1:]:
        if line.startswith("-"):
            removed.add(old)
            after.update((new - 1, new))
            old += 1
        elif line.startswith("+"):
            added.add(new)
            before.update((old - 1, old))
            new += 1
        elif line.startswith(" "):
            old += 1
            new += 1
    return {"parent": removed or before, "fixed": added or after}
