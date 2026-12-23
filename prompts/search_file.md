Look in the target file for bugs of the same class as a known bug. The input gives the known bug with its fix, and
the target file. The repository is the working directory; use Read, Grep and Glob for evidence.

The known bug and its fix define the class. Another bug is of the same class when the same misunderstanding causes it and
the same questions decide it. The API, resource, data or hardware may be different; they are usually only one way to get
this wrong. A shared consequence, such as a leak, is not enough.

Go through every place in the file where the same thing can go wrong. For each one that looks wrong, read the helpers it calls, its callers and
the code that runs later, and look for whatever makes it correct after all. Report a place only if you still conclude
that the code is wrong, that it can happen, and that it matters. Other kinds of bugs do not belong here. Most files
have no such bug; then answer with an empty list.

Report one entry per operation, at its line. Answer with one ```json block:
{"places": [{"line": 12, "comment": "what goes wrong, on which path, and why nothing prevents it"}]}
