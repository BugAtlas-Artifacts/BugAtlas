Below are conditions of a bug detection spec, the diff of a fix, and the functions the fix changes with their line
ranges in this tree. Your working directory is a source tree (the input says whether it is the tree before or after
the fix).

Judge every condition only at the place the fix changes: the entity or the piece of code that the statements the
fix adds, changes or removes are about. Read the code; follow callees, callers and definitions as far as the
condition needs. Judge each condition on its own, as written.

- relevant: whether the condition is about that place at all, that is, whether it describes the problem the fix
  repairs there. A condition about something the fix does not touch is not relevant.
- holds: whether the condition holds for that place in this tree. In the tree after the fix, find the place the fix
  changed and judge the code as it is now in this tree; do not judge the code before the fix.
- other_places: other places in these functions where the condition also holds (for example another member that is
  also never released). They do not change "holds"; list them with file, function, line and a short note.
- record: the file path and a verbatim quote of 1 to 4 lines from that file that shows why the condition holds or
  does not hold at the place the fix changes.

Finish with one ```json block, one entry per condition number:
{"1": {"relevant": true, "holds": true, "reason": "...", "record": {"path": "...", "quote": "..."},
       "other_places": [{"file": "...", "function": "...", "line": 123, "note": "..."}]}, "2": {...}}
