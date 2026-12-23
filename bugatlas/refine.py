"""Stage 2: refine a specification with dry runs on the repository.

Each round runs the specification on files not sampled before, and searches for bugs of the class of the seed that the
specification misses: one agent searches the whole directory, and a few more files are read one by one. Neither sees
the specification. The validator labels the reports, the places where exactly one condition stopped a report (near
misses), and the places the search found; two independent validations must agree. The labeled functions join the
evaluation set E, which starts with the seed bug: reported correct code is a false alarm, an unreported bug of the
class a miss. When a case of E fails, an agent proposes revisions. A revision is kept when an overfitting judge accepts
it and it does strictly better on all of E: the seed must be detected, then fewer failures, then fewer misses.
"""

from __future__ import annotations

import random
from concurrent.futures import ThreadPoolExecutor

from .agent import BadAnswer, CallFailed, build_prompt
from .csource import block_range
from .detect import MAX_SOURCE, Detector, digest, need, validate
from .scan import scan
from .snapshots import read_source
from .spec import fields, form_problems

MAX_REVISIONS = 3
SAMPLE_SIZE = 20   # files per dry run
WIDE_FILES = 3     # of them, files that only the wide regexes of a revised specification select
NEAR_LIMIT = 10    # near misses validated per dry run
SEARCH_FILES = 5   # files read for missed bugs per dry run
SEARCH_LIMIT = 12  # places the directory search may return per dry run
KEEP_CORRECT = 5   # places of the search that turn out correct, kept in E per dry run as guards for later revisions
PROPOSALS = 4      # revisions proposed per round
REVIEW_BUDGET = 60  # files that detection reviews; the refiner is told


def score(rows):
    return {"seed_ok": all(r["ok"] for r in rows if r["origin"] == "seed"),
            "misses": sum(r["bug"] and not r["ok"] for r in rows),
            "false_alarms": sum(not r["bug"] and not r["ok"] for r in rows)}


def better(new, old):
    def rank(s):
        return not s["seed_ok"], s["misses"] + s["false_alarms"], s["misses"]
    return rank(new) < rank(old)


def passed(rows):
    return all(r["ok"] for r in rows)


def places_check(with_file):
    """A check for the answers of the two searches: places with a line and a comment (and a file)."""
    def check(answer):
        if not isinstance(answer, dict) or not isinstance(answer.get("places"), list) or any(
                type(p.get("line")) is not int or not isinstance(p.get("comment"), str)
                or with_file and not isinstance(p.get("file"), str) for p in answer["places"]):
            raise ValueError("expected places with a line and a comment" + (" and a file" if with_file else ""))
        return answer
    return check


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
        self.known_bug = {"report": seed["description"], "diff": seed["diff"]}
        self.proposals_made, self.rejected = 0, []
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

    def evaluate(self, spec, before=None):
        """One row per case of E. With `before`, the rows of the current specification, the seed and the failing cases
        are checked first; when they already show that `spec` is not better, the others are taken as unchanged."""
        if before is not None and not passed(before):
            hard = {r["id"] for r in before if not r["ok"] or r["origin"] == "seed"}
            merged = {r["id"]: r for r in before}
            merged.update({r["id"]: r for r in self._rows(spec, [c for c in self.cases if c["id"] in hard])})
            if not better(score(list(merged.values())), score(before)):
                return [merged[r["id"]] for r in before]
        return self._rows(spec, self.cases)

    def _rows(self, spec, cases):
        paths = sorted({c["path"] for c in cases})
        with ThreadPoolExecutor(max(1, self.workers)) as pool:
            places = dict(zip(paths, pool.map(lambda p: self.detector.file(spec, self.tree, p), paths)))
        hits = {p: scan(spec["syntactic_specification"], self.tree.path, files=[p], timeout=60)[p] for p in paths}
        rows = []
        for case in cases:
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
        search = self.search(spec)
        judged = (self._judge(reports, "report", wide) + self._judge(near[:NEAR_LIMIT], "near", wide)
                  + search.pop("judged"))
        cases, dropped = self._cases(judged)
        self.cases += cases
        return {"sampled": files, "sampled_per_tier": per_tier, "sampled_wide_only": wide,
                "selected_files": len(self.select(spec["syntactic_specification"])), "failed_files": failed,
                "reports": len(reports), "near_misses": len(near), "search": search, "judged": judged,
                "added": [c["id"] for c in cases], "dropped": dropped}

    def pool(self, spec):
        """Files not looked at yet that the specification selects or stage 1 explored."""
        root = self.scan_dir.rstrip("/") + "/"
        return (self.select(spec["syntactic_specification"]) | {f for f in self.explored if f.startswith(root)}
                ) - self.sampled - set(self.seed["changed"])

    def search(self, spec):
        """Look for bugs of the class of the seed without showing the specification to the agents."""
        pool = self.pool(spec)
        first = sorted(pool & self.explored)
        rest = sorted(pool - set(first))
        files = (self.rng.sample(first, len(first)) + self.rng.sample(rest, len(rest)))[:SEARCH_FILES]
        looked = sorted(self.sampled | set(self.seed["changed"]))
        self.sampled.update(files)

        def directory():
            try:
                answer = self.agent.ask("search-directory", build_prompt(["search_directory.md"], {
                    "known_bug": self.known_bug, "directory": self.scan_dir, "already_looked_at": looked,
                    "limit": SEARCH_LIMIT}), tree=self.tree, check=places_check(True))
            except CallFailed as exc:
                return [], str(exc)
            root, taken = self.scan_dir.rstrip("/") + "/", set(looked) | set(files)
            return [{k: p[k] for k in ("file", "line", "comment")} for p in answer["places"]
                    if p["file"].startswith(root) and ".." not in p["file"] and p["file"] not in taken
                    and (self.tree.path / p["file"]).is_file()][:SEARCH_LIMIT], None

        def one(path):
            try:
                answer = self.agent.ask("search-file", build_prompt(["search_file.md"], {
                    "known_bug": self.known_bug, "path": path,
                    "source": read_source(self.tree, path)[:MAX_SOURCE]}), tree=self.tree, check=places_check(False))
            except CallFailed as exc:
                return [], str(exc)
            return [{"file": path, "line": p["line"], "comment": p["comment"]} for p in answer["places"]], None

        with ThreadPoolExecutor(max(1, self.workers) + 1) as executor:
            searching = executor.submit(directory)
            results = list(executor.map(one, files))
            found, error = searching.result()
        self.sampled.update(p["file"] for p in found)
        failed = {f: e for f, (_, e) in zip(files, results) if e}
        if error:
            failed["(search of the directory)"] = error
        if files and len(failed) == len(files) + 1:
            raise CallFailed(f"every search for missed bugs failed: {error}")
        judged = self._judge(found + [p for places, _ in results for p in places], "probe", ())
        for row in [r for r in judged if r["verdict"] == "FP"][KEEP_CORRECT:]:
            row["verdict"] = "FP not kept"
        return {"files": files, "failed": failed, "judged": judged,
                "directory_places": [f"{p['file']}:{p['line']}" for p in found]}

    def _judge(self, places, kind, wide):
        def one(place):
            row = {"kind": "unselected" if kind == "report" and place["file"] in wide else kind, "place": place}
            try:
                vote = validate(self.agent, place, self.tree, rules="validate_refine.md")
                row.update(verdict=vote["verdict"], vote=vote)
                if vote["verdict"] in ("TP", "FP"):
                    second = validate(self.agent, place, self.tree, rules="validate_refine.md", sample=1)
                    row["second_vote"] = second
                    if second["verdict"] != vote["verdict"]:
                        row["verdict"] = "SPLIT"
                        return row
                if vote["verdict"] == "TP":
                    row["class"] = self.agent.ask("same-class", build_prompt([
                        "same_class.md", "same_class_reason.md"], {
                        "known_bug": self.known_bug,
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
            case = {"id": f"{row['kind']}-{digest([path, block[0], bug])[:10]}", "origin": row["kind"], "bug": bug,
                    "path": path, "ranges": [block], "why": f"{vote.get('reason')} {vote.get('evidence') or ''}"}
            if bug:
                case["same_class"] = row["class"].get("reason")
            table.setdefault((path, block[0]), []).append(case)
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
        if case.get("same_class"):
            out["why_same_class"] = case["same_class"]
        if row["id"] == "seed":
            out.update(is_seed=True, functions=ranges, changed_lines_before_fix=self.changed_lines)
        return out

    @staticmethod
    def _still_failing(rows):
        """Which layer or condition of a rejected proposal fails, for the next proposal."""
        out = []
        for r in rows:
            if r["ok"]:
                continue
            if not r["bug"]:
                out.append(f"{r['id']} (correct code) is still reported")
            elif "syntactic" in r["layers"]:
                out.append(f"{r['id']} (bug): no regex of your proposal matches in the function")
            else:
                facts = [f"condition {c['condition']} did not hold: {str(c.get('evidence'))[:300]}"
                         for p in r["places"] for c in p["checks"] if not c["holds"]][:3]
                out.append(f"{r['id']} (bug): not reported by the reviewer; "
                           + ("; ".join(facts) or "the reviewer saw no place there that fits the spec"))
        return ". " + ". ".join(out)

    def revise(self, spec, rows):
        """(the best accepted revision and its rows, or None; the proposals). Each proposal starts from the best
        specification so far, until every case passes. The refiner sees why earlier proposals were rejected, also those
        of earlier rounds. The conditions that stage 1 set aside are an input, and it may add one back; the revised
        specification keeps the list unchanged."""
        tried, rejected, best = [], self.rejected[-4:], None
        aside = spec.get("set_aside_conditions") or []
        for _ in range(PROPOSALS):
            payload = {"spec": fields(spec), "seed": self.known_bug,
                       "failures": [self._describe(r) for r in rows if not r["ok"]],
                       "passing": [{"id": r["id"], "label": "bug" if r["bug"] else "correct"} for r in rows if r["ok"]]}
            if aside:
                payload["set_aside_conditions"] = aside
            if rejected:
                payload["rejected"] = rejected
            payload["selection"] = {"scan_dir": self.scan_dir, "review_budget": REVIEW_BUDGET,
                                    "selected_files": len(self.select(spec["syntactic_specification"]))}
            prompts = ["refine.md"] + (["refine_set_aside.md"] if aside else []) + [
                "refine_seed.md", "refine_guide.md", "refine_misses.md"]
            entry = {}
            tried.append(entry)
            try:
                answer = self.agent.ask("refine", build_prompt(prompts, payload), tree=self.tree,
                                        check=need(lambda a: isinstance(a.get("spec"), dict), "spec"),
                                        sample=self.proposals_made)
                self.proposals_made += 1
                new = fields(answer["spec"])
                entry.update(spec=new, rationale=answer.get("rationale"))
                problems = form_problems(new)
                if problems:
                    raise ValueError("; ".join(problems))
                if all(new.get(k) == spec.get(k) for k in ("syntactic_specification", "semantic_specification", "scope",
                                                           "description")):
                    raise ValueError("the spec was handed back unchanged")
                verdict = entry["judge"] = self.agent.ask("judge-overfit", build_prompt(
                    ["judge_overfit.md", "judge_overfit_misses.md"], {
                        "known_bug": self.known_bug, "old_spec": fields(spec), "new_spec": new,
                        "rationale": answer.get("rationale"),
                        "places": [{k: f[k] for k in ("id", "label", "path", "source", "why_same_class") if k in f}
                                   for f in payload["failures"]]}),
                    check=need(lambda a: a.get("verdict") in ("accept", "reject"), "verdict"))
                if verdict["verdict"] == "reject":
                    raise ValueError(f"overfitting: {verdict.get('reason')}")
                entry["selected_files"] = len(self.select(new["syntactic_specification"]))
                new_rows = self.evaluate(new, before=rows)
                entry["score"] = score(new_rows)
                if not better(score(new_rows), score(rows)):
                    raise ValueError(f"not better: {score(new_rows)} after {score(rows)}; still failing: "
                                     f"{[r['id'] for r in new_rows if not r['ok']]}{self._still_failing(new_rows)}")
            except (BadAnswer, ValueError) as exc:
                entry["rejected"] = str(exc)
                rejected.append(str(exc)[:1500])
                self.rejected.append(str(exc)[:1500])
                continue
            best = spec, rows = dict(new, set_aside_conditions=aside), new_rows
            if passed(rows):
                break
        return best, tried

    # ---- loop --------------------------------------------------------------------------------------------------------

    def run(self, spec, on_round=lambda rounds: None):
        """Return the refined specification and the record. A round in which every case passes ends the loop only when E
        holds evidence besides the seed: a labeled report or near miss, or a bug the search found. Statuses:

        converged      every case of E passes
        exhausted      no such evidence, no file is left to sample, and the last directory search found nothing
        no_reports     no such evidence in max_revisions dry runs
        not_converged  a case still fails after max_revisions revisions
        seed_failed    the same, and the seed bug is not detected
        """
        rounds, status, revisions = [], None, 0
        while status is None:
            record = {"dry_run": self.dry_run(spec)}
            rounds.append(record)
            rows = self.evaluate(spec)
            record.update(score=score(rows), failed=[r["id"] for r in rows if not r["ok"]])
            evidence = any(c["origin"] != "seed" and (c["origin"] != "probe" or c["bug"]) for c in self.cases)
            if passed(rows) and not evidence:
                if not self.pool(spec) and not record["dry_run"]["search"]["directory_places"]:
                    status = "exhausted"
                elif len(rounds) >= self.max_revisions:
                    status = "no_reports"
            elif passed(rows):
                status = "converged"
            elif revisions == self.max_revisions:
                status = "not_converged"
            else:
                revisions += 1
                accepted, record["proposals"] = self.revise(spec, rows)
                record["accepted"] = accepted is not None
                if accepted:
                    spec, rows = accepted
                    record["score_after"] = score(rows)
                if revisions == self.max_revisions:  # no dry run whose evidence could not be used any more
                    status = "converged" if passed(rows) else "not_converged"
            on_round(rounds)
        if status == "not_converged" and not score(rows)["seed_ok"]:
            status = "seed_failed"
        return spec, {"status": status, "revisions": revisions, "final_score": score(rows), "final_rows": rows,
                      "rounds": rounds, "cases": self.cases,
                      "used_files": sorted(self.sampled | {c["path"] for c in self.cases})}
