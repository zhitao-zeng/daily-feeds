"""Persistent deduplication and rolling 60-day item archive."""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .config import ITEMS_PATH, MAX_ARCHIVE_DAYS, META_PATH, SEEN_PATH, STATE_DIR

_DROP_QUERY_PREFIXES = ("utm_", "ref", "fbclid", "gclid", "mc_", "spm")


def normalize_url(url: str) -> str:
    """Canonicalize URL for reliable deduplication."""
    raw = (url or "").strip()
    if not raw:
        return ""
    parts = urlsplit(raw)
    query_pairs = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if not any(k.lower().startswith(p) for p in _DROP_QUERY_PREFIXES)
    ]
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, urlencode(sorted(query_pairs)), ""))


def item_fingerprint(url: str, title: str = "", extra_key: str = "") -> str:
    """Deterministic SHA-256 fingerprint for deduplication."""
    basis = extra_key.strip() if extra_key else normalize_url(url)
    if not basis:
        basis = re.sub(r"\s+", " ", (title or "").strip().lower())
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:24]


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


class FeedState:
    def __init__(
        self,
        state_dir: Path = STATE_DIR,
        seen_path: Path | None = None,
        items_path: Path | None = None,
        meta_path: Path | None = None,
    ) -> None:
        self.state_dir = state_dir
        self.seen_path = seen_path or (state_dir / SEEN_PATH.name)
        self.items_path = items_path or (state_dir / ITEMS_PATH.name)
        self.meta_path = meta_path or (state_dir / META_PATH.name)
        self.seen: dict[str, str] = {}
        self.items: list[dict[str, Any]] = []
        self.meta: dict[str, Any] = {"issue_number": 0, "last_issue_date": "", "last_run_at": ""}
        self.load()

    def load(self) -> None:
        if self.seen_path.exists():
            data = json.loads(self.seen_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self.seen = data
        if self.items_path.exists():
            data = json.loads(self.items_path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                self.items = data
        if self.meta_path.exists():
            data = json.loads(self.meta_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self.meta.update(data)

    def is_seen(self, fp: str) -> bool:
        return fp in self.seen

    def mark_seen(self, fp: str, now_iso: str) -> None:
        self.seen[fp] = now_iso

    def add_items(self, new_items: list[dict[str, Any]], now: datetime) -> int:
        """Append non-duplicate items and return count actually added."""
        now_iso = now.astimezone(timezone.utc).isoformat()
        existing_ids = {it.get("id") for it in self.items}
        added = 0
        for item in new_items:
            fp = item["id"]
            if fp in existing_ids or fp in self.seen:
                continue
            self.items.append(item)
            self.seen[fp] = now_iso
            existing_ids.add(fp)
            added += 1
        self.prune(now)
        return added

    def prune(self, now: datetime) -> None:
        cutoff = now.astimezone(timezone.utc) - timedelta(days=MAX_ARCHIVE_DAYS)
        kept: list[dict[str, Any]] = []
        for it in self.items:
            anchor = it.get("curated_at") or it.get("published_at") or ""
            try:
                dt = datetime.fromisoformat(anchor.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                if dt >= cutoff:
                    kept.append(it)
            except Exception:
                kept.append(it)
        kept.sort(key=lambda x: x.get("published_at", ""), reverse=True)
        self.items = kept

        # Keep seen table bounded (180 days)
        seen_cutoff = now.astimezone(timezone.utc) - timedelta(days=180)
        new_seen: dict[str, str] = {}
        for k, v in self.seen.items():
            try:
                dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                if dt >= seen_cutoff:
                    new_seen[k] = v
            except Exception:
                new_seen[k] = str(v)
        self.seen = new_seen

    def next_issue_label(self, today_str: str) -> tuple[int, str]:
        if self.meta.get("last_issue_date") == today_str and self.meta.get("issue_number", 0) > 0:
            num = int(self.meta["issue_number"])
        else:
            num = int(self.meta.get("issue_number", 0)) + 1
        return num, f"#{num:03d}"

    def record_run(self, issue_num: int, today_str: str, now: datetime) -> None:
        self.meta["issue_number"] = issue_num
        self.meta["last_issue_date"] = today_str
        self.meta["last_run_at"] = now.isoformat()

    def save(self) -> None:
        _atomic_write_json(self.seen_path, self.seen)
        _atomic_write_json(self.items_path, self.items)
        _atomic_write_json(self.meta_path, self.meta)
