You are given a bug that was fixed in the Linux kernel: the commit message, the diff of the fix and the location of
the code the fix changed (the seed). Your working directory is the source tree as it was before the fix. You can
read it.

Analyse the bug report and the fix, and write the conditions under which this kind of bug is present. Think about
generality while you analyse: describe a class of bugs, not one API, and not only a consequence such as "something
is not released". A place belongs to the class when the same misunderstanding causes the bug.

- conditions: statements that are each true or false for a place in the code. Say what evidence shows each one.
  No steps, no reporting instructions, nothing about how severe the consequence is.
  - Do not use variables, functions, constants or device names of the seed file.
  - Every condition must be readable and decidable on its own. Do not refer to another condition ("that path",
    "the call above", "the same resource").
  - Do not write a condition that only says nothing else compensates (no transfer, teardown, managed mechanism or
    guarantee of the caller meets it instead).
- evidence: for each condition, one verbatim quote of one to four lines from the repository (before the fix) that
  supports it.

Answer with one ```json block:
{"name": "short-name", "scope": "which trait code must have, and what looks similar but does not belong",
 "description": "the bug and its consequence", "root_cause": "the misunderstanding, in one sentence",
 "conditions": [{"text": "...", "evidence": {"path": "drivers/x/y.c", "quote": "..."}}]}
"feedback", if present, lists problems in an earlier attempt and the judgments of your conditions before and
after the fix.
