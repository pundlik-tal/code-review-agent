"""Parse the per-file `patch` text returned by the GitHub API (hunks only, no file headers)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


@dataclass(frozen=True)
class DiffLine:
    kind: str                 # "add" | "del" | "ctx"
    text: str
    old_no: int | None
    new_no: int | None


@dataclass
class Hunk:
    new_start: int
    new_count: int
    lines: list[DiffLine] = field(default_factory=list)

    @property
    def new_end(self) -> int:
        return self.new_start + max(self.new_count, 1) - 1


@dataclass
class ParsedPatch:
    hunks: list[Hunk]

    @property
    def added_lines(self) -> set[int]:
        return {l.new_no for h in self.hunks for l in h.lines if l.kind == "add" and l.new_no}

    @property
    def visible_lines(self) -> set[int]:
        """New-file line numbers shown in the diff (added + context): the lines GitHub accepts
        for inline review comments on the RIGHT side."""
        return {l.new_no for h in self.hunks for l in h.lines if l.new_no}

    def added_text(self) -> list[tuple[int, str]]:
        return [(l.new_no, l.text) for h in self.hunks for l in h.lines if l.kind == "add" and l.new_no]


def parse_patch(patch: str | None) -> ParsedPatch:
    hunks: list[Hunk] = []
    current: Hunk | None = None
    old_no = new_no = 0
    for raw in (patch or "").splitlines():
        m = _HUNK.match(raw)
        if m:
            old_no, new_no = int(m[1]), int(m[3])
            current = Hunk(new_start=new_no, new_count=int(m[4]) if m[4] is not None else 1)
            hunks.append(current)
            continue
        if current is None or raw.startswith("\\"):  # "\ No newline at end of file"
            continue
        tag, text = raw[:1], raw[1:]
        if tag == "+":
            current.lines.append(DiffLine("add", text, None, new_no)); new_no += 1
        elif tag == "-":
            current.lines.append(DiffLine("del", text, old_no, None)); old_no += 1
        else:  # context line (a blank context line may arrive as "" or " ")
            current.lines.append(DiffLine("ctx", text, old_no, new_no)); old_no += 1; new_no += 1
    return ParsedPatch(hunks)


def render_numbered(parsed: ParsedPatch) -> str:
    """Diff for the LLM with exact new-file line numbers, so it never has to count lines."""
    out: list[str] = []
    for h in parsed.hunks:
        out.append(f"@@ new lines {h.new_start}-{h.new_end} @@")
        for l in h.lines:
            if l.kind == "del":
                out.append(f"      - {l.text}")
            else:
                out.append(f"{l.new_no:>5} {'+' if l.kind == 'add' else ' '} {l.text}")
    return "\n".join(out)


def render_source(code: str) -> str:
    return "\n".join(f"{i:>5}  {line}" for i, line in enumerate(code.splitlines(), 1))
