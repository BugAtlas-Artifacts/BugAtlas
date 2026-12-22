Review a proposed revision of a bug detection spec. Accept it only if every change
expresses a reusable condition that would be right for code outside the listed
places. Reject local exceptions (a file, function, variable or constant that merely
identifies an observed place), stacked special cases, and changes that abandon or
blur the root cause. Names of operations, types and fields that define where the
class applies are fine. Answer with one ```json block:
{"verdict": "accept", "reason": "..."}   (or "reject")
