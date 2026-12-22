Below is the core condition of a bug detection specification written for a fixed Linux kernel bug (the seed), the
code elements the condition names, and the seed location: the file and the functions the fix changes, with their
code before the fix. Your working directory is the source tree as it was before the fix. You can read and search
all of it.

Do two things:

1. Rewrite the condition as one sentence that does not use the names of these elements. Keep only what each element
   does in the condition.
2. Using that sentence, search the repository for other code locations where some entity does the same thing. It
   can be the same entity or another entity; do not merely list other occurrences of the identifiers themselves.
   Search wherever you see fit. There is no minimum number of locations. Do not judge whether a location is a bug.
   Do not report the seed location itself.

A location is a candidate: a function of the same kind as the function the fix changes at the seed, that is, the
function that would be reported if it had the bug. Its file and function are that candidate function, never the
place where a background fact is established (a definition, a write elsewhere, a locking rule). The evidence for
the location may come from another file: give its path and a verbatim quote of 1 to 4 lines from it.

For every location, give the file and function of the candidate, the line in it, the evidence (path and quote), and
for each element, the entity that does that element's thing at this location (as written in the code) and whether
it is the same entity as at the seed (same_entity).

Finish with one ```json block:
{"abstract": "the condition without the element names",
 "locations": [{"file": "drivers/x/y.c", "function": "...", "line": 123,
                "evidence": {"path": "drivers/x/y.c", "quote": "..."},
                "entities": [{"element": "...", "entity": "...", "same_entity": true}]}]}
