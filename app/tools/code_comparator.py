"""Tool 3: compare two versions of source code."""
from __future__ import annotations

import ast
import difflib
import hashlib
from typing import Any

from langchain_core.tools import tool


def code_hash(code: str) -> str:
    """Whitespace-insensitive hash, used to detect repeated candidates."""
    normalized = "\n".join(line.rstrip() for line in code.strip().splitlines())
    return hashlib.sha256(normalized.encode()).hexdigest()[:16]


def _function_sources(code: str) -> dict[str, str]:
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return {}
    return {
        n.name: ast.dump(n)
        for n in ast.walk(tree)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def compare_sources(original: str, modified: str) -> dict[str, Any]:
    old_lines, new_lines = original.splitlines(), modified.splitlines()
    diff = list(difflib.unified_diff(old_lines, new_lines, "original", "modified", lineterm=""))
    added = sum(1 for d in diff if d.startswith("+") and not d.startswith("+++"))
    removed = sum(1 for d in diff if d.startswith("-") and not d.startswith("---"))
    old_fns, new_fns = _function_sources(original), _function_sources(modified)
    return {
        "changed": code_hash(original) != code_hash(modified),
        "lines_added": added,
        "lines_removed": removed,
        "similarity": round(difflib.SequenceMatcher(None, original, modified).ratio(), 3),
        "functions_added": sorted(set(new_fns) - set(old_fns)),
        "functions_removed": sorted(set(old_fns) - set(new_fns)),
        "functions_modified": sorted(n for n in old_fns.keys() & new_fns.keys()
                                     if old_fns[n] != new_fns[n]),
        "diff": "\n".join(diff),
    }


@tool
def compare_code_versions(original: str, modified: str) -> dict:
    """Compare two source versions: changed flag, added/removed lines, similarity,
    added/removed/modified functions and a unified diff."""
    return compare_sources(original, modified)
