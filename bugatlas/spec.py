"""The specification format: regexes that select code (R) and conditions a reviewer checks (Phi)."""

from __future__ import annotations

import re

from .snapshots import read_source

TEXT = ("name", "scope", "description", "root_cause")
LISTS = ("syntactic_specification", "semantic_specification")
FIELDS = (*TEXT, "syntactic_specification", "wide_syntactic_specification", "semantic_specification", "evidence")


def fields(spec):
    """The parts a model writes."""
    return {k: spec.get(k) for k in FIELDS}


def form_problems(spec):
    """Reasons why a specification cannot be used at all."""
    if not isinstance(spec, dict):
        return ["the spec is not an object"]
    problems = [f"missing {k}" for k in TEXT if not isinstance(spec.get(k), str) or not spec[k].strip()]
    for key in (*LISTS, "wide_syntactic_specification"):
        values = spec.get(key) if key in LISTS else spec.get(key) or []
        if not isinstance(values, list) or (key in LISTS and not values) or any(
                not isinstance(v, str) or not v.strip() for v in values):
            problems.append(f"empty or malformed {key}")
        elif key != "semantic_specification":
            for pattern in values:
                try:
                    if re.compile(pattern).search(""):
                        problems.append(f"regex matches the empty string: {pattern}")
                except re.error as exc:
                    problems.append(f"invalid regex {pattern}: {exc}")
    return problems


def squash(text):
    return re.sub(r"\s+", " ", text or "").strip()


def quote_found(tree, record):
    """Whether the quote occurs verbatim (up to whitespace) in the file it cites."""
    try:
        quote = squash(record["quote"])
        return len(quote) >= 8 and quote in squash(read_source(tree, record["path"]))
    except (KeyError, TypeError, ValueError, OSError):
        return False


def word_in(name, text):
    return re.search(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", text or "") is not None
