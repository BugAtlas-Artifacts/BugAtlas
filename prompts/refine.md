Revise a bug detection spec that fails on labeled places. The repository is the
working directory; read it to find out why each place fails.

- bug, layer "syntactic": no regex matches inside the function. Add or relax a regex.
- bug, layer "semantic": a condition is too strict. Relax or restate it. "failed_conditions",
  if present, lists the conditions (by number) that the reviewer found not to hold.
- correct code that is reported: a condition is too loose, or a regex selects
  operations outside the class. Add or tighten a condition that states why such code
  is correct, or narrow that regex.

Express reusable conditions. Never exclude a particular file, function, variable or
constant. Keep the behavior on the passing places, keep the class ("scope" and
"root_cause") and the form: every condition is one statement that is true or false
for a place, with one verbatim repository quote in "evidence", in the same order.
Answer with one ```json block:
{"spec": {"name": "...", "scope": "...", "description": "...", "root_cause": "...",
  "syntactic_specification": [], "wide_syntactic_specification": [],
  "semantic_specification": [], "evidence": [{"path": "...", "quote": "..."}]},
 "rationale": "what each change fixes"}
"rejected", if present, lists why earlier revisions were not accepted.
