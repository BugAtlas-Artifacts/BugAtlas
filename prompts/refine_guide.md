How to revise. Change the spec only as far as the failures ask for, and state every change for the whole class:

- Correct code that is reported. Find out in general why such code is correct, and add or tighten the one condition
  that says so. First see whether one of "set_aside_conditions", if present, explains it: add that one back. Otherwise
  it is usually of one of these kinds:
  - something else makes the code correct: a check, release or guarantee in a helper, a callee, a caller, a later step
    or a managed mechanism. State it as "nothing else ...", and say what counts;
  - the bug cannot occur at this place: no caller, input, configuration or failure that this tree allows reaches it
    (a trigger that callers rule out, or that only broken firmware can cause, does not count);
  - it would have no effect that matters: say what must go wrong for the kernel or the user.
  If an existing condition was meant to exclude it, make that condition clearer instead of adding one.
- A bug that is missed. The spec follows the known bug too closely. Restate the condition for the whole class instead
  of listing the missed case: replace a particular API, resource, field or code shape by what it does in the bug.
- Every condition is decidable on its own by reading the code at one place and the helpers it calls. Merge conditions
  that ask the same question; do not split one, and do not add one that only repeats a detail of a listed place.
- Regexes match the operation that characterizes the class (the API family, the call shape, the ordering), not code
  that appears everywhere, such as any assignment, any allocation or any `if`. "selection" says how
  many files they select now. Aim for roughly 60 to 600: at most "review_budget" random ones are reviewed. A small
  directory or a rare operation may give fewer; do not add unrelated code to reach the range. Bound every repetition ({0,300}); no
  nested unbounded `.*`.
