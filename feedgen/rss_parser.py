"""Minimal stdlib RSS 2.0, Atom, and YouTube XML feed parser."""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Optional

ATOM_NS = "{http://www.w3.org/2005/Atom}"
MEDIA_NS = "{http://search.yahoo.com/mrss/}"
CONTENT_NS = "{http://purl.org/rss/1.0/modules/content/}"
DC_NS = "{http://purl.org/dc/elements/1.1/}"


@dataclass
class RawEntry:
    source_name: str
    title: str
    url: str
    summary: str
    published: Optional[datetime]
    author: str = ""
    extra: dict | None = None


def strip_html(raw: str, max_len: int = 1200) -> str:
    if not raw:
        return ""
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"</p\s*>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) > max_len:
        text = text[: max_len - 1].rstrip() + "…"
    return text


def parse_datetime(raw: str | None) -> Optional[datetime]:
    if not raw:
        return None
    s = raw.strip()
    if not s:
        return None
    # Try RFC 2822
    try:
        dt = parsedate_to_datetime(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        pass
    # Try ISO 8601
    try:
        iso = s.replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _child_text(elem: ET.Element, *tags: str) -> str:
    for tag in tags:
        child = elem.find(tag)
        if child is not None and child.text:
            return child.text.strip()
    return ""


def parse_feed(xml_bytes: bytes, source_name: str, max_items: int = 25) -> list[RawEntry]:
    """Parse RSS 2.0 or Atom/YouTube feed bytes into RawEntry list."""
    # Some feeds include stray control chars
    text = xml_bytes.decode("utf-8", errors="replace")
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    root = ET.fromstring(text.encode("utf-8"))

    entries: list[RawEntry] = []
    rss_items = root.findall(".//item")
    if rss_items:
        for item in rss_items[:max_items]:
            title = strip_html(_child_text(item, "title"), 300)
            link = _child_text(item, "link", "guid")
            desc = _child_text(item, f"{CONTENT_NS}encoded", "description")
            summary = strip_html(desc, 1400)
            pub_raw = _child_text(item, "pubDate", f"{DC_NS}date", "updated")
            author = _child_text(item, f"{DC_NS}creator", "author")
            if title and link:
                entries.append(
                    RawEntry(
                        source_name=source_name,
                        title=title,
                        url=link,
                        summary=summary,
                        published=parse_datetime(pub_raw),
                        author=strip_html(author, 100),
                    )
                )
        return entries

    # Atom / YouTube RSS
    atom_entries = root.findall(f"{ATOM_NS}entry") or root.findall(".//entry")
    for entry in atom_entries[:max_items]:
        title = strip_html(_child_text(entry, f"{ATOM_NS}title", "title"), 300)
        link = ""
        for le in entry.findall(f"{ATOM_NS}link") + entry.findall("link"):
            href = (le.attrib.get("href") or "").strip()
            rel = (le.attrib.get("rel") or "alternate").strip()
            if href and rel == "alternate":
                link = href
                break
            if href and not link:
                link = href
        summary_raw = _child_text(entry, f"{ATOM_NS}content", f"{ATOM_NS}summary", "summary")
        if not summary_raw:
            mg = entry.find(f"{MEDIA_NS}group")
            if mg is not None:
                summary_raw = _child_text(mg, f"{MEDIA_NS}description")
        summary = strip_html(summary_raw, 1400)
        pub_raw = _child_text(entry, f"{ATOM_NS}published", f"{ATOM_NS}updated", "published", "updated")
        author = ""
        a_el = entry.find(f"{ATOM_NS}author")
        if a_el is not None:
            author = _child_text(a_el, f"{ATOM_NS}name", "name")
        if title and link:
            entries.append(
                RawEntry(
                    source_name=source_name,
                    title=title,
                    url=link,
                    summary=summary,
                    published=parse_datetime(pub_raw),
                    author=strip_html(author, 100),
                )
            )
    return entries
