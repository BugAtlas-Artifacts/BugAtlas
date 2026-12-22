The failure with "id": "seed" (marked "is_seed": true) is the known bug the spec was made from. The revised spec must
detect it: some regex must match inside one of its "functions", and the reviewer must report it there. "diff" in
"seed" is the fix, and "changed_lines_before_fix" gives the lines it changes in this tree; use them to see where the
bug is and where it should be reported. Detect it through the class, not through the seed: do not add names of the
seed file (its variables, functions, constants or device), and do not add exceptions or conditions that only the seed
meets. The revision is still reviewed for overfitting.
