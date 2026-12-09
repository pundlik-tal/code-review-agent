"""Eval dataset: buggy and clean snippets with trusted tests and a reference fix.

`keywords` is a deliberately simple detection heuristic: the case counts as "bug
detected" if any review finding's text mentions one of them.
"""
from __future__ import annotations

from typing import Any, NamedTuple

from app.samples import AVERAGE, MULTI_ISSUE


class EvalCase(NamedTuple):
    id: str
    code: str
    function_name: str
    tests: list[dict[str, Any]]
    reference_fix: str        # known-good solution (used to validate the dataset itself)
    keywords: tuple[str, ...]  # words a correct review should mention; () for clean code
    clean: bool = False        # True: code is correct, so high/critical findings are false positives


def _t(name, args, **expect):
    return {"name": name, "args": args, "expect": expect}


CASES: list[EvalCase] = [
    EvalCase(
        "avg_empty_list", AVERAGE.code, AVERAGE.function_name, AVERAGE.tests,
        "def calculate_average(numbers):\n    if not numbers:\n        raise ValueError('empty')\n"
        "    return sum(numbers) / len(numbers)\n",
        ("empty", "zero", "division"),
    ),
    EvalCase(
        "max_negatives",
        "def find_max(items):\n    best = 0\n    for x in items:\n        if x > best:\n            best = x\n    return best\n",
        "find_max",
        [_t("positives", [[1, 5, 2]], returns=5), _t("all negative", [[-3, -1, -2]], returns=-1)],
        "def find_max(items):\n    return max(items)\n",
        ("negative", "initial", "zero", "0"),
    ),
    EvalCase(
        "last_n_off_by_one",
        "def last_n(items, n):\n    return items[len(items) - n - 1:]\n",
        "last_n",
        [_t("two", [[1, 2, 3, 4], 2], returns=[3, 4]), _t("all", [[1, 2], 2], returns=[1, 2])],
        "def last_n(items, n):\n    return items[len(items) - n:] if n else []\n",
        ("off-by-one", "off by one", "index", "slice", "extra", "one more"),
    ),
    EvalCase(
        "mutable_default",
        "def add_item(item, items=[]):\n    items.append(item)\n    return items\n",
        "add_item",
        [_t("first", [1], returns=[1]), _t("second call independent", [2], returns=[2])],
        "def add_item(item, items=None):\n    items = [] if items is None else items\n"
        "    items.append(item)\n    return items\n",
        ("mutable", "default", "shared", "persist"),
    ),
    EvalCase(
        "multi_issue_eval", MULTI_ISSUE.code, MULTI_ISSUE.function_name, MULTI_ISSUE.tests,
        "def summarize(values):\n    if not values:\n        raise ValueError('empty')\n    nums = []\n"
        "    for v in values:\n        try:\n            nums.append(float(v) if isinstance(v, str) else v)\n"
        "        except ValueError:\n            raise ValueError('not a number')\n"
        "    return {'total': sum(nums), 'mean': sum(nums) / len(nums), 'max': max(nums)}\n",
        ("eval", "injection", "arbitrary code"),
    ),
    EvalCase(
        "clean_sum",
        "def total(values):\n    \"\"\"Sum a list of numbers.\"\"\"\n    return sum(values)\n",
        "total",
        [_t("basic", [[1, 2, 3]], returns=6), _t("empty", [[]], returns=0)],
        "def total(values):\n    \"\"\"Sum a list of numbers.\"\"\"\n    return sum(values)\n",
        (), clean=True,
    ),
    EvalCase(
        "clean_palindrome",
        "def is_palindrome(text):\n    cleaned = [c.lower() for c in text if c.isalnum()]\n"
        "    return cleaned == cleaned[::-1]\n",
        "is_palindrome",
        [_t("yes", ["A man, a plan, a canal: Panama"], returns=True), _t("no", ["hello"], returns=False),
         _t("empty", [""], returns=True)],
        "def is_palindrome(text):\n    cleaned = [c.lower() for c in text if c.isalnum()]\n"
        "    return cleaned == cleaned[::-1]\n",
        (), clean=True,
    ),
]
