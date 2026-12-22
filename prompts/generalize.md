Write one reusable bug detection spec from a known bug. The input gives the core condition of the bug (it holds in
the functions the fix changes before the fix and no longer holds there after it), the same condition written
without the names of its elements, the code of the functions the fix changes before and after the fix, and code
locations found in the repository where some entity does what the condition's elements do, with the entity at each
location and whether it is the same entity as at the seed. The locations are not necessarily bugs. The working
directory is the repository before the fix; read it to check every statement.

Describe a class of bugs, not one API and not only a consequence such as "something is not released". Say in
"scope" which trait code must have, so that operations you do not list are covered too, and what looks similar but
does not belong.

- semantic_specification: exactly one condition: the core condition, reworded so that it covers the entities that
  play its elements at the locations. Do not split it into several conditions and do not add preconditions. It is
  one statement that is true or false for a place in the code. It must still hold in the functions the fix changes
  before the fix and no longer hold there after the fix. Do not use variables, functions, constants or device names
  of the seed file in it. Say what evidence shows it. No steps, no reporting instructions, nothing about how severe
  the consequence is.
- syntactic_specification: ORed regexes that select code for review. At least one regex must match inside the
  function the fix is in, and for every location in the input at least one regex must match inside the function of
  that location. Match the operations the class is about, correct uses included, and allow whitespace and line
  breaks.
- wide_syntactic_specification: leave it as an empty list.
- evidence: one verbatim quote of one to four lines from the repository that supports the condition.

Regexes run as Python `re` over a whole file without flags: `^` and `$` match only at the file edges and `.`
excludes newlines. Answer with one ```json block:
{"name": "short-name", "scope": "...", "description": "the bug and its consequence",
 "root_cause": "the misunderstanding, in one sentence",
 "syntactic_specification": ["..."], "wide_syntactic_specification": [],
 "semantic_specification": ["..."],
 "evidence": [{"path": "include/linux/x.h", "quote": "..."}]}
"feedback", if present, lists problems in an earlier attempt.
