"""Infer bug specifications from Linux fixes, and detect similar bugs with them.

    python3 -m bugatlas infer  --patch FIX_COMMIT --codebase /path/to/linux --output-dir out/bugatlas
    python3 -m bugatlas infer  --table data/linux-seeds.tsv --codebase /path/to/linux --output-dir out/bugatlas
    python3 -m bugatlas detect --run out/bugatlas/01-47c3e06ed95a --codebase /path/to/linux

Repeating a command resumes it: finished model calls are read from disk, and a finished case is not run again.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sys
import threading
import traceback
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

from .agent import Agent, CallFailed
from .detect import detect_bugs
from .infer import infer, locate_seed
from .model import DEFAULT_EFFORT, DEFAULT_MODEL, run_model
from .patches import Incomplete, git, write_json
from .refine import MAX_REVISIONS, SAMPLE_SIZE, Refiner
from .snapshots import Snapshots

CACHE = Path(__file__).resolve().parents[1] / ".cache"
DETECT_REVISION = "97d73c8251226cf27cc6656b4c542869bb8c69fa"
MAX_FILES = 60


def now():
    return datetime.now(timezone.utc).isoformat()


def load(path):
    return json.loads(Path(path).read_text())


def commit(codebase, revision):
    return git(codebase, "rev-parse", "--verify", "--end-of-options", revision + "^{commit}").strip()


def subsystem(path):
    """The top-level driver directory of a file: drivers/gpu/drm/x.c -> drivers/gpu."""
    return "/".join(Path(path).parent.parts[:2]) or "."


def snapshots(codebase, directory, root=None):
    # An opaque name: the path is the working directory the agent sees.
    return Snapshots(codebase, Path(root or CACHE / "trees") / hashlib.sha256(str(directory).encode()).hexdigest()[:12])


def run_case(codebase, revision, directory, options, *, limit=None, run=run_model, snapshot_root=None):
    """Infer and refine the specification of one fix."""
    codebase, directory = Path(codebase).resolve(), Path(directory).resolve()
    fix = commit(codebase, revision)
    if (directory / "run.json").exists():
        previous = load(directory / "run.json")
        if previous["fix"] != fix or previous["options"] != options:
            raise ValueError(f"{directory} holds a run with other inputs")
        if previous["status"] not in ("running", "call_failed"):
            return previous
    directory.mkdir(parents=True, exist_ok=True)
    record = {"status": "running", "fix": fix, "options": options, "started_at": now()}
    write_json(directory, "run.json", record)
    agent = Agent(directory, options["model"], effort=options["effort"], timeout=options["timeout"],
                  limit=limit or threading.Semaphore(options["workers"]), run=run)
    snaps = snapshots(codebase, directory, snapshot_root)
    try:
        seed_file = directory / "seed.json"
        seed = load(seed_file) if seed_file.exists() else locate_seed(agent, codebase, fix)
        write_json(directory, "seed.json", seed)
        tree = snaps.get(seed["parent"])
        record["scan_dir"] = options["scan_dir"] or subsystem(seed["path"])
        refiner = Refiner(agent, tree, seed, scan_dir=record["scan_dir"], max_revisions=options["max_revisions"],
                          sample_size=options["sample_size"], rng_seed=options["seed"], workers=options["workers"])
        spec, inference = infer(agent, tree, snaps.get(seed["fix"]), seed, refiner.select, repo=codebase,
                                scan_dir=record["scan_dir"], cache_dir=CACHE / "names",
                                save=lambda r: write_json(directory, "inference.json", r))
        write_json(directory, "spec-initial.json", spec)
        if options["refine"]:
            refiner.use_inference(inference)
            spec, refinement = refiner.run(spec, lambda rounds: write_json(directory, "refinement.json",
                                                                           {"status": "running", "rounds": rounds}))
            write_json(directory, "refinement.json", refinement)
            record.update({k: refinement[k] for k in ("status", "revisions")}, score=refinement["final_score"],
                          used_files=sorted({*refinement["used_files"], *seed["changed"]}))
        else:
            record.update(status="not_refined", used_files=sorted(seed["changed"]))
        record["selected_files"] = len(refiner.select(spec["syntactic_specification"]))
        write_json(directory, "spec.json", spec)
    except Incomplete as exc:
        record.update(status="incomplete", reason=str(exc))
    except CallFailed as exc:
        record.update(status="call_failed", reason=str(exc))
    except Exception as exc:
        record.update(status="error", reason=f"{type(exc).__name__}: {exc}", traceback=traceback.format_exc())
    finally:
        snaps.close()
        record["finished_at"] = now()
        write_json(directory, "run.json", record)
    return record


def read_fixes(path):
    """Commits from a table with a `fix` column (.csv, .tsv), or one per line."""
    with open(path, newline="") as stream:
        if path.endswith((".csv", ".tsv")):
            values = [row["fix"] for row in csv.DictReader(stream, delimiter="\t" if path.endswith(".tsv") else ",")]
        else:
            values = [line.strip() for line in stream if line.strip()]
    if not all(re.fullmatch(r"[0-9a-f]{40}", v) for v in values):
        raise SystemExit(f"{path}: every entry needs a full commit ID")
    return values


def command_infer(args):
    codebase, output = Path(args.codebase).resolve(), Path(args.output_dir).resolve()
    options = {"model": args.model, "effort": args.effort, "timeout": args.timeout, "workers": args.workers,
               "refine": not args.no_refine, "max_revisions": args.max_revisions, "sample_size": args.sample_size,
               "seed": args.seed, "scan_dir": args.scan_dir}
    fixes = [commit(codebase, f) for f in args.patch or read_fixes(args.table)]
    output.mkdir(parents=True, exist_ok=True)
    limit, cases = threading.Semaphore(args.workers), [None] * len(fixes)
    with ThreadPoolExecutor(max(1, args.cases)) as pool:
        jobs = {pool.submit(run_case, codebase, fix, output / f"{i:02d}-{fix[:12]}", options, limit=limit): i
                for i, fix in enumerate(fixes, 1)}
        for job in as_completed(jobs):
            i, record = jobs[job], job.result()
            cases[i - 1] = {"case": i, **{k: record.get(k) for k in ("fix", "status", "reason", "revisions", "score",
                                                                      "selected_files")}}
            write_json(output, "summary.json", {"status": Counter(c["status"] for c in cases if c),
                                                "cases": [c for c in cases if c]})
            print(f"{i:02d} {record['fix'][:12]}: {record['status']}", file=sys.stderr, flush=True)
    return int(any(c["status"] in ("call_failed", "error") for c in cases))


def command_detect(args):
    run_dir, codebase = Path(args.run).resolve(), Path(args.codebase).resolve()
    record, spec = load(run_dir / "run.json"), load(run_dir / "spec.json")
    options, revision = record["options"], commit(codebase, args.revision)
    directory = run_dir / f"detect-{revision[:12]}"
    directory.mkdir(exist_ok=True)
    agent = Agent(directory, options["model"], effort=options["effort"], timeout=options["timeout"],
                  limit=threading.Semaphore(args.workers))
    snaps = snapshots(codebase, directory)
    try:
        report = detect_bugs(agent, snaps.get(revision), spec, scan_dir=args.scan_dir or record["scan_dir"],
                             extensions=(".c", ".h"), workers=args.workers, max_files=args.max_files,
                             rng_seed=options["seed"], used_files=record["used_files"])
    finally:
        snaps.close()
    write_json(directory, "detection.json", dict(report, revision=revision, finished_at=now()))
    print(f"{report['files_reviewed']}/{report['files_matched']} matched files, {len(report['reports'])} reports "
          f"{dict(report['validation'])}, {len(report['failed_files'])} failed files", file=sys.stderr)
    return int(bool(report["failed_files"]))


def main():
    parser = argparse.ArgumentParser(prog="python3 -m bugatlas", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)

    ap = commands.add_parser("infer", help="infer and refine specifications from fixes")
    source = ap.add_mutually_exclusive_group(required=True)
    source.add_argument("--patch", action="append", help="fix commit; repeatable")
    source.add_argument("--table", help="table with a `fix` column, or a list of commits")
    ap.add_argument("--codebase", required=True, help="Git clone that contains the fixes")
    ap.add_argument("--output-dir", required=True)
    ap.add_argument("--no-refine", action="store_true", help="stop after stage 1 (ablation)")
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--effort", default=DEFAULT_EFFORT)
    ap.add_argument("--timeout", type=int, default=3600, help="seconds per model call")
    ap.add_argument("--cases", type=int, default=3, help="fixes processed at the same time")
    ap.add_argument("--workers", type=int, default=10, help="concurrent model calls")
    ap.add_argument("--max-revisions", type=int, default=MAX_REVISIONS)
    ap.add_argument("--sample-size", type=int, default=SAMPLE_SIZE, help="files per dry run")
    ap.add_argument("--seed", type=int, default=0, help="random seed of the file samples")
    ap.add_argument("--scan-dir", help="directory of the dry runs (default: the fix's top-level driver directory)")
    ap.set_defaults(handler=command_infer)

    ap = commands.add_parser("detect", help="scan one revision with an inferred specification")
    ap.add_argument("--run", required=True, help="case directory written by infer")
    ap.add_argument("--codebase", required=True)
    ap.add_argument("--revision", default=DETECT_REVISION)
    ap.add_argument("--scan-dir", help="default: the directory of the dry runs")
    ap.add_argument("--max-files", type=int, default=MAX_FILES,
                    help="review a random sample of at most this many selected files; 0 for all")
    ap.add_argument("--workers", type=int, default=10)
    ap.set_defaults(handler=command_detect)

    args = parser.parse_args()
    return args.handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
