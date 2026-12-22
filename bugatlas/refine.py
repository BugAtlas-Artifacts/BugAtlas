"""Stage 2: refine a specification with dry runs on the repository.

Each round runs the specification on files not sampled before. The validator labels the reports, and places where
exactly one condition stopped a report (near misses); the labeled functions join the evaluation set E, which starts
with the seed bug. When a case of E fails, an agent proposes a revision. The revision is kept when an overfitting
judge accepts it and it does strictly better on all of E: the seed must be detected, then fewer failures, then fewer
missed bugs.
"""

from __future__ import annotations

import random
from concurrent.futures import ThreadPoolExecutor

from .agent import BadAnswer, CallFailed, build_prompt
from .csource import block_range
from .detect import Detector, digest, need, validate
from .scan import scan
from .snapshots import read_source
from .spec import fields, form_problems

MAX_REVISIONS = 3
SAMPLE_SIZE = 10   # files per dry run
WIDE_FILES = 3     # of them, files that only the wide regexes of a revised specification select
NEAR_LIMIT = 10    # near misses validated per dry run
PROPOSALS = 2      # revisions proposed per round


def score(rows):
    return {"seed_ok": all(r["ok"] for r in rows if r["origin"] == "seed"),
            "misses": sum(r["bug"] and not r["ok"] for r in rows),
            "false_alarms": sum(not r["bug"] and not r["ok"] for r in rows)}


def better(new, old):
    def rank(s):
        return not s["seed_ok"], s["misses"] + s["false_alarms"], s["misses"]
    return rank(new) < rank(old)


def merge(ranges):
    out = []
    for low, high in sorted(ranges):
        if out and low <= out[-1][1] + 1:
            out[-1][1] = max(out[-1][1], high)
        else:
            out.append([low, high])
    return out


class Refiner:
    def __init__(self, agent, tree, seed, *, scan_dir, extensions=(".c", ".h"), max_revisions=MAX_REVISIONS,
                 sample_size=SAMPLE_SIZE, rng_seed=0, workers=10):
        self.agent, self.tree, self.seed = agent, tree, seed
        self.scan_dir, self.extensions = scan_dir, tuple(extensions)
        self.max_revisions, self.sample_size = max_revisions, sample_size
        self.detector, self.workers = Detector(agent, workers), workers
        self.rng = random.Random(rng_seed)
        self.sampled, self.selected, self.explored = set(), {}, set()
        block = block_range(read_source(tree, seed["path"]), seed["lines"], seed["path"])
        self.changed_lines = [list(seed["lines"])]
        self.cases = [{"id": "seed", "origin": "seed", "bug": True, "path": seed["path"], "ranges": [block],
                       "why": seed["description"]}]

    def use_inference(self, record):
        """Take from stage 1 the explored files, and the functions the fix changes: the seed bug counts as detected
        when it is reported in one of them, or in the block that contains the fix."""
        self.explored = {l["file"] for l in record["explore"]["locations"]}
        self.changed_lines = [list(r) for r in record["changed_ranges"]["before"]]
        functions = [[low, high] for name, low, high in record["changed_functions"]["before"] if name]
        self.cases[0]["ranges"] = merge(functions + self.cases[0]["ranges"])

    # ---- evaluation set ----------------------------------------------------------------------------------------------

    def evaluate(self, spec):
        paths = sorted({c["path"] for c in self.cases})
        with ThreadPoolExecutor(max(1, self.workers)) as pool:
            places = dict(zip(paths, pool.map(lambda p: self.detector.file(spec, self.tree, p), paths)))
        hits = {p: scan(spec["syntactic_specification"], self.tree.path, files=[p], timeout=60)[p] for p in paths}
        rows = []
        for case in self.cases:
            here = [p for p in places[case["path"]] if any(lo <= p["line"] <= hi for lo, hi in case["ranges"])]
            reported = any(not p["failed"] for p in here)
            selected = any(a <= hi and b >= lo for lo, hi in case["ranges"] for a, b, _ in hits[case["path"]])
            rows.append({"id": case["id"], "origin": case["origin"], "bug": case["bug"],
                         "ok": (selected and reported) == case["bug"], "selected": selected, "reported": reported,
                         "layers": [n for n, ok in (("syntactic", selected), ("semantic", reported)) if not ok]
                         if case["bug"] else [],
                         "failed_conditions": [p["failed"] for p in here if p["failed"]], "places": here})
        return rows

    # ---- dry run -----------------------------------------------------------------------------------------------------

    def select(self, patterns):
        key = tuple(patterns)
        if key not in self.selected:
            self.selected[key] = set(scan(list(patterns), self.tree.path, scan_dir=self.scan_dir,
                                          extensions=self.extensions)) if patterns else set()
        return self.selected[key]

    def tiers(self, files):
        """Files of the explored locations, then the other files in the directory of the seed, then the rest."""
        def directory(path):
            return path.rsplit("/", 1)[0] if "/" in path else ""

        near = directory(self.seed["path"])
        others = [p for p in files if p not in self.explored]
        return [[p for p in files if p in self.explored], [p for p in others if directory(p) == near],
                [p for p in others if directory(p) != near]]

    def sample(self, spec):
        excluded = self.sampled | set(self.seed["changed"])
        chosen = self.select(spec["syntactic_specification"])
        try:
            wide = sorted(self.select(spec.get("wide_syntactic_specification") or []) - chosen - excluded)
        except ValueError:
            wide = []  # the wide regexes only add samples
        wide = self.rng.sample(wide, min(WIDE_FILES, self.sample_size // 3, len(wide)))
        tiers = self.tiers(sorted(chosen - excluded))
        ordered = [p for tier in tiers for p in self.rng.sample(tier, len(tier))]
        files = ordered[:self.sample_size - len(wide)]
        self.sampled.update(files + wide)
        return files, wide, [sum(p in tier for p in files) for tier in tiers]

    def dry_run(self, spec):
        files, wide, per_tier = self.sample(spec)
        found, failed = self.detector.files(spec, self.tree, files + wide)
        if failed and not found:
            raise CallFailed(f"every dry-run detection failed: {next(iter(failed.values()))}")
        places = [p for path in files + wide for p in found.get(path, [])]
        reports = [p for p in places if not p["failed"]]
        near = [p for p in places if len(p["failed"]) == 1]
        judged = self._judge(reports, "report", wide) + self._judge(near[:NEAR_LIMIT], "near", wide)
        cases, dropped = self._cases(judged)
        self.cases += cases
        return {"sampled": files, "sampled_per_tier": per_tier, "sampled_wide_only": wide,
                "selected_files": len(self.select(spec["syntactic_specification"])), "failed_files": failed,
                "reports": len(reports), "near_misses": len(near), "judged": judged,
                "added": [c["id"] for c in cases], "dropped": dropped}

    def _judge(self, places, kind, wide):
        def one(place):
            row = {"kind": "unselected" if kind == "report" and place["file"] in wide else kind, "place": place}
            try:
                vote = validate(self.agent, place, self.tree)
                row.update(verdict=vote["verdict"], vote=vote)
                if vote["verdict"] == "TP":
                    row["class"] = self.agent.ask("same-class", build_prompt(["same_class.md"], {
                        "known_bug": {"report": self.seed["description"], "diff": self.seed["diff"]},
                        "found_bug": {k: place[k] for k in ("file", "line", "comment")},
                        "confirmation": {k: vote.get(k) for k in ("reason", "evidence")}}),
                        check=need(lambda a: type(a.get("same_class")) is bool, "same_class"))
            except CallFailed as exc:
                row.update(verdict="FAILED", reason=str(exc))
            return row

        with ThreadPoolExecutor(max(1, self.workers)) as pool:
            return list(pool.map(one, places))

    def _cases(self, judged):
        """Labeled functions from judged places; a function with conflicting labels is left out."""
        table, dropped = {}, []
        for row in judged:
            place = row["place"]
            path, line = place["file"], place["line"]
            if row["verdict"] == "TP" and row["class"]["same_class"]:
                bug = True
            elif row["verdict"] == "FP" and row["kind"] != "near":
                bug = False  # a near miss that is no bug was rightly not reported
            else:
                dropped.append({"path": path, "line": line, "kind": row["kind"], "verdict": row["verdict"]})
                continue
            block = block_range(read_source(self.tree, path), [line, line], path)
            vote = row["vote"]
            table.setdefault((path, block[0]), []).append({
                "id": f"{row['kind']}-{digest([path, block[0], bug])[:10]}", "origin": row["kind"], "bug": bug,
                "path": path, "ranges": [block], "why": f"{vote.get('reason')} {vote.get('evidence') or ''}"})
        cases = []
        for (path, line), found in table.items():
            if len({c["bug"] for c in found}) > 1:
                dropped.append({"path": path, "line": line, "kind": "conflicting labels"})
            else:  # files are sampled once, so the function is new
                cases.append(found[0])
        return cases, dropped

    # ---- revision ----------------------------------------------------------------------------------------------------

    def _describe(self, row):
        case = next(c for c in self.cases if c["id"] == row["id"])
        ranges = case["ranges"]
        lines = read_source(self.tree, case["path"]).splitlines()
        source = "\n\n".join("\n".join(lines[lo - 1:hi]) for lo, hi in ranges)
        out = {"id": row["id"], "label": "bug" if row["bug"] else "correct", "layers": row["layers"],
               "failed_conditions": row["failed_conditions"], "path": case["path"],
               "lines": [ranges[0][0], ranges[-1][1]], "source": source[:8000], "why_labeled": case["why"],
               "reports": [p["comment"] for p in row["places"] if not p["failed"]]}
        if row["id"] == "seed":
            out.update(is_seed=True, functions=ranges, changed_lines_before_fix=self.changed_lines)
        return out

    def revise(self, spec, rows):
        """(an accepted revision and its rows, or None; the proposals). The conditions that stage 1 set aside are an
        input of the refiner, which may add one back; the revised specification keeps the list unchanged."""
        tried, rejected = [], []
        aside = spec.get("set_aside_conditions") or []
        for attempt in range(PROPOSALS):
            payload = {"spec": fields(spec), "seed": {"report": self.seed["description"], "diff": self.seed["diff"]},
                       "failures": [self._describe(r) for r in rows if not r["ok"]],
                       "passing": [{"id": r["id"], "label": "bug" if r["bug"] else "correct"} for r in rows if r["ok"]]}
            if aside:
                payload["set_aside_conditions"] = aside
            if rejected:
                payload["rejected"] = rejected
            prompts = ["refine.md"] + (["refine_set_aside.md"] if aside else []) + ["refine_seed.md"]
            entry = {}
            tried.append(entry)
            try:
                answer = self.agent.ask("refine", build_prompt(prompts, payload), tree=self.tree,
                                        check=need(lambda a: isinstance(a.get("spec"), dict), "spec"), sample=attempt)
                new = fields(answer["spec"])
                entry.update(spec=new, rationale=answer.get("rationale"))
                problems = form_problems(new)
                if problems:
                    raise ValueError("; ".join(problems))
                verdict = entry["judge"] = self.agent.ask("judge-overfit", build_prompt(["judge_overfit.md"], {
                    "old_spec": fields(spec), "new_spec": new, "rationale": answer.get("rationale"),
                    "places": [{k: f[k] for k in ("id", "label", "path", "source")} for f in payload["failures"]]}),
                    check=need(lambda a: a.get("verdict") in ("accept", "reject"), "verdict"))
                if verdict["verdict"] == "reject":
                    raise ValueError(f"overfitting: {verdict.get('reason')}")
                entry["selected_files"] = len(self.select(new["syntactic_specification"]))
                new_rows = self.evaluate(new)
                entry["score"] = score(new_rows)
                if not better(score(new_rows), score(rows)):
                    raise ValueError(f"not better: {score(new_rows)} after {score(rows)}; still failing: "
                                     f"{[r['id'] for r in new_rows if not r['ok']]}")
            except (BadAnswer, ValueError) as exc:
                entry["rejected"] = str(exc)
                rejected.append(str(exc)[:1500])
                continue
            return (dict(new, set_aside_conditions=aside), new_rows), tried
        return None, tried

    # ---- loop --------------------------------------------------------------------------------------------------------

    def run(self, spec, on_round=lambda rounds: None):
        """Return the refined specification and the record. A round in which every case passes ends the loop only when
        a dry run has added a case to E besides the seed; without one the next files are sampled. Statuses:

        converged      every case of E passes
        exhausted      no report entered E, and no selected file is left to sample
        no_reports     no report entered E in max_revisions + 1 dry runs
        not_converged  a case still fails after max_revisions revisions
        seed_failed    the same, and the seed bug is not detected
        """
        rounds, status, revisions = [], None, 0
        while status is None:
            record = {"dry_run": self.dry_run(spec)}
            rounds.append(record)
            rows = self.evaluate(spec)
            record.update(score=score(rows), failed=[r["id"] for r in rows if not r["ok"]])
            if not record["failed"] and len(self.cases) == 1:
                if not self.select(spec["syntactic_specification"]) - self.sampled - set(self.seed["changed"]):
                    status = "exhausted"
                elif len(rounds) > self.max_revisions:
                    status = "no_reports"
            elif not record["failed"]:
                status = "converged"
            elif revisions == self.max_revisions:
                status = "not_converged" if score(rows)["seed_ok"] else "seed_failed"
            else:
                revisions += 1
                accepted, record["proposals"] = self.revise(spec, rows)
                record["accepted"] = accepted is not None
                if accepted:
                    spec, rows = accepted
                    record["score_after"] = score(rows)
            on_round(rounds)
        return spec, {"status": status, "revisions": revisions, "final_score": score(rows), "final_rows": rows,
                      "rounds": rounds, "cases": self.cases,
                      "used_files": sorted(self.sampled | {c["path"] for c in self.cases})}
