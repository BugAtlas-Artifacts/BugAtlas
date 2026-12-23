# BugAtlas

Code for the paper *BugAtlas: Inferring Neuro-Symbolic Specifications for Bug Detection* (anonymous submission).

BugAtlas turns one existing bug fix into a reusable **bug specification** and uses it to find similar bugs. A
specification pairs **syntactic triggers** (regular expressions that cheaply select code) with **semantic
constraints** (natural-language conditions that must all hold for a place to be reported).

## How it works

![The workflow of BugAtlas](figs/workflow.png)

1. **Specification generalization** (`bugatlas/infer.py`).
   - *Core condition extraction*. Explain: an agent writes the conditions under which this kind of bug is present, each supported by a verbatim
     quote from the code.
     Reduce: each condition is removed in turn. The one that distinguishes the code before and after the fix, while
     the others together do not, is the core condition. The others are set aside.
   - *Related region exploration* (Explore): an agent rewrites the core condition without the names of the seed's code elements and searches the
     repository for other locations where some entity does the same thing.
   - *Specification generation* (Generalize): an agent writes the triggers and one semantic constraint that cover the seed and these locations.
     The constraint may not name identifiers private to the seed file, and must still distinguish the fix.
2. **Iterative specification refinement** (`bugatlas/refine.py`), at most three rounds. Each round:
   - *Dry run*: the specification runs on 20 files that were not looked at before.
   - *Search for missed bugs*: without seeing the specification, one agent searches the directory for bugs of the
     class of the seed (at most 12 places), and five more files are read one by one.
   - *Validation*: a validator that does not see the specification judges every place twice, and only agreeing verdicts
     count. A confirmed bug must also be of the class of the seed. Reported correct code is a false alarm, an unreported
     bug a miss.
   - *Revision*: misses widen the specification, false alarms tighten it. An agent makes up to four proposals; one is
     kept only if it is not overfitted and does better on everything labeled so far, with the seed bug still detected.
     The conditions set aside in step 1 can be added back here.
3. **Detection** (`bugatlas/detect.py`): the triggers select files, an agent checks every constraint in each file, and a
   validator that does not see the specification checks each report.

## Requirements

- Python 3.10+ and `pip install -r requirements.txt` (tree-sitter with its C grammar).
- `git`, and a clone of the Linux kernel that contains the fixes in `data/linux-seeds.tsv`.
- The [Claude Code](https://docs.claude.com/en/docs/claude-code) CLI on `PATH`, logged in. Every model call is a
  headless run with read-only tools, confined to a snapshot of the source tree without its Git history. The default is
  `claude-sonnet-5-5` with effort `high`.

Model calls cost money: inferring and refining one specification took about $13 on average, and detection with it
about $4.5. Collecting the names declared in a large driver directory can take several GB of memory per fix.

## Usage

```bash
# One fix
python3 -m bugatlas infer --patch 0f7ba7bc46fa0b574ccacf5672991b321e028492 \
  --codebase /path/to/linux --output-dir out/one

# All 50 Linux seeds
python3 -m bugatlas infer --table data/linux-seeds.tsv --codebase /path/to/linux --output-dir out/bugatlas

# Ablation without refinement
python3 -m bugatlas infer --table data/linux-seeds.tsv --codebase /path/to/linux --output-dir out/no-refine --no-refine

# Detection with one specification
python3 -m bugatlas detect --run out/bugatlas/05-0f7ba7bc46fa --codebase /path/to/linux
```

By default, dry runs and detection cover the top-level driver directory of the fix (e.g. `drivers/net`). Detection
runs at commit `97d73c8251` and reviews a random sample of at most 60 selected files. `--help` lists all options.

Repeating a command resumes it, because finished model calls are read from disk. Use a new output directory after
changing the code or the prompts.

## Output

Each fix has a directory `NN-<commit>/`:

| File | Content |
| --- | --- |
| `run.json` | status, options, score |
| `seed.json` | the fix: file, lines, diff, message |
| `inference.json` | every attempt of Explain, Reduce and Generalize with its checks, and the explored locations |
| `spec-initial.json`, `spec.json` | the specification before and after refinement |
| `refinement.json` | per round: sampled files, search for missed bugs, verdicts, score, proposed revisions |
| `calls.jsonl`, `calls/` | usage, cost and answer of every model call |
| `detect-<revision>/detection.json` | the validated reports |

Status after refinement:

| Status | Meaning |
| --- | --- |
| `converged` | every labeled place is judged correctly |
| `not_converged` | some place is still judged wrongly after the last revision |
| `seed_failed` | as above, and the seed bug itself is not detected |
| `exhausted`, `no_reports` | no evidence besides the seed: nothing was left to look at, or the round limit was reached |
| `not_refined` | run with `--no-refine` |
| `incomplete` | no specification passed the checks of stage 1 |
| `call_failed` | a model call failed; repeat the command |

## Tests

```bash
python3 -m unittest discover tests   # scripted model, no network
```

## Layout

```text
bugatlas/
├── __main__.py   command line
├── infer.py      stage 1: Explain, Reduce, Explore, Generalize
├── refine.py     stage 2: dry runs, search for missed bugs, revisions
├── detect.py     detection and validation
├── agent.py      model calls: retries, checks, cache, log
├── model.py      Claude Code CLI wrapper
├── csource.py    C source analysis (tree-sitter)
├── spec.py       specification format
├── scan.py       regex matching with a time limit
├── snapshots.py  source trees without Git history
└── patches.py    reading fixes
prompts/          one file per agent
data/             the 50 Linux seed fixes
figs/             the workflow figure
tests/
```
