"""Tool 2: syntax validation plus controlled test execution.

Candidate code is never executed in the main process. It runs in a separate
`python -I` child with a scrubbed environment, an empty temp working directory,
restricted builtins, an import allow-list and a hard wall-clock timeout (plus
rlimits on POSIX). This is *defence in depth for trusted demo code*, NOT a
security sandbox: use containers/VMs for genuinely untrusted input.
"""
from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

from langchain_core.tools import tool

RUNNER = Path(__file__).with_name("_sandbox_runner.py")
SANDBOX_NOTE = "restricted subprocess (defence in depth, not a security boundary)"
MAX_OUTPUT = 100_000


def _result(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "syntax_ok": True, "syntax_error": None, "load_error": None,
        "timed_out": False, "error": None,
        "tests_total": 0, "tests_passed": 0, "tests_failed": 0, "cases": [],
        "mandatory_passed": False, "verified": False,
        "duration_ms": 0, "sandbox": SANDBOX_NOTE,
    }
    base.update(overrides)
    return base


def _finish(res: dict[str, Any], started: float) -> dict[str, Any]:
    res["tests_total"] = len(res["cases"])
    res["tests_passed"] = sum(c["passed"] for c in res["cases"])
    res["tests_failed"] = res["tests_total"] - res["tests_passed"]
    res["mandatory_passed"] = (
        res["syntax_ok"] and not res["timed_out"] and not res["error"]
        and not res["load_error"] and res["tests_failed"] == 0
    )
    # "verified" needs at least one trusted test; syntax alone verifies nothing.
    res["verified"] = res["mandatory_passed"] and res["tests_total"] > 0
    res["duration_ms"] = int((time.perf_counter() - started) * 1000)
    return res


def _failed_cases(tests: list[dict], detail: str) -> list[dict]:
    return [{"name": t.get("name", "case"), "passed": False, "detail": detail} for t in tests]


def check_source(
    code: str, function_name: Optional[str], tests: list[dict], timeout_s: float = 5.0
) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        ast.parse(code)
    except SyntaxError as exc:
        return _finish(_result(
            syntax_ok=False,
            syntax_error=f"{exc.msg} (line {exc.lineno})",
            cases=_failed_cases(tests, "syntax error"),
        ), started)

    try:
        payload = json.dumps({
            "code": code, "function_name": function_name, "tests": tests, "timeout_s": timeout_s,
        })
    except (TypeError, ValueError) as exc:
        return _finish(_result(
            error=f"test cases are not JSON-serializable: {exc}",
            cases=_failed_cases(tests, "invalid test definition"),
        ), started)
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "SYSTEMDRIVE") if k in os.environ}
    with tempfile.TemporaryDirectory(prefix="cra-sandbox-") as workdir:
        try:
            proc = subprocess.run(
                [sys.executable, "-I", str(RUNNER)],
                input=payload, capture_output=True, text=True,
                timeout=timeout_s, cwd=workdir, env=env,
            )
        except subprocess.TimeoutExpired:
            return _finish(_result(
                timed_out=True, error=f"execution exceeded {timeout_s}s timeout",
                cases=_failed_cases(tests, "timed out"),
            ), started)

    try:
        out = json.loads(proc.stdout[:MAX_OUTPUT])
    except json.JSONDecodeError:
        stderr = proc.stderr[-500:].strip()
        return _finish(_result(
            error=f"runner exited with code {proc.returncode} and no valid result: {stderr}",
            cases=_failed_cases(tests, "runner failure"),
        ), started)

    cases = out["cases"]
    if out["load_error"]:
        cases = _failed_cases(tests, f"module failed to load: {out['load_error']}")
    return _finish(_result(load_error=out["load_error"], cases=cases), started)


@tool
def run_code_checks(
    code: str,
    function_name: Optional[str] = None,
    tests: Optional[list[dict]] = None,
    timeout_s: float = 5.0,
) -> dict:
    """Validate syntax and run trusted test cases against `function_name` in a restricted
    child process with a timeout. Each test: {"name", "args", "kwargs", "expect"} where
    expect is {"returns": v} | {"raises": "ValueError"} | {"not_raises": "ZeroDivisionError"}."""
    return check_source(code, function_name, tests or [], timeout_s)
