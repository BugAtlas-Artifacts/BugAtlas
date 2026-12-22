"""C source analysis with tree-sitter (no preprocessing): functions, identifiers and the code a fix changes.

    python3 -m bugatlas.csource ROOT SCAN_DIR OUT.json     writes the entity names declared under SCAN_DIR and include/
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import tree_sitter_c
from tree_sitter import Language, Parser

from .patches import Incomplete
from .snapshots import read_source

ROOT = Path(__file__).resolve().parents[1]
C = Language(tree_sitter_c.language())
WRAPPERS = ("pointer_declarator", "parenthesized_declarator", "attributed_declarator")
NEARBY = 15  # lines around a change outside any top-level block


def parse(source):
    return Parser(C).parse(source).root_node


def text_of(source, node):
    return source[node.start_byte:node.end_byte].decode(errors="replace")


def walk(node):
    stack = [node]
    while stack:
        n = stack.pop()
        yield n
        stack.extend(reversed(n.children))


def inner_declarator(node):
    return node.child_by_field_name("declarator") or (node.named_children[0] if node.named_children else None)


def function_name(node):
    """The name node of a function definition or prototype, or None."""
    d = node.child_by_field_name("declarator")
    if d is not None and d.type == "init_declarator":
        d = d.child_by_field_name("declarator")
    while d is not None and d.type in WRAPPERS:
        d = inner_declarator(d)
    if d is not None and d.type == "function_declarator":
        name = d.child_by_field_name("declarator")
        if name is not None and name.type == "identifier":
            return name
    return None


# ---- identifiers ---------------------------------------------------------------------------------------------------

def declared_names(source):
    """Functions, macros, structs, unions, typedefs and enum constants declared in one file."""
    names = set()
    for n in walk(parse(source)):
        t = n.type
        if t in ("function_definition", "declaration"):
            name = function_name(n)
            if name is not None:
                names.add(text_of(source, name))
        elif t in ("preproc_def", "preproc_function_def"):
            if n.child_by_field_name("name") is not None:
                names.add(text_of(source, n.child_by_field_name("name")))
        elif t == "enum_specifier" and n.child_by_field_name("body") is not None:
            names.update(text_of(source, c.child_by_field_name("name"))
                         for c in n.child_by_field_name("body").named_children
                         if c.type == "enumerator" and c.child_by_field_name("name") is not None)
        elif t in ("struct_specifier", "union_specifier"):
            if n.child_by_field_name("body") is not None and n.child_by_field_name("name") is not None:
                names.add(text_of(source, n.child_by_field_name("name")))
        elif t == "type_definition":
            for d in n.children_by_field_name("declarator"):
                names.update(text_of(source, x) for x in [x for x in walk(d) if x.type == "type_identifier"][:1])
    return names


def build_names(root, scan_dir):
    root, names = Path(root), set()
    for base, extensions in ((root / scan_dir, (".c", ".h")), (root / "include", (".h",))):
        for directory, _, files in os.walk(base):
            for f in files:
                if f.endswith(extensions):
                    try:
                        names |= declared_names((Path(directory) / f).read_bytes())
                    except (OSError, RecursionError):
                        continue
    return sorted(names)


def known_identifiers(tree, scan_dir, seed_path, cache_dir):
    """Every name declared under scan_dir or include/, and every identifier used in the seed file. The declared
    names are collected in a separate process (parsing a large subsystem takes much memory) and cached on disk."""
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    target = cache_dir / (hashlib.sha256(f"{tree.key}:{scan_dir}".encode()).hexdigest()[:16] + ".json")
    if not target.exists():
        partial = target.with_suffix(f".{os.getpid()}.tmp")
        done = subprocess.run([sys.executable, "-m", "bugatlas.csource", str(tree.path), scan_dir, str(partial)],
                              cwd=ROOT, capture_output=True, text=True, timeout=3600)
        if done.returncode:
            raise Incomplete(f"collecting the declared names failed: {done.stderr.strip()[-300:]}")
        partial.replace(target)
    source = (Path(tree.path) / seed_path).read_bytes()
    used = {text_of(source, n) for n in walk(parse(source))
            if n.type in ("identifier", "field_identifier", "type_identifier", "statement_identifier")}
    return set(json.loads(target.read_text())) | used


# ---- functions -----------------------------------------------------------------------------------------------------

def file_functions(tree, path):
    """[(name, first line, last line)] of the function definitions in one file; definitions of one name together."""
    source, found = (Path(tree.path) / path).read_bytes(), {}
    for n in walk(parse(source)):
        name = function_name(n) if n.type == "function_definition" else None
        if name is not None:
            text = text_of(source, name)
            found.setdefault(text, []).append((text, n.start_point[0] + 1, n.end_point[0] + 1))
    return [d for group in found.values() for d in group]


def functions_at(tree, path, ranges):
    """The function definitions that overlap the line ranges; (None, low, high) for a range without one."""
    defs, out = file_functions(tree, path), []
    for low, high in ranges:
        hit = [d for d in defs if d[1] <= high and d[2] >= low]
        out.extend(d for d in hit if d not in out)
        if not hit:
            out.append((None, low, high))
    return out


def code_of(tree, path, functions, limit=30000):
    """The numbered source lines of the functions."""
    lines = read_source(tree, path).splitlines()
    text = "\n\n".join("\n".join(f"{i:5d}| {lines[i - 1]}" for i in range(low, min(high, len(lines)) + 1))
                       for _, low, high in functions)
    return text if len(text) <= limit else text[:limit] + "\n... [rest omitted] ..."


# ---- the code a fix changes ----------------------------------------------------------------------------------------

def block_range(text, lines, path):
    """The enclosing top-level C block of the lines, or nearby lines when there is none."""
    source = text.splitlines()
    if not source:
        raise ValueError(f"empty file: {path}")
    first, last = (min(max(1, n), len(source)) for n in lines)
    if Path(path).suffix in (".c", ".h"):
        opened = next((i for i in range(first, 0, -1) if source[i - 1].startswith("{")), None)
        before = next((i for i in range(first - 1, 0, -1) if source[i - 1].startswith("}")), 0)
        after = next((i for i in range(last, len(source) + 1) if source[i - 1].startswith("}")), None)
        if opened and after and opened > before:
            start = opened  # include the signature above the opening brace
            while start - 1 > before and source[start - 2].strip():
                start -= 1
            return [min(start, first), after]
    return [max(1, first - NEARBY), min(len(source), last + NEARBY)]


def changed_ranges(before, after, path):
    """Line ranges, before and after the fix, of every top-level block of the file that the fix changes."""
    a, b = read_source(before, path), read_source(after, path)
    ranges = {"before": [], "after": []}
    matcher = difflib.SequenceMatcher(None, a.splitlines(), b.splitlines(), autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        for side, text, low, high in (("before", a, i1, i2), ("after", b, j1, j2)):
            lines = [low + 1, high] if high > low else [max(1, low), low + 1]  # an insertion: the neighboring lines
            block = block_range(text, lines, path)
            if block not in ranges[side]:
                ranges[side].append(block)
    return ranges


if __name__ == "__main__":
    Path(sys.argv[3]).write_text(json.dumps(build_names(sys.argv[1], sys.argv[2])))
