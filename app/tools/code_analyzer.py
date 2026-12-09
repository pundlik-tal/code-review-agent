"""Tool 1: deterministic AST analysis (no LLM involved)."""
from __future__ import annotations

import ast
from typing import Any

from langchain_core.tools import tool

# Calls that are treated as critical security signals when present in code.
DANGEROUS_CALLS = {
    "eval", "exec", "compile", "__import__",
    "os.system", "os.popen", "subprocess.run", "subprocess.call",
    "subprocess.Popen", "subprocess.check_output", "subprocess.check_call",
    "pickle.load", "pickle.loads", "marshal.loads",
}

_BRANCH_NODES = (ast.If, ast.For, ast.While, ast.Try, ast.ExceptHandler,
                 ast.BoolOp, ast.IfExp, ast.comprehension, ast.With)


def _dotted_name(node: ast.AST) -> str:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


def _function_info(node: ast.FunctionDef | ast.AsyncFunctionDef) -> dict[str, Any]:
    args = node.args
    all_args = [*args.posonlyargs, *args.args, *args.kwonlyargs]
    defaults = [*args.defaults, *[d for d in args.kw_defaults if d is not None]]
    return {
        "name": node.name,
        "lineno": node.lineno,
        "args": [a.arg for a in all_args],
        "is_async": isinstance(node, ast.AsyncFunctionDef),
        "has_docstring": ast.get_docstring(node) is not None,
        "has_type_hints": node.returns is not None or any(a.annotation for a in all_args),
        "mutable_default_args": any(isinstance(d, (ast.List, ast.Dict, ast.Set)) for d in defaults),
        "branches": sum(isinstance(n, _BRANCH_NODES) for n in ast.walk(node)),
    }


def analyze_source(code: str) -> dict[str, Any]:
    """Plain-function implementation; the LangChain tool below wraps it."""
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return {
            "syntax_ok": False,
            "syntax_error": {
                "message": exc.msg, "lineno": exc.lineno, "offset": exc.offset,
                "text": (exc.text or "").rstrip("\n"),
            },
            "functions": [], "classes": [], "imports": [], "security_flags": [],
            "line_count": len(code.splitlines()),
        }

    functions, classes, imports, flags = [], [], [], []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            functions.append(_function_info(node))
        elif isinstance(node, ast.ClassDef):
            classes.append({
                "name": node.name, "lineno": node.lineno,
                "bases": [_dotted_name(b) for b in node.bases],
                "methods": [n.name for n in node.body
                            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))],
            })
        elif isinstance(node, ast.Import):
            imports.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imports.append(node.module or "." * node.level)
        elif isinstance(node, ast.Call):
            name = _dotted_name(node.func)
            if name in DANGEROUS_CALLS:
                flags.append({
                    "id": f"AST-{name}",
                    "call": name, "lineno": node.lineno, "severity": "critical",
                })
    functions.sort(key=lambda f: f["lineno"])
    return {
        "syntax_ok": True,
        "syntax_error": None,
        "functions": functions,
        "classes": sorted(classes, key=lambda c: c["lineno"]),
        "imports": sorted(set(imports)),
        "security_flags": sorted(flags, key=lambda f: f["lineno"]),
        "line_count": len(code.splitlines()),
    }


@tool
def analyze_python_code(code: str) -> dict:
    """Parse Python source with the `ast` module. Returns syntax status, functions,
    classes, imports and deterministic security flags (eval/exec/os.system/...)."""
    return analyze_source(code)
