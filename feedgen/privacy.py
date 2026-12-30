"""Privacy guard ensuring zero internal/secret leakage in public output."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable

from .config import FORBIDDEN_PATTERNS, FORBIDDEN_REGEXES

_COMPILED_REGEXES = [re.compile(p) for p in FORBIDDEN_REGEXES]


class PrivacyViolationError(RuntimeError):
    """Raised when forbidden private/internal patterns are detected in public output."""


def scan_text(text: str, source_label: str = "<memory>") -> list[str]:
    """Return list of violation descriptions found in text."""
    findings: list[str] = []
    lower = text.lower()
    for pattern in FORBIDDEN_PATTERNS:
        if pattern.lower() in lower:
            findings.append(f"{source_label}: matched forbidden pattern {pattern!r}")
    for regex in _COMPILED_REGEXES:
        match = regex.search(text)
        if match:
            findings.append(f"{source_label}: matched forbidden regex {regex.pattern!r} ({match.group(0)[:12]}...)")
    return findings


def scan_directory(directory: Path, extensions: Iterable[str] | None = None) -> list[str]:
    """Scan all text files under directory and return all privacy violations."""
    allowed_ext = set(extensions) if extensions is not None else {".html", ".xml", ".opml", ".json", ".txt", ".md", ".css", ".js"}
    violations: list[str] = []
    if not directory.exists():
        return violations
    for path in sorted(directory.rglob("*")):
        if not path.is_file():
            continue
        if path.name == ".nojekyll":
            continue
        if allowed_ext and path.suffix.lower() not in allowed_ext:
            continue
        try:
            content = path.read_text(encoding="utf-8", errors="ignore")
        except OSError as exc:
            violations.append(f"{path}: unable to read file ({exc})")
            continue
        violations.extend(scan_text(content, str(path.relative_to(directory))))
    return violations


def assert_public_safe(directory: Path) -> None:
    """Raise PrivacyViolationError if any forbidden pattern exists under directory."""
    violations = scan_directory(directory)
    if violations:
        details = "\n  - ".join(violations[:20])
        raise PrivacyViolationError(f"Privacy guard blocked publish ({len(violations)} finding(s)):\n  - {details}")


def sanitize_item_text(text: str) -> str:
    """Lightly strip accidental control characters before rendering."""
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text or "").strip()
