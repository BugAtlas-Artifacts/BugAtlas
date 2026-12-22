Look for instances of the bug class below in the target file. The repository is the
working directory; use Read, Grep and Glob for evidence. Decide every numbered
condition separately and exactly as written, with evidence from the code.

Return two kinds of places, all of them in the target file:
- every condition holds: the place is reported as a bug
- exactly one condition does not hold as written, and you are still convinced that
  the code is wrong in the way "scope" and "description" say. These places show that
  a condition may be too strict. Correct code does not belong here.
Report one entry per operation, at its line. Answer with one ```json block:
{"places": [{"line": 12, "comment": "what goes wrong and on which path",
  "checks": [{"condition": 1, "holds": true, "evidence": "file:line facts"}]}]}
Give one check for every condition. Use an empty list when there is no such place.
