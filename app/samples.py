"""Trusted sample inputs with trusted test cases (used by the CLI and the tests)."""
from __future__ import annotations

from typing import Any, NamedTuple


class Sample(NamedTuple):
    code: str
    function_name: str
    tests: list[dict[str, Any]]


AVERAGE = Sample(
    code='''def calculate_average(numbers):
    total = 0
    for n in numbers:
        total += n
    return total / len(numbers)
''',
    function_name="calculate_average",
    tests=[
        {"name": "normal list", "args": [[10, 20, 30]], "expect": {"returns": 20}},
        # Any deliberate handling is fine, but an unguarded ZeroDivisionError is not.
        {"name": "empty list", "args": [[]], "expect": {"not_raises": "ZeroDivisionError"}},
        {"name": "negative numbers", "args": [[-10, -20, -30]], "expect": {"returns": -20}},
        {"name": "single element", "args": [[10]], "expect": {"returns": 10}},
    ],
)

# Several genuine problems: eval on input (security), unguarded division, shared
# mutable default cache, and no input validation.
MULTI_ISSUE = Sample(
    code='''def summarize(values, cache={}):
    key = str(values)
    if key in cache:
        return cache[key]
    nums = [eval(v) if isinstance(v, str) else v for v in values]
    result = {"total": sum(nums), "mean": sum(nums) / len(nums), "max": max(nums)}
    cache[key] = result
    return result
''',
    function_name="summarize",
    tests=[
        {"name": "numbers", "args": [[1, 2, 3]], "expect": {"returns": {"total": 6, "mean": 2.0, "max": 3}}},
        {"name": "numeric strings", "args": [["1.5", "2.5"]],
         "expect": {"returns": {"total": 4.0, "mean": 2.0, "max": 2.5}}},
        {"name": "malicious string rejected", "args": [["__import__('os').getcwd()"]],
         "expect": {"raises": "ValueError"}},
        {"name": "empty list", "args": [[]], "expect": {"not_raises": "ZeroDivisionError"}},
    ],
)

SAMPLES = {"average": AVERAGE, "multi_issue": MULTI_ISSUE}
