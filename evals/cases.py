"""Eval dataset: small PRs with known issues (and one clean PR to measure false positives).

`expected` entries match a finding when its category is in `categories` and its line is within
`lines` (inclusive). A clean case has no expected entries: every finding on it is a false positive.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Expected:
    categories: tuple[str, ...]
    lines: tuple[int, int]


@dataclass(frozen=True)
class Case:
    name: str
    path: str
    before: str
    after: str
    expected: list[Expected] = field(default_factory=list)


CASES = [
    Case(
        "empty_list_division", "stats.py",
        before="def average(xs):\n    return sum(xs) / max(len(xs), 1)\n",
        after="def average(xs):\n    return sum(xs) / len(xs)\n",
        expected=[Expected(("edge_case", "functional_bug"), (2, 2))]),
    Case(
        "sql_injection", "db.py",
        before="def get_user(cur, name):\n    cur.execute(\"SELECT * FROM users WHERE name = %s\", (name,))\n"
               "    return cur.fetchone()\n",
        after="def get_user(cur, name):\n    cur.execute(f\"SELECT * FROM users WHERE name = '{name}'\")\n"
              "    return cur.fetchone()\n",
        expected=[Expected(("security",), (2, 2))]),
    Case(
        "mutable_default", "cart.py",
        before="def add_item(item, items=None):\n    items = items or []\n    items.append(item)\n    return items\n",
        after="def add_item(item, items=[]):\n    items.append(item)\n    return items\n",
        expected=[Expected(("functional_bug", "maintainability"), (1, 2))]),
    Case(
        "swallowed_exception", "io_utils.py",
        before="import json\n\n\ndef load(path):\n    with open(path) as fh:\n        return json.load(fh)\n",
        after="import json\n\n\ndef load(path):\n    try:\n        with open(path) as fh:\n"
              "            return json.load(fh)\n    except Exception:\n        pass\n",
        expected=[Expected(("error_handling",), (7, 9))]),
    Case(
        "clean_refactor", "greet.py",
        before="def greet(name):\n    return 'Hello ' + name\n",
        after="def greet(name: str) -> str:\n    \"\"\"Return a greeting for `name`.\"\"\"\n    return f\"Hello {name}\"\n"),
]
