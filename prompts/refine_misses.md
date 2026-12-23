"seed" is the known bug that defines the class. A failure labeled "bug" is another bug of this class: "why_same_class"
says what both have in common. "scope", "root_cause" and "description" must stay true to the seed and to these reasons,
but may be more general than they are now.

A failure labeled "bug" was confirmed independently of the spec. When the spec misses one, the spec describes one instance of the class and not the class. Do not append
the missed case ("or ...", a second form, a regex for its names): rewrite name, scope, description, root cause and the
core condition together, as one statement about the root cause which the known bug and the missed bugs are all instances
of. Where the known bug and a missed bug have different things in the same role, name the role, and use the same words for that role in every
field. Then extend the regexes to the other ways the operation is written in "scan_dir". A regex that selects one
missed place by its names is of no use.
A more general core condition also meets more correct code. In the same rewrite, state as separate conditions, as far as
the class needs them: that nothing else makes the code correct, and what would count (a helper, a callee, a caller, a
later step, a managed mechanism, the subsystem core); that the case can occur, and which caller, input or failure that
the kernel has to handle leads to it; and what goes wrong for the kernel or the user in the end. Take the reasons from
the code you read at the places of the failures and from "why_labeled", not from the names in them.
If a missed bug cannot be covered without leaving the class, leave it out and say so in the rationale.

Handing back the spec unchanged is never an answer. "rejected" says what was wrong with earlier proposals: change that.
