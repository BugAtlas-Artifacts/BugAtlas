"set_aside_conditions" in the input are conditions of the seed bug that were set aside when the spec was made: they
do not state what the code does wrong, but they describe circumstances of the seed. They are not part of the spec.
When correct code is reported because a circumstance of the seed does not hold there, you may add the corresponding
condition back to "semantic_specification" as a new condition, with its evidence. Do not return
"set_aside_conditions" in "spec"; it is kept as it is.
