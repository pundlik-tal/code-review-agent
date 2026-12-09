"""Child-process runner for candidate code. Started as `python -I _sandbox_runner.py`.

Reads one JSON payload on stdin: {"code", "function_name", "tests"}; writes one
JSON result on stdout. NOT a security boundary: it is defence-in-depth for
trusted demo code (restricted builtins, import allow-list, resource limits on
POSIX). Do not rely on it to contain hostile code.
"""
import builtins
import io
import json
import math
import sys

ALLOWED_MODULES = {
    "math", "json", "re", "collections", "itertools", "functools", "typing",
    "decimal", "fractions", "statistics", "dataclasses", "datetime", "string",
    "operator", "copy", "heapq", "bisect", "random", "enum", "abc", "numbers",
    "textwrap", "__future__",
}
BLOCKED_BUILTINS = {"open", "exec", "compile", "input", "breakpoint", "help", "exit", "quit"}
MAX_DETAIL = 300


def apply_resource_limits(timeout_s: float) -> None:
    try:
        import resource  # POSIX only
    except ImportError:
        return
    gib = 1024 ** 3
    resource.setrlimit(resource.RLIMIT_AS, (gib, gib))
    resource.setrlimit(resource.RLIMIT_CPU, (int(timeout_s) + 1, int(timeout_s) + 1))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))  # no file writes


def build_namespace() -> dict:
    real_import = builtins.__import__

    def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
        if level != 0 or name.split(".")[0] not in ALLOWED_MODULES:
            raise ImportError(f"import of '{name}' is blocked by the sandbox")
        return real_import(name, globals, locals, fromlist, level)

    safe = {k: v for k, v in vars(builtins).items() if k not in BLOCKED_BUILTINS}
    safe["__import__"] = guarded_import
    return {"__builtins__": safe, "__name__": "candidate"}


def values_equal(actual, expected) -> bool:
    if isinstance(actual, float) or isinstance(expected, float):
        try:
            return math.isclose(actual, expected, rel_tol=1e-9, abs_tol=1e-9)
        except TypeError:
            return False
    if isinstance(actual, (list, tuple)) and isinstance(expected, (list, tuple)):
        return len(actual) == len(expected) and all(map(values_equal, actual, expected))
    if isinstance(actual, dict) and isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(
            values_equal(actual[k], expected[k]) for k in expected
        )
    return actual == expected


def run_case(fn, case: dict) -> dict:
    name = case.get("name", "case")
    expect = case.get("expect", {})
    try:
        actual = fn(*case.get("args", []), **case.get("kwargs", {}))
    except BaseException as exc:  # noqa: BLE001 - candidate code may raise anything
        kind = type(exc).__name__
        if "raises" in expect:
            ok = kind == expect["raises"]
            return {"name": name, "passed": ok, "detail": f"raised {kind}: {exc}"[:MAX_DETAIL]}
        if "not_raises" in expect:
            ok = kind != expect["not_raises"]
            return {"name": name, "passed": ok, "detail": f"raised {kind}: {exc}"[:MAX_DETAIL]}
        return {"name": name, "passed": False, "detail": f"unexpected {kind}: {exc}"[:MAX_DETAIL]}
    if "returns" in expect:
        ok = values_equal(actual, expect["returns"])
        return {"name": name, "passed": ok,
                "detail": f"returned {actual!r}, expected {expect['returns']!r}"[:MAX_DETAIL]}
    if "raises" in expect:
        return {"name": name, "passed": False,
                "detail": f"returned {actual!r}, expected {expect['raises']}"[:MAX_DETAIL]}
    return {"name": name, "passed": True, "detail": f"returned {actual!r}"[:MAX_DETAIL]}


def main() -> None:
    payload = json.loads(sys.stdin.read())
    apply_resource_limits(float(payload.get("timeout_s", 5)))
    real_stdout = sys.stdout
    sys.stdout = io.StringIO()  # swallow prints from candidate code
    result = {"load_error": None, "cases": []}
    try:
        namespace = build_namespace()
        try:
            exec(compile(payload["code"], "<candidate>", "exec"), namespace)
        except BaseException as exc:  # noqa: BLE001
            result["load_error"] = f"{type(exc).__name__}: {exc}"[:MAX_DETAIL]
        else:
            fn = namespace.get(payload.get("function_name") or "")
            for case in payload.get("tests", []):
                if not callable(fn):
                    result["cases"].append({
                        "name": case.get("name", "case"), "passed": False,
                        "detail": f"function '{payload.get('function_name')}' not found"})
                else:
                    result["cases"].append(run_case(fn, case))
    finally:
        sys.stdout = real_stdout
    sys.stdout.write(json.dumps(result))


if __name__ == "__main__":
    main()
