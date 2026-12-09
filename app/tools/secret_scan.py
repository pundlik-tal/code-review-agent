"""Deterministic secret detection on added lines (language-agnostic, no LLM)."""
from __future__ import annotations

import re

from app.schemas.pr_review import PRFinding

_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("AWS access key id", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b|\bgithub_pat_[A-Za-z0-9_]{50,}\b")),
    ("private key block", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----")),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b")),
    ("API key-like secret", re.compile(
        r"""(?i)\b(?:api[_-]?key|secret|token|passwd|password)\b\s*[:=]\s*["'][A-Za-z0-9_\-/+=]{16,}["']""")),
]


def scan_added_lines(path: str, added: list[tuple[int, str]]) -> list[PRFinding]:
    findings: list[PRFinding] = []
    for line_no, text in added:
        for label, pattern in _PATTERNS:
            if pattern.search(text):
                findings.append(PRFinding(
                    file=path, line=line_no, severity="critical", category="security",
                    title=f"Possible hard-coded secret ({label})",
                    description=f"The added code appears to contain a {label}. Committed secrets stay "
                                "in git history and must be treated as compromised.",
                    suggested_fix="Remove the value, rotate the credential, and load it from the "
                                  "environment or a secrets manager.",
                    confidence=0.9))
                break
    return findings


def redact(text: str) -> str:
    """Best-effort removal of secrets from code before it is sent to the LLM."""
    for label, pattern in _PATTERNS:
        if label == "private key block" and pattern.search(text):
            return "[REDACTED: contains a private key]"  # the pattern matches only the header line
        text = pattern.sub("[REDACTED]", text)
    return text
