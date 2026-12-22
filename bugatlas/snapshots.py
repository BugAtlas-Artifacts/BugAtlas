"""Source trees without Git history, so an agent cannot look up the fix.

Directory names are hashes: the working directory is visible to the agent and
must not reveal which version it is. Agents only receive read tools.
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Tree:
    key: str
    path: Path


def safe_path(root, relative):
    """Resolve a model-supplied path to a regular file inside root."""
    if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
        raise ValueError(f"expected a relative path: {relative!r}")
    root = Path(root).resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError(f"no such file: {relative}")
    return path


def read_source(tree, relative):
    return safe_path(tree.path, relative).read_text(errors="ignore")


class Snapshots:
    def __init__(self, repo, directory):
        self.repo, self.directory = Path(repo).resolve(), Path(directory).resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()

    def get(self, revision):
        """Tree of a full commit ID."""
        key = hashlib.sha256(revision.encode()).hexdigest()
        target = self.directory / key[:16]
        with self.lock:
            if not target.exists():
                partial = target.with_suffix(".partial")
                shutil.rmtree(partial, ignore_errors=True)
                self._export(revision, partial)
                partial.replace(target)
        return Tree(key, target)

    def _export(self, revision, target):
        target.mkdir()
        archive = subprocess.Popen(["git", "-C", str(self.repo), "archive", revision], stdout=subprocess.PIPE)
        extract = subprocess.run(["tar", "-x", "-C", str(target)], stdin=archive.stdout, capture_output=True)
        archive.stdout.close()
        if archive.wait() or extract.returncode:
            raise OSError(f"could not export {revision}: {extract.stderr.decode(errors='replace')[:300]}")

    def close(self):
        shutil.rmtree(self.directory, ignore_errors=True)
