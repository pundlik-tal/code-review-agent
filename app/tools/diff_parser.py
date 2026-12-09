"""Unified-diff parsing: which new-file lines can a PR review comment attach to?"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


@dataclass
class FileDiff:
    path: str
    status: str = "modified"                  # modified | added | deleted
    lines: list[tuple[str, int | None, str]] = field(default_factory=list)  # (kind, new_lineno, text)
    commentable: set[int] = field(default_factory=set)  # new-file line numbers inside a hunk
    binary: bool = False

    def annotated(self) -> str:
        """Diff text with new-file line numbers, so the model can cite exact lines."""
        out = []
        for kind, n, text in self.lines:
            if kind == "hunk":
                out.append(text)
            else:
                out.append(f"{n if n is not None else '':>5} {kind} {text}")
        return "\n".join(out)


def parse_diff(diff: str) -> list[FileDiff]:
    files: list[FileDiff] = []
    cur: FileDiff | None = None
    new_no = 0
    in_hunk = False
    for raw in diff.splitlines():
        if raw.startswith("diff --git "):
            m = re.match(r"diff --git a/(.+?) b/(.+)$", raw)
            cur = FileDiff(path=m.group(2) if m else raw[11:])
            files.append(cur)
            in_hunk = False
        elif cur is None:
            continue
        elif not in_hunk and raw.startswith("new file mode"):
            cur.status = "added"
        elif not in_hunk and raw.startswith("deleted file mode"):
            cur.status = "deleted"
        elif not in_hunk and raw.startswith("Binary files"):
            cur.binary = True
        elif not in_hunk and raw.startswith("+++ "):
            target = raw[4:].strip()
            if target != "/dev/null":
                cur.path = target[2:] if target.startswith("b/") else target
        elif raw.startswith("@@"):
            m = _HUNK.match(raw)
            if m:
                new_no = int(m.group(1))
                in_hunk = True
                cur.lines.append(("hunk", None, raw))
        elif in_hunk and raw.startswith("+"):
            cur.lines.append(("+", new_no, raw[1:]))
            cur.commentable.add(new_no)
            new_no += 1
        elif in_hunk and raw.startswith("-"):
            cur.lines.append(("-", None, raw[1:]))
        elif in_hunk and raw.startswith(" "):
            cur.lines.append((" ", new_no, raw[1:]))
            cur.commentable.add(new_no)
            new_no += 1
        # "\ No newline at end of file" and anything else is ignored
    return files


def render_chunks(files: list[FileDiff], budget_chars: int = 40_000,
                  max_chunks: int = 8) -> tuple[list[str], list[str]]:
    """Annotated diff split into batches of whole files, each within the budget.

    Returns (chunks, skipped paths). Skipped: binary/deleted files, a single file larger
    than the budget, and files beyond `max_chunks` batches.
    """
    chunks: list[tuple[str, list[str]]] = []  # (text, paths)
    skipped: list[str] = []
    texts: list[str] = []
    paths: list[str] = []
    used = 0
    for f in files:
        if f.binary or f.status == "deleted" or not f.commentable:
            skipped.append(f.path)
            continue
        block = f"### FILE: {f.path} ({f.status})\n{f.annotated()}\n"
        if len(block) > budget_chars:
            skipped.append(f.path)
            continue
        if texts and used + len(block) > budget_chars:
            chunks.append(("\n".join(texts), paths))
            texts, paths, used = [], [], 0
        texts.append(block)
        paths.append(f.path)
        used += len(block)
    if texts:
        chunks.append(("\n".join(texts), paths))
    for _, dropped in chunks[max_chunks:]:
        skipped += dropped
    return [text for text, _ in chunks[:max_chunks]], skipped
