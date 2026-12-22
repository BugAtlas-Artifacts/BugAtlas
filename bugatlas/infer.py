"""Stage 1: infer a specification from one bug fix.

1. Explain (prompts/explain.md): an agent in the tree before the fix writes the conditions Psi under which this kind
   of bug is present, each with a verbatim quote that supports it (checked).
2. Reduce: for every condition psi_i, a separate agent judges whether psi_i alone, and whether the other conditions
   together, distinguish the fix. Conditions distinguish the fix when all of them hold at the place the fix changes
   before the fix and not all of them hold there after it; the empty set does not. psi_i is the core condition when
   it distinguishes the fix and the others together do not. Exactly one condition must be kept; otherwise the
   judgments go back to Explain. The other conditions are set aside for stage 2.
3. Explore (prompts/explore.md): an agent rewrites the core condition without the names of its elements and searches
   the repository for other locations where some entity does the same thing. A location is kept when its file names
   the function and its quote occurs verbatim.
4. Generalize (prompts/generalize.md): an agent writes the specification: regexes R and exactly one condition.
   Checks: no identifier private to the seed file in the condition; some regex matches inside the function the fix is
   in and inside the function of every location; the condition holds before the fix and no longer after it.

Explain and Generalize are retried with the reasons at most RETRIES times; then the seed fails (Incomplete).
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from .agent import BadAnswer, CallFailed, build_prompt
from .csource import changed_ranges, code_of, file_functions, functions_at, known_identifiers
from .patches import Incomplete, change_lines, patch_evidence
from .scan import scan
from .snapshots import read_source
from .spec import fields, form_problems, quote_found, word_in

RETRIES = 3
TOLERANCE = 15  # lines around a location whose function is not found in its file
TRAILER = re.compile(r"^(Fixes|Cc|Link|Closes|Reported-by|Reported-and-tested-by|Signed-off-by|Reviewed-by|"
                     r"Acked-by|Tested-by|Suggested-by|Co-developed-by|Reviewed-and-tested-by|Message-Id):.*$",
                     re.I | re.M)
KEYWORDS = {"if", "else", "for", "while", "do", "return", "sizeof", "struct", "union", "enum", "const", "static",
            "void", "int", "char", "long", "short", "unsigned", "signed", "bool", "true", "false", "NULL", "goto",
            "break", "continue", "switch", "case", "default", "typedef", "extern", "inline", "volatile", "u8", "u16",
            "u32", "u64", "s8", "s16", "s32", "s64", "size_t"}
BASIC = KEYWORDS | {"float", "double", "auto", "register", "restrict", "_Bool", "__u8", "__u16", "__u32", "__u64",
                    "__le16", "__le32", "__le64", "__be16", "__be32", "__be64", "uint8_t", "uint16_t", "uint32_t",
                    "uint64_t", "int8_t", "int16_t", "int32_t", "int64_t", "ssize_t", "loff_t", "uintptr_t",
                    "dma_addr_t", "phys_addr_t", "gfp_t", "irqreturn_t"}


# ---- the seed ------------------------------------------------------------------------------------------------------

def locate_seed(agent, repo, revision):
    """Pick the hunk that carries the fix; its line range comes from the diff itself."""
    patch = patch_evidence(repo, revision)
    hunks = [h for h in patch["hunks"] if Path(h["path"]).suffix in (".c", ".h")]
    if not hunks:
        raise Incomplete("no C source operation exists on both sides of the fix")
    chosen = hunks[0]
    if len(hunks) > 1:
        ids = {h["id"]: h for h in hunks}

        def check(answer):
            if not answer.get("inconclusive") and (type(answer.get("hunk")) is not int or answer["hunk"] not in ids):
                raise ValueError(f"unknown hunk: {answer.get('hunk')}")
            return answer

        answer = agent.ask("select-seed", build_prompt(["select_seed.md"], {
            "message": patch["message"], "hunks": [{k: h[k] for k in ("id", "path", "diff")} for h in hunks]}),
            check=check)
        if answer.get("inconclusive"):
            raise Incomplete(str(answer["inconclusive"]))
        chosen = ids[answer["hunk"]]
    low, high = chosen["parent_lines"]
    lines = [n for n in change_lines(chosen)["parent"] if low <= n <= high]
    if not lines:
        raise Incomplete("the hunk has no source before the fix at the edit")
    description = re.sub(r"\n{3,}", "\n\n", TRAILER.sub("", patch["message"])).strip()
    return {"fix": patch["fix"], "parent": patch["parent"], "path": chosen["old_path"],
            "lines": [min(lines), max(lines)], "description": description, "diff": chosen["diff"],
            "changed": patch["changed"]}


# ---- identifiers ---------------------------------------------------------------------------------------------------

def elements_of(text, known):
    """The code identifiers a condition names: words that look like code (in backticks, next to '(', '->' or '.', or
    with '_', a digit, an inner capital or all capitals) and that are known identifiers."""
    ticked = {w for span in re.findall(r"`([^`]+)`", text) for w in re.findall(r"[A-Za-z_]\w*", span)}
    found = []
    for m in re.finditer(r"[A-Za-z_]\w*", text):
        w = m.group()
        if w in KEYWORDS or w in found or w not in known:
            continue
        after, before = text[m.end():m.end() + 2], text[max(0, m.start() - 2):m.start()]
        if (w in ticked or after.startswith(("(", "->")) or re.match(r"\.[A-Za-z_]", after)
                or before.endswith("->") or re.search(r"[A-Za-z_)\]]\.$", before)
                or "_" in w or re.search(r"\d", w) or re.search(r"[a-z][A-Z]", w) or (w.isupper() and len(w) > 1)):
            found.append(w)
    return found


class PrivateNames:
    """A name is private to the seed when it occurs, as a whole word, in the seed file and in no other file of the
    repository before the fix. C keywords and basic types are never private."""

    def __init__(self, repo, revision, tree, seed_path):
        self.repo, self.revision, self.seed_path = repo, revision, seed_path
        self.seed_text = read_source(tree, seed_path)
        self.cache = {}

    def scope(self, name):
        """("private" | "public", note)"""
        if name not in self.cache:
            self.cache[name] = self._scope(name)
        return self.cache[name]

    def _scope(self, name):
        if name in BASIC:
            return "public", "C keyword or basic type"
        if not word_in(name, self.seed_text):
            return "public", "does not occur in the seed file"
        done = subprocess.run(["git", "-C", str(self.repo), "grep", "-l", "-w", "-F", "-e", name, self.revision],
                              capture_output=True, text=True, timeout=900)
        others = [f for f in (line.split(":", 1)[1] for line in done.stdout.splitlines() if ":" in line)
                  if f != self.seed_path]
        if others:
            return "public", f"occurs in {len(others)} other file(s), e.g. {others[:3]}"
        return "private", "occurs only in the seed file"


# ---- judgments at the place the fix changes ------------------------------------------------------------------------

class Judge:
    """Judges conditions at the place the fix changes, in the tree before or after it. Every answer quotes code. A
    quote must occur verbatim before the fix; after the fix it is recorded but not required."""

    def __init__(self, agent, trees, seed, functions):
        self.agent, self.trees, self.seed, self.functions = agent, trees, seed, functions

    def _ask(self, stage, prompt, conditions, side, check, sample):
        payload = {"tree": f"{side} the fix", "file": self.seed["path"], "diff": self.seed["diff"],
                   "functions": [{"name": n, "lines": [lo, hi]} for n, lo, hi in self.functions[side]],
                   "conditions": {str(i): c for i, c in enumerate(conditions, 1)}}
        return self.agent.ask(f"judge-{stage}-{side}", build_prompt([prompt], payload), tree=self.trees[side],
                              check=check, sample=sample)

    def _check_quote(self, side, answer, what):
        answer["record_quote_found"] = quote_found(self.trees[side], answer.get("record") or {})
        if side == "before" and not answer["record_quote_found"]:
            raise ValueError(f"{what}the quote does not occur verbatim in the cited file")

    def each(self, stage, conditions, side, sample):
        """{number: {relevant, holds, reason, record, other_places}}, every condition judged on its own."""
        def check(answer):
            for i in range(1, len(conditions) + 1):
                a = answer.get(str(i))
                if not isinstance(a, dict) or type(a.get("holds")) is not bool or type(
                        a.get("relevant")) is not bool:
                    raise ValueError(f"condition {i}: needs relevant and holds true/false")
                self._check_quote(side, a, f"condition {i}: ")
                if not isinstance(a.get("other_places", []), list):
                    raise ValueError(f"condition {i}: other_places must be a list")
            return answer

        return self._ask(stage, "judge_conditions.md", conditions, side, check, sample)

    def together(self, stage, conditions, side, sample):
        """{relevant, all_hold, not_holding, reason, record} for the conditions as one set."""
        def check(answer):
            if not isinstance(answer, dict) or type(answer.get("relevant")) is not bool or type(
                    answer.get("all_hold")) is not bool:
                raise ValueError("needs relevant and all_hold true/false")
            if not isinstance(answer.get("not_holding", []), list):
                raise ValueError("not_holding must be a list")
            self._check_quote(side, answer, "")
            return answer

        return self._ask(stage, "judge_condition_set.md", conditions, side, check, sample)

    def set_distinguishes(self, stage, conditions, sample):
        """(whether the set distinguishes the fix, record). No call is made for the empty set."""
        if not conditions:
            return False, {"empty": True}
        record = {"conditions": list(conditions)}
        before = record["before"] = self.together(stage, conditions, "before", sample)
        if not (before["relevant"] and before["all_hold"]):
            return False, record
        after = record["after"] = self.together(stage, conditions, "after", sample)
        return not after["all_hold"], record

    def condition_distinguishes(self, stage, condition, sample):
        """(record, problems): the condition is about the fixed place and holds there only before the fix."""
        record, problems = {}, []
        try:
            before = record["before"] = self.each(stage, [condition], "before", sample)
            b = before["1"]
            if not b["relevant"]:
                problems.append(f"condition 1 is not about the place the fix changes: {b.get('reason', '')}")
            elif not b["holds"]:
                problems.append(f"condition 1 does not hold at the place the fix changes before the fix: "
                                f"{b.get('reason', '')}")
            else:
                after = record["after"] = self.each(stage, [condition], "after", sample)
                if after["1"]["holds"]:
                    problems.append("after the fix the condition still holds at the place the fix changes: "
                                    + after["1"].get("reason", ""))
        except BadAnswer as exc:
            record["judge_failed"] = str(exc)
            problems.append(f"the before/after judgment gave no usable answer: {exc}")
        return record, problems


# ---- Explain and Reduce --------------------------------------------------------------------------------------------

def parse_explanation(answer):
    """(explanation, problems) from an Explain answer."""
    a = answer if isinstance(answer, dict) else {}
    conditions = a.get("conditions") if isinstance(a.get("conditions"), list) else []
    out = {k: a.get(k) for k in ("name", "scope", "description", "root_cause")}
    out["conditions"] = [c.get("text") if isinstance(c, dict) else None for c in conditions]
    out["evidence"] = [c.get("evidence") if isinstance(c, dict) else None for c in conditions]
    problems = [f"missing {k}" for k in ("name", "scope", "description", "root_cause")
                if not isinstance(out[k], str) or not out[k].strip()]
    if not conditions or any(not isinstance(t, str) or not t.strip() for t in out["conditions"]):
        problems.append("conditions must be a non-empty list of objects with a text")
    return out, problems


def reduce_conditions(judge, conditions, sample):
    """(numbers of the kept conditions, record, problems)"""
    numbers = range(1, len(conditions) + 1)
    record = {"alone": {}, "others": {}, "distinguishes_alone": {}, "others_distinguish": {}, "kept": []}
    try:
        before = record["alone"]["before"] = judge.each("alone", conditions, "before", sample)
        hold = [i for i in numbers if before[str(i)]["relevant"] and before[str(i)]["holds"]]
        after = record["alone"]["after"] = judge.each("alone", conditions, "after", sample) if hold else {}
        for i in numbers:
            record["distinguishes_alone"][str(i)] = i in hold and not after[str(i)]["holds"]
            others = [c for j, c in enumerate(conditions, 1) if j != i]
            record["others_distinguish"][str(i)], record["others"][str(i)] = judge.set_distinguishes(
                f"without{i}", others, sample)
    except BadAnswer as exc:
        record["judge_failed"] = str(exc)
        return [], record, [f"the before/after judgment gave no usable answer: {exc}"]
    kept = record["kept"] = [i for i in numbers if record["distinguishes_alone"][str(i)]
                             and not record["others_distinguish"][str(i)]]
    if len(kept) == 1:
        return kept, record, []
    return kept, record, [f"the reduction kept {len(kept)} conditions {kept}: exactly one condition must distinguish "
                          "the fix on its own (it holds at the place the fix changes before the fix and no longer "
                          "after it) while the other conditions together no longer do"]


def reduction_feedback(conditions, record):
    """The judgments of a reduction, with their quotes, for Explain."""
    def side(answer, keys):
        return {k: answer.get(k) for k in keys} if isinstance(answer, dict) else None

    out = []
    for i, text in enumerate(conditions, 1):
        others = record["others"].get(str(i), {})
        out.append({"condition": i, "text": text,
                    "alone": {"distinguishes_fix": record["distinguishes_alone"].get(str(i)),
                              **{s: side(record["alone"].get(s, {}).get(str(i)),
                                         ("relevant", "holds", "reason", "record")) for s in ("before", "after")}},
                    "other_conditions_together": {"distinguishes_fix": record["others_distinguish"].get(str(i)),
                                                  "empty": bool(others.get("empty")),
                                                  **{s: side(others.get(s), ("relevant", "all_hold", "not_holding",
                                                                             "reason", "record"))
                                                     for s in ("before", "after")}}})
    return out


def explain(agent, tree, seed, functions, judge):
    """(explanation with the number of its core condition, attempts)"""
    payload = {"commit_message": seed["description"], "diff": seed["diff"],
               "seed_location": f"{seed['path']}:{seed['lines'][0]}-{seed['lines'][1]}",
               "functions_changed_by_fix": [{"name": n, "lines": [lo, hi]} for n, lo, hi in functions["before"]]}
    attempts = []
    for attempt in range(RETRIES + 1):
        try:
            answer = agent.ask("explain", build_prompt(["explain.md"], payload), tree=tree, sample=attempt)
        except BadAnswer as exc:
            answer = {"error": str(exc)}
        result, problems = parse_explanation(answer)
        reduction = None
        if not problems:
            problems = [f"condition {i}: the evidence quote does not occur verbatim in "
                        f"{e.get('path') if isinstance(e, dict) else '?'} before the fix"
                        for i, e in enumerate(result["evidence"], 1)
                        if not (isinstance(e, dict) and quote_found(tree, e))]
        if not problems:
            kept, reduction, problems = reduce_conditions(judge, result["conditions"], attempt)
            if not problems:
                result["core"] = kept[0]
        attempts.append({"explanation": result, "reduction": reduction, "problems": problems})
        if not problems:
            return result, attempts
        payload["feedback"] = {"problems": problems, "previous": answer}
        if reduction and "judge_failed" not in reduction:
            payload["feedback"]["judgments"] = reduction_feedback(result["conditions"], reduction)
    failure = Incomplete(f"Explain checks failed after {RETRIES + 1} attempts: {problems}")
    failure.attempts = attempts
    raise failure


# ---- Explore -------------------------------------------------------------------------------------------------------

def explore(agent, tree, seed, core, elements, functions, code_before):
    """The core condition without the names of its elements, and other locations where entities do the same thing."""
    def check(answer):
        if not isinstance(answer, dict) or not isinstance(answer.get("locations"), list):
            raise ValueError("expected a locations array")
        if not isinstance(answer.get("abstract"), str):
            raise ValueError("expected abstract: the condition without the element names")
        for loc in answer["locations"]:
            if not isinstance(loc, dict) or not isinstance(loc.get("file"), str) or not isinstance(
                    loc.get("function"), str) or not isinstance(loc.get("evidence"), dict):
                raise ValueError("each location needs file, function and evidence (path, quote)")
            if not isinstance(loc.get("entities", []), list):
                raise ValueError("entities must be a list")
        return answer

    payload = {"condition": core, "elements": elements,
               "seed_location": {"file": seed["path"],
                                 "functions_changed_by_fix": [{"name": n, "lines": [lo, hi]}
                                                              for n, lo, hi in functions["before"]],
                                 "code_before_fix": code_before}}
    out = {"abstract": None, "locations": [], "dropped": []}
    try:
        answer = agent.ask("explore", build_prompt(["explore.md"], payload), tree=tree, check=check)
    except CallFailed as exc:  # stage 1 goes on without locations
        return dict(out, error=str(exc))
    out["abstract"] = answer["abstract"]
    for loc in answer["locations"]:
        try:
            named = word_in(loc["function"], read_source(tree, loc["file"]))
        except (ValueError, OSError):
            named = False
        found = quote_found(tree, loc["evidence"])
        if named and found:
            out["locations"].append(loc)
        else:
            out["dropped"].append(dict(loc, function_named=named, quote_found=found))
    return out


# ---- Generalize ----------------------------------------------------------------------------------------------------

def location_ranges(tree, locations):
    """The line range of each location: its function in its file, else the lines around its line, else None."""
    cache, out = {}, []
    for loc in locations:
        defs = cache.setdefault(loc["file"], file_functions(tree, loc["file"]))
        line = loc.get("line") if isinstance(loc.get("line"), int) else None
        hit = [d for d in defs if d[0] == loc.get("function")]
        if line is not None and len(hit) > 1:
            hit = [d for d in hit if d[1] <= line <= d[2]] or hit
        if not hit and line is not None:
            hit = [d for d in defs if d[1] <= line <= d[2]]
        out.append([hit[0][1], hit[0][2]] if hit
                   else [max(1, line - TOLERANCE), line + TOLERANCE] if line is not None else None)
    return out


def covered(tree, spec, files, ranges):
    """For every (file, range), whether some regex matches inside it."""
    hits = scan(spec["syntactic_specification"], tree.path, files=sorted(set(files)), timeout=600)
    return [bool(r) and any(a <= r[1] and b >= r[0] for a, b, _ in hits.get(f, [])) for f, r in zip(files, ranges)]


def generalize(agent, tree, seed, core, explored, names_in, seed_function, code, judge, select):
    """(specification, record). record["problems"] is empty when every check passed."""
    locations = explored["locations"]
    files = [seed["path"]] + [l["file"] for l in locations]
    ranges = [[seed_function[1], seed_function[2]]] + location_ranges(tree, locations)
    payload = {"core_condition": core,
               "condition_without_element_names": explored["abstract"],
               "seed_location": {"file": seed["path"], "function_the_fix_is_in": seed_function[0],
                                 "functions_changed_by_fix": code},
               "locations": [{k: l.get(k) for k in ("file", "function", "line", "evidence", "entities")}
                             for l in locations]}
    attempts = []
    for attempt in range(RETRIES + 1):
        try:
            answer = agent.ask("generalize", build_prompt(["generalize.md"], payload), tree=tree, sample=attempt)
        except BadAnswer as exc:
            answer = {"error": str(exc)}
        spec = dict(fields(answer if isinstance(answer, dict) else {}), wide_syntactic_specification=[])
        problems, checks, feedback = form_problems(spec), {}, {}
        if not problems and len(spec["semantic_specification"]) != 1:
            problems.append(f"give exactly one condition, not {len(spec['semantic_specification'])}")
        if not problems:
            condition = spec["semantic_specification"][0]
            scopes = names_in(condition)
            checks["identifiers"] = {n: {"scope": s, "note": note} for n, (s, note) in scopes.items()}
            private = sorted(n for n, (s, _) in scopes.items() if s == "private" and word_in(n, condition))
            if private:
                problems.append(f"the condition names private identifiers of the seed file {private}; describe what "
                                "they do or hold instead")
            try:
                inside = covered(tree, spec, files, ranges)
                checks.update(seed_function_covered=inside[0], locations_covered=sum(inside[1:]),
                              locations=len(locations))
                if not inside[0]:
                    problems.append(f"no regex matches inside the function the fix is in ({seed_function[0]})")
                missing = [{k: l.get(k) for k in ("file", "function", "line")}
                           for l, ok in zip(locations, inside[1:]) if not ok]
                if missing:
                    problems.append(f"{len(missing)} of {len(locations)} locations are not matched by any regex inside "
                                    "their function")
                    feedback["uncovered_locations"] = missing
                checks["selected_files"] = len(select(spec["syntactic_specification"]))
            except ValueError as exc:
                problems.append(str(exc))
        if not problems:
            checks["judgment"], problems = judge.condition_distinguishes(
                "generalized", spec["semantic_specification"][0], attempt)
        attempts.append({"spec": spec, "checks": checks, "problems": problems})
        if not problems:
            break
        payload["feedback"] = dict(feedback, problems=problems, previous=spec)
    return spec, {"attempts": attempts, "problems": problems}


# ---- stage 1 -------------------------------------------------------------------------------------------------------

def infer(agent, tree, fixed, seed, select, *, repo, scan_dir, cache_dir, save=lambda record: None):
    """Return (specification, record). `select` lists the files that a list of regexes selects. The conditions the
    reduction set aside are stored in the specification for the refiner; they are not conditions of it."""
    record = {"scan_dir": scan_dir}
    try:
        ranges = record["changed_ranges"] = changed_ranges(tree, fixed, seed["path"])
        functions = record["changed_functions"] = {
            "before": functions_at(tree, seed["path"], ranges["before"]),
            "after": functions_at(fixed, seed["path"], ranges["after"])}
        low, high = seed["lines"]
        named = [f for f in functions["before"] if f[0]]
        seed_function = next((f for f in named if f[1] <= high and f[2] >= low),
                             named[0] if named else functions["before"][0])
        code = {"before": code_of(tree, seed["path"], functions["before"]),
                "after": code_of(fixed, seed["path"], functions["after"])}
        judge = Judge(agent, {"before": tree, "after": fixed}, seed, functions)
        try:
            explanation, record["explain"] = explain(agent, tree, seed, functions, judge)
        except Incomplete as exc:
            record["explain"] = getattr(exc, "attempts", None)
            raise
        conditions = [{"text": c, "evidence": e} for c, e in zip(explanation["conditions"], explanation["evidence"])]
        core = record["core_condition"] = conditions[explanation["core"] - 1]
        aside = record["set_aside_conditions"] = [c for i, c in enumerate(conditions, 1) if i != explanation["core"]]
        save(record)

        known = known_identifiers(tree, scan_dir, seed["path"], cache_dir)
        elements = record["elements"] = elements_of(core["text"], known)
        private = PrivateNames(repo, seed["parent"], tree, seed["path"])

        def names_in(text):
            return {n: private.scope(n) for n in dict.fromkeys(elements + elements_of(text, known))}

        explored = record["explore"] = explore(agent, tree, seed, core["text"], elements, functions, code["before"])
        save(record)
        spec, record["generalize"] = generalize(agent, tree, seed, core, explored, names_in, seed_function, code, judge,
                                                select)
        if record["generalize"]["problems"]:
            raise Incomplete(f"Generalize checks failed after {RETRIES + 1} attempts: "
                             f"{record['generalize']['problems']}")
    except Exception as exc:
        record["failed"] = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        save(record)
    return dict(fields(spec), set_aside_conditions=aside), record
