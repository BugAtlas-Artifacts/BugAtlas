"""Tests with a scripted model on a small repository; no network and no model call.

    python3 -m unittest discover tests
"""

import json
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

import bugatlas.__main__ as cli
from bugatlas import refine
from bugatlas.agent import Agent, BadAnswer, CallFailed, escaped_paths
from bugatlas.csource import block_range, changed_ranges, file_functions, functions_at
from bugatlas.detect import detect_bugs
from bugatlas.infer import Judge, PrivateNames, elements_of, locate_seed, reduce_conditions
from bugatlas.model import ModelError, ModelResult, extract_json
from bugatlas.refine import Refiner, better
from bugatlas.scan import SlowPattern, scan
from bugatlas.snapshots import Snapshots, read_source, safe_path
from bugatlas.spec import form_problems, quote_found


def driver(name, fixed=True, api="res_get"):
    put = "\tres_put(r);\n" if fixed else ""
    return (f"#include \"res.h\"\n\nstatic int {name}_probe(struct dev *d)\n{{\n\tstruct res *r = {api}(d);\n"
            f"\tif (!r)\n\t\treturn -1;\n\tuse_res(r);\n{put}\treturn 0;\n}}\n")


CORE, CONTEXT = "The reference is never dropped.", "The function takes a counted reference."
QUOTE = {"path": "drivers/x/a.c", "quote": "struct res *r = res_get(d);"}
SPEC = {"name": "res-leak", "scope": "lookups that count", "description": "the reference is leaked",
        "root_cause": "the lookup takes a reference", "syntactic_specification": [r"res_get\s*\("],
        "wide_syntactic_specification": [], "semantic_specification": [CORE], "evidence": [QUOTE]}
OPTIONS = {"model": "test-model", "effort": "high", "timeout": 5, "workers": 2, "refine": True, "max_revisions": 3,
           "sample_size": 2, "seed": 0, "scan_dir": None}


class Model:
    """A scripted model that judges the real files of its working directory. `overrides` replaces one answer."""

    MARKS = {"explain": "You are given a bug that was fixed", "each": "Below are conditions of a bug detection spec",
             "together": "Below is a set of conditions", "explore": "Below is the core condition",
             "generalize": "Write one reusable bug detection spec", "detect": "Look for instances of the bug class",
             "same_class": "Decide whether a confirmed bug", "refine": "Revise a bug detection spec",
             "search_file": "Look in the target file for bugs of the same class",
             "search_directory": "Search a directory of the repository for bugs",
             "overfit": "Review a proposed revision", "validate": "# Linux Bug Report Validator"}

    def __init__(self):
        self.prompts, self.overrides, self.lock = [], {}, threading.Lock()

    def __call__(self, prompt, *, cwd, tools, **options):
        stage = next(k for k, mark in self.MARKS.items() if prompt.startswith(mark))
        payload = json.loads(prompt.split("\n\nInput JSON:\n", 1)[1]) if "\n\nInput JSON:\n" in prompt else None
        with self.lock:
            self.prompts.append((stage, prompt, payload))
        answer = (self.overrides.get(stage) or getattr(self, stage))(payload, Path(cwd))
        return ModelResult("```json\n" + json.dumps(answer) + "\n```", {}, 0.0, [])

    def payloads(self, stage):
        return [p for s, _, p in self.prompts if s == stage]

    @staticmethod
    def leaks(cwd, path):
        return "res_put" not in (cwd / path).read_text()

    def explain(self, p, cwd):
        return {**{k: SPEC[k] for k in ("name", "scope", "description", "root_cause")},
                "conditions": [{"text": t, "evidence": QUOTE} for t in (CONTEXT, CORE)]}

    def _holds(self, condition, p, cwd):
        return condition != CORE or self.leaks(cwd, p["file"])

    def each(self, p, cwd):
        return {i: {"relevant": True, "holds": self._holds(c, p, cwd), "reason": "r", "record": QUOTE}
                for i, c in p["conditions"].items()}

    def together(self, p, cwd):
        return {"relevant": True, "all_hold": all(self._holds(c, p, cwd) for c in p["conditions"].values()),
                "not_holding": [], "reason": "r", "record": QUOTE}

    def explore(self, p, cwd):
        def location(name, quote):
            return {"file": f"drivers/x/{name}.c", "function": f"{name}_probe", "line": 5, "entities": [],
                    "evidence": {"path": f"drivers/x/{name}.c", "quote": quote}}
        return {"abstract": "It is never dropped.", "locations": [
            location("b", "struct res *r = res_get(d);"), location("c", "this is not in the file")]}

    def generalize(self, p, cwd):
        return SPEC

    def detect(self, p, cwd):
        n = len(p["conditions"])
        return {"places": [{"line": 5, "comment": "leak", "checks": [
            {"condition": i, "holds": True} for i in range(1, n + 1)]}] if self.leaks(cwd, p["path"]) else []}

    def validate(self, p, cwd):
        return {"verdict": "TP", "confidence": 9, "reason": "real", "evidence": "x"}

    def same_class(self, p, cwd):
        return {"same_class": True, "reason": "same"}

    def search_file(self, p, cwd):
        return {"places": []}

    search_directory = search_file

    def refine(self, p, cwd):
        return {"spec": p["spec"], "rationale": "none"}

    def overfit(self, p, cwd):
        return {"verdict": "accept", "reason": "general"}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.repo, self.model = self.base / "repo", Model()
        for directory in ("drivers/x", "drivers/y", "include"):
            (self.repo / directory).mkdir(parents=True)
        self.git("init", "-q")
        self.put("include/res.h", "struct res *res_get(struct dev *d);\nvoid res_put(struct res *r);\n")
        for name in "bcef":
            self.put(f"drivers/x/{name}.c", driver(name))
        self.put("drivers/x/a.c", driver("a", fixed=False))
        self.put("drivers/x/sub.c", "int unrelated;\n")
        self.commit("add drivers")
        self.put("drivers/x/a.c", driver("a"))
        self.fix = self.commit("a: fix reference leak\n\nThe reference is never dropped.\n\nFixes: 123456789abc\n"
                               "Signed-off-by: T <t@localhost>")

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=T", "-c", "user.email=t@localhost", *args],
                              check=True, capture_output=True, text=True).stdout

    def put(self, name, text):
        (self.repo / name).write_text(text)

    def commit(self, message):
        self.git("add", ".")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD").strip()

    def agent(self, run=None):
        return Agent(tempfile.mkdtemp(dir=self.base), "test-model", effort="high", run=run or self.model,
                     sleep=lambda s: None)

    def seed_and_trees(self):
        seed, snaps = locate_seed(self.agent(), self.repo, self.fix), Snapshots(self.repo, self.base / "trees")
        return seed, snaps.get(seed["parent"]), snaps.get(seed["fix"])

    def run_case(self, name="run", **options):
        self.addCleanup(setattr, cli, "CACHE", cli.CACHE)
        cli.CACHE = self.base / "cache"
        return cli.run_case(self.repo, self.fix, self.base / name, dict(OPTIONS, **options), run=self.model)

    def load(self, name):
        return json.loads((self.base / name).read_text())


class InferTest(Base):
    def test_end_to_end(self):
        run = self.run_case()
        self.assertEqual("exhausted", run["status"], run)  # no other driver leaks
        spec, record = self.load("run/spec-initial.json"), self.load("run/inference.json")
        self.assertEqual(CORE, record["core_condition"]["text"])
        self.assertEqual([CONTEXT], [c["text"] for c in spec["set_aside_conditions"]])
        self.assertEqual(["drivers/x/b.c"], [l["file"] for l in record["explore"]["locations"]])
        self.assertEqual([False], [l["quote_found"] for l in record["explore"]["dropped"]])
        self.assertEqual(spec, self.load("run/spec.json"))
        first = self.load("run/refinement.json")["rounds"][0]["dry_run"]["sampled"]
        self.assertEqual("drivers/x/b.c", first[0])  # explored files come first
        calls = len(self.model.prompts)
        self.run_case()
        self.assertEqual(calls, len(self.model.prompts))  # a finished case is not run again

    def test_without_refinement(self):
        self.assertEqual("not_refined", self.run_case(refine=False)["status"])
        self.assertEqual([], self.model.payloads("detect"))

    def test_a_reduction_without_one_core_goes_back_to_explain(self):
        good = self.model.explain
        self.model.overrides["explain"] = lambda p, cwd: good(p, cwd) if "feedback" in p else dict(
            good(p, cwd), conditions=[{"text": CONTEXT, "evidence": QUOTE}])
        self.assertEqual("not_refined", self.run_case(refine=False)["status"])
        feedback = self.model.payloads("explain")[1]["feedback"]
        self.assertIn("kept 0 conditions", feedback["problems"][0])
        self.assertTrue(feedback["judgments"][0]["other_conditions_together"]["empty"])

    def test_a_seed_that_never_passes_is_incomplete(self):
        self.model.overrides["generalize"] = lambda p, cwd: dict(SPEC, syntactic_specification=["nothing_here"])
        run = self.run_case()
        self.assertEqual("incomplete", run["status"])
        self.assertIn("Generalize", run["reason"])
        self.assertEqual(4, len(self.model.payloads("generalize")))
        self.assertFalse((self.base / "run/spec.json").exists())

    def test_reduction_keeps_the_condition_the_fix_flips(self):
        seed, tree, fixed = self.seed_and_trees()
        functions = {"before": [("a_probe", 3, 10)], "after": [("a_probe", 3, 11)]}
        judge = Judge(self.agent(), {"before": tree, "after": fixed}, seed, functions)
        self.assertEqual([2], reduce_conditions(judge, [CONTEXT, CORE], 0)[0])
        self.assertEqual([1], reduce_conditions(judge, [CORE], 0)[0])
        kept, _, problems = reduce_conditions(judge, [CORE, CORE], 0)  # the violation is split: neither is needed
        self.assertEqual(([], 1), (kept, len(problems)))

    def test_quotes_are_required_before_the_fix_only(self):
        seed, tree, fixed = self.seed_and_trees()
        functions = {"before": [("a_probe", 3, 10)], "after": [("a_probe", 3, 11)]}
        judge = Judge(self.agent(), {"before": tree, "after": fixed}, seed, functions)
        good = self.model.each
        self.model.overrides["each"] = lambda p, cwd: {
            i: dict(a, record={"path": "drivers/x/a.c", "quote": "not in this file"}) for i, a in good(p, cwd).items()}
        with self.assertRaises(BadAnswer):
            judge.each("x", [CORE], "before", 0)
        self.assertFalse(judge.each("x", [CORE], "after", 0)["1"]["record_quote_found"])

    def test_private_names(self):
        seed, tree, _ = self.seed_and_trees()
        private = PrivateNames(self.repo, seed["parent"], tree, seed["path"])
        self.assertEqual(["private", "public", "public", "public"],
                         [private.scope(n)[0] for n in ("a_probe", "res_get", "int", "absent")])
        self.assertEqual(["res_get", "count"], elements_of("Calls res_get() and `count` but not other",
                                                           {"res_get", "count", "other", "but"}))

    def test_seed(self):
        seed, _, _ = self.seed_and_trees()
        self.assertEqual(("drivers/x/a.c", "a: fix reference leak\n\nThe reference is never dropped."),
                         (seed["path"], seed["description"]))


class RefineTest(Base):
    def refiner(self, **options):
        seed, tree, fixed = self.seed_and_trees()
        refiner = Refiner(self.agent(), tree, seed, scan_dir="drivers", workers=2, **options)
        refiner.use_inference({"explore": {"locations": []},
                               "changed_ranges": changed_ranges(tree, fixed, seed["path"]),
                               "changed_functions": {"before": [["a_probe", 3, 10]]}})
        return refiner

    def report_everything(self, verdict="FP"):
        self.model.overrides["detect"] = lambda p, cwd: {"places": [
            {"line": 5, "comment": "leak", "checks": [{"condition": int(i), "holds": True} for i in p["conditions"]]}]}
        self.model.overrides["validate"] = lambda p, cwd: {"verdict": verdict, "reason": "r", "evidence": "e"}

    def another_api(self, name, **options):
        """t.c uses another API and is wrong; only the searches can find it. `name` gives the name of each proposal; the
        detector reports t.c only with the specification called "loose"."""
        self.put("drivers/y/t.c", driver("t", fixed=False, api="res_take"))
        self.put("drivers/x/a.c", driver("a", fixed=False))
        self.commit("bug")
        self.put("drivers/x/a.c", driver("a"))
        self.fix = self.commit("a: fix reference leak again")
        wide = dict(SPEC, syntactic_specification=[r"res_(get|take)\s*\("])
        detect = self.model.detect
        self.model.overrides.update(
            search_file=lambda p, cwd: {"places": [
                {"line": 5, "comment": "leak"}] if p["path"] == "drivers/y/t.c" else []},
            detect=lambda p, cwd: detect(p, cwd) if p["path"] == "drivers/x/a.c" or p["name"] == "loose" else {
                "places": []},
            refine=lambda p, cwd: {"spec": dict(wide, name=name()), "rationale": "r"})
        refiner = self.refiner(**dict({"sample_size": 1}, **options))
        refiner.explored = {"drivers/y/t.c"}
        return refiner

    def test_a_better_revision_is_accepted_and_keeps_the_set_aside_conditions(self):
        self.report_everything()
        everything = self.model.overrides["detect"]
        self.model.overrides["detect"] = lambda p, cwd: (
            Model.detect(self.model, p, cwd) if len(p["conditions"]) == 2 else everything(p, cwd))
        self.model.overrides["refine"] = lambda p, cwd: {"spec": dict(
            p["spec"], semantic_specification=[CORE, CONTEXT])}
        aside = [{"text": CONTEXT, "evidence": QUOTE}]
        spec, result = self.refiner(sample_size=2).run(dict(SPEC, set_aside_conditions=aside))
        self.assertEqual(("converged", 1), (result["status"], result["revisions"]))
        self.assertEqual(([CORE, CONTEXT], aside), (spec["semantic_specification"], spec["set_aside_conditions"]))
        self.assertEqual(aside, self.model.payloads("refine")[0]["set_aside_conditions"])
        self.assertFalse([1 for s, p, _ in self.model.prompts if s != "refine" and "set_aside" in p])

    def test_rejected_revisions_keep_the_specification(self):
        self.report_everything()
        self.model.overrides["refine"] = lambda p, cwd: {"spec": dict(SPEC, scope="other")}
        general = dict(self.model.overrides)
        for stage, answer, text in (
                ("overfit", {"verdict": "reject", "reason": "names a case"}, "overfitting"),
                ("refine", {"spec": dict(SPEC, syntactic_specification=["("])}, "invalid regex"),
                ("refine", {"spec": dict(SPEC, name="same")}, "unchanged"),
                ("refine", {"spec": dict(SPEC, scope="same")}, "not better")):
            with self.subTest(text):
                self.model.overrides[stage] = lambda p, cwd: answer
                spec, result = self.refiner(max_revisions=1).run(SPEC)
                self.model.overrides = dict(general)
                self.assertEqual((SPEC, "not_converged"), (spec, result["status"]))
                self.assertIn(text, result["rounds"][0]["proposals"][0]["rejected"])
                self.assertIn(text, self.model.payloads("refine")[-1]["rejected"][0])

    def test_an_undetected_seed_is_marked_for_the_refiner(self):
        self.model.overrides["detect"] = lambda p, cwd: {"places": []}
        _, result = self.refiner(max_revisions=1).run(SPEC)
        self.assertEqual("seed_failed", result["status"])
        failure = self.model.payloads("refine")[0]["failures"][0]
        self.assertEqual((True, ["semantic"]), (failure["is_seed"], failure["layers"]))
        self.assertEqual([[3, 10]], failure["functions"])

    def test_rounds_without_reports(self):
        self.assertEqual("exhausted", self.refiner(sample_size=2).run(SPEC)[1]["status"])
        refiner = self.refiner(sample_size=1, max_revisions=2)
        self.addCleanup(setattr, refine, "SEARCH_FILES", refine.SEARCH_FILES)
        refine.SEARCH_FILES = 0
        _, result = refiner.run(SPEC)
        self.assertEqual(("no_reports", 2), (result["status"], len(result["rounds"])))

    def test_a_missed_bug_widens_the_specification(self):
        spec, result = self.another_api(lambda: "loose").run(SPEC)
        self.assertEqual(("loose", "converged"), (spec["name"], result["status"]))
        self.assertEqual([("seed", True), ("probe", True)], [(c["origin"], c["bug"]) for c in result["cases"]])
        self.assertEqual(["syntactic", "semantic"], self.model.payloads("refine")[0]["failures"][0]["layers"])
        for stage in ("search_file", "search_directory", "same_class"):  # the specification is never shown
            self.assertTrue(self.model.payloads(stage))
            self.assertTrue(all("known_bug" in p and "spec" not in p for p in self.model.payloads(stage)))

    def test_proposals_go_on_after_a_rejection_and_say_why(self):
        names = iter(["strict", "strict again", "loose"])
        spec, _ = self.another_api(lambda: next(names)).run(SPEC)
        self.assertEqual("loose", spec["name"])
        payloads = self.model.payloads("refine")
        self.assertEqual([0, 1, 2], [len(p.get("rejected", [])) for p in payloads])
        self.assertIn("not reported by the reviewer", payloads[-1]["rejected"][-1])
        self.assertEqual("same", payloads[-1]["failures"][0]["why_same_class"])
        judged = self.model.payloads("overfit")
        self.assertTrue(all(p["known_bug"] == payloads[-1]["seed"] for p in judged))
        self.assertTrue(all(q["why_same_class"] == "same" for p in judged for q in p["places"]))

    def test_the_directory_search_adds_missed_bugs(self):
        refiner = self.another_api(lambda: "loose")
        refiner.explored = set()  # t.c must come from the directory search
        found = [{"file": f, "line": 5, "comment": "leak"}
                 for f in ("drivers/y/t.c", "drivers/x/a.c", "../x.c", "sound/n.c", "drivers/x/none.c")]
        self.model.overrides.update(search_file=lambda p, cwd: {"places": []},
                                    search_directory=lambda p, cwd: {"places": found})
        record = refiner.dry_run(dict(SPEC, syntactic_specification=["no_such_call"]))
        self.assertEqual(["drivers/y/t.c:5"], record["search"]["directory_places"])
        self.assertEqual([("probe", True)], [(c["origin"], c["bug"]) for c in refiner.cases[1:]])

    def test_an_empty_sample_does_not_end_the_run_while_the_search_finds_places(self):
        refiner, places = self.another_api(lambda: "loose"), iter(["drivers/x/b.c", "drivers/y/t.c"])
        refiner.explored = set()
        self.model.overrides.update(
            search_file=lambda p, cwd: {"places": []},
            search_directory=lambda p, cwd: {"places": [{"file": f, "line": 5, "comment": "leak"}
                                                        for f in [next(places, None)] if f]},
            validate=lambda p, cwd: {"verdict": "UNCERTAIN", "reason": "r", "evidence": "e"})
        _, result = refiner.run(dict(SPEC, syntactic_specification=[r"\ba_probe\b"]))
        self.assertEqual(("exhausted", 3), (result["status"], len(result["rounds"])))

    def test_labels_need_two_agreeing_validations(self):
        refiner, votes = self.another_api(lambda: "loose"), iter(["TP", "FP"])
        self.model.overrides["validate"] = lambda p, cwd: {"verdict": next(votes), "reason": "r", "evidence": "e"}
        self.assertEqual(["SPLIT"], [j["verdict"] for j in refiner.dry_run(SPEC)["judged"]])
        self.assertEqual(1, len(refiner.cases))

    def test_confirmed_reports_of_the_same_class_converge(self):
        self.report_everything("TP")
        _, result = self.refiner().run(SPEC)
        self.assertEqual("converged", result["status"])
        self.assertEqual({"bug"}, {"bug" if c["bug"] else "correct" for c in result["cases"]})

    def test_tiers(self):
        refiner = self.refiner()
        refiner.explored = {"drivers/y/q.c"}
        self.assertEqual([["drivers/y/q.c"], ["drivers/x/b.c"], ["drivers/y/r.c"]],
                         refiner.tiers(["drivers/x/b.c", "drivers/y/q.c", "drivers/y/r.c"]))

    def test_score_order(self):
        def s(seed_ok, misses, false_alarms):
            return {"seed_ok": seed_ok, "misses": misses, "false_alarms": false_alarms}
        self.assertTrue(better(s(True, 1, 5), s(False, 1, 0)))
        self.assertTrue(better(s(True, 0, 2), s(True, 1, 1)))
        self.assertFalse(better(s(True, 1, 1), s(True, 1, 1)))


class DetectTest(Base):
    def test_reports_are_validated_without_the_specification(self):
        _, tree, _ = self.seed_and_trees()
        report = detect_bugs(self.agent(), tree, SPEC, scan_dir="drivers", extensions=(".c", ".h"), workers=2,
                             max_files=0, rng_seed=0)
        self.assertEqual((5, 5, 1), (report["files_matched"], report["files_reviewed"], len(report["reports"])))
        self.assertEqual({"TP": 1}, dict(report["validation"]))
        self.assertNotIn(CORE, next(p for s, p, _ in self.model.prompts if s == "validate"))
        sampled = detect_bugs(self.agent(), tree, SPEC, scan_dir="drivers", extensions=(".c",), workers=2, max_files=2,
                              rng_seed=0)
        self.assertEqual(2, sampled["files_reviewed"])

    def test_a_failed_call_is_not_a_clean_file(self):
        _, tree, _ = self.seed_and_trees()

        def run(prompt, **options):
            raise ModelError("claude exited 1")
        report = detect_bugs(self.agent(run), tree, SPEC, scan_dir="drivers", extensions=(".c",), workers=2,
                             max_files=0, rng_seed=0)
        self.assertEqual((0, 5), (report["files_reviewed"], len(report["failed_files"])))


class HelperTest(Base):
    def test_agent_retries_caches_and_checks(self):
        answers = iter(["no json", '{"a": 1}'])
        agent = self.agent(lambda prompt, **o: ModelResult(next(answers), {}, 0.0, []))
        self.assertEqual({"a": 1}, agent.ask("s", "p"))
        self.assertEqual({"a": 1}, agent.ask("s", "p"))  # from the cache

        def refuse(answer):
            raise ValueError("never good enough")
        with self.assertRaises(BadAnswer):
            self.agent(lambda prompt, **o: ModelResult("{}", {}, 0.0, [])).ask("s", "p", check=refuse)
        with self.assertRaises(CallFailed):
            self.agent(lambda prompt, **o: ModelResult("{}", {"modelUsage": {"other": 1}}, 0.0, [])).ask("s", "p")

    def test_paths_outside_the_snapshot(self):
        def use(name, i="1", **args):
            return {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": i, "name": name, "input": args}]}}
        denied = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "9", "is_error": True}]}}
        events = [use("Read", file_path="ok.c"), use("Read", file_path="../secret"), use("Glob", pattern="/etc/**"),
                  use("Bash", command="ls"), use("Read", "9", file_path="/denied"), denied]
        self.assertEqual(["../secret", "/etc/**", "tool Bash"], escaped_paths(events, self.base))
        stored = "/h/.claude/projects/{}/34e8f867-2d13-47da-92e1-f9f6ba016c4e/tool-results/t_01.txt"
        own = "".join(c if c.isalnum() else "-" for c in str(self.base))
        self.assertEqual([], escaped_paths([use("Read", file_path=stored.format(own))], self.base))
        self.assertEqual(1, len(escaped_paths([use("Read", file_path=stored.format("-other"))], self.base)))

    def test_c_source(self):
        seed, tree, fixed = self.seed_and_trees()
        self.assertEqual([("a_probe", 3, 10)], file_functions(tree, "drivers/x/a.c"))
        self.assertEqual([(None, 1, 2)], functions_at(tree, "drivers/x/a.c", [[1, 2]]))
        self.assertEqual({"before": [[3, 10]], "after": [[3, 11]]}, changed_ranges(tree, fixed, seed["path"]))
        self.assertEqual([1, 2], block_range("int a;\nint b;\n", [1, 1], "x.c"))

    def test_scan_has_a_time_limit(self):
        self.put("drivers/y/slow.c", "a" * 40)
        with self.assertRaises(SlowPattern):
            scan([r"(a+)+$b"], self.repo, files=["drivers/y/slow.c"], timeout=2)

    def test_specification_form(self):
        self.assertEqual([], form_problems(SPEC))
        self.assertIn("regex matches the empty string: a*", form_problems(dict(SPEC, syntactic_specification=["a*"])))
        self.assertEqual({"a": [1]}, extract_json('text ```json\n{"a": [1]}\n``` more'))

    def test_snapshots_have_no_history_and_paths_are_confined(self):
        _, tree, _ = self.seed_and_trees()
        self.assertFalse((tree.path / ".git").exists())
        self.assertTrue(quote_found(tree, QUOTE))
        self.assertIn("res_get", read_source(tree, "drivers/x/a.c"))
        with self.assertRaises(ValueError):
            safe_path(tree.path, "../repo/drivers/x/a.c")

    def test_table_of_fixes(self):
        table = self.base / "t.tsv"
        table.write_text("case\tfix\n1\t" + "a" * 40 + "\n")
        self.assertEqual(["a" * 40], cli.read_fixes(str(table)))
        self.assertEqual(50, len(cli.read_fixes(str(Path(cli.__file__).resolve().parents[1] / "data/linux-seeds.tsv"))))


if __name__ == "__main__":
    unittest.main()
