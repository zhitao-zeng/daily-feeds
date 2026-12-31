"""Render hosted Chinese article pages, issue digest pages, RSS 2.0 XML, OPML 2.0, and landing page."""

from __future__ import annotations

import html
import re
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from typing import Any

from .config import (
    COLUMN_BY_KEY,
    COLUMNS,
    MAX_FEED_ITEMS_PER_COLUMN,
    MAX_MASTER_FEED_ITEMS,
    SITE_DESCRIPTION,
    SITE_TITLE,
    SITE_URL,
    TZ,
)


def _xml_escape(text: str) -> str:
    return (
        (text or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


def _cdata(text: str) -> str:
    return "<![CDATA[" + (text or "").replace("]]>", "]]]]><![CDATA[>") + "]]>"


def _rfc2822(iso_str: str | None) -> str:
    try:
        dt = datetime.fromisoformat((iso_str or "").replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return format_datetime(dt.astimezone(timezone.utc), usegmt=True)
    except Exception:
        return format_datetime(datetime.now(timezone.utc), usegmt=True)


def _display_date(iso_str: str | None) -> str:
    try:
        dt = datetime.fromisoformat((iso_str or "").replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(TZ).strftime("%Y-%m-%d %H:%M CST")
    except Exception:
        return ""


def article_slug(item: dict[str, Any]) -> str:
    """Deterministic, URL-safe slug for docs/articles/<slug>.html."""
    existing = str(item.get("slug") or "").strip()
    if existing and re.fullmatch(r"[a-z0-9-]+", existing):
        return existing
    issue_date = re.sub(r"[^0-9-]", "", str(item.get("issue_date") or ""))[:10] or "issue"
    col = re.sub(r"[^a-z0-9]", "", str(item.get("column") or "item").lower()) or "item"
    iid = re.sub(r"[^a-z0-9]", "", str(item.get("id") or "0").lower())[:12] or "0"
    return f"{issue_date}-{col}-{iid}"


def article_url(item: dict[str, Any]) -> str:
    return f"{SITE_URL}/articles/{article_slug(item)}.html"


def _inline_md_escape(text: str) -> str:
    """HTML-escape text FIRST (zero XSS), then convert safe **bold** spans to <strong>."""
    escaped = html.escape(text or "")
    return re.sub(r"\*\*([^*\n]{1,80}?)\*\*", r"<strong>\1</strong>", escaped)


def _split_long_paragraph(paragraph: str, *, threshold: int = 180, target_max: int = 145) -> list[str]:
    """Gracefully break older archived wall-of-text paragraphs into airy 2-3 sentence blocks."""
    p = (paragraph or "").strip()
    if len(p) <= threshold:
        return [p] if p else []
    # Split after Chinese/English sentence-ending punctuation while keeping delimiters attached.
    parts = [s.strip() for s in re.split(r"(?<=[。！？；!?])", p) if s.strip()]
    if len(parts) <= 1:
        return [p]
    chunks: list[str] = []
    cur = ""
    for seg in parts:
        if not cur:
            cur = seg
        elif len(cur) + len(seg) <= target_max:
            cur += seg
        else:
            chunks.append(cur)
            cur = seg
    if cur:
        # Avoid tiny orphan tail (< 36 chars)
        if chunks and len(cur) < 36 and len(chunks[-1]) + len(cur) <= threshold + 40:
            chunks[-1] += cur
        else:
            chunks.append(cur)
    return chunks


def _format_rich_text_html(text: str) -> str:
    """Render paragraphs, bullets, and **bold** inline emphasis cleanly with XSS-safe escaping."""
    lines = [ln.rstrip() for ln in (text or "").splitlines()]
    blocks: list[str] = []
    bullets: list[str] = []

    def _flush_bullets() -> None:
        if bullets:
            items_html = "".join(
                f'<li style="margin:0 0 8px 0;line-height:1.72;">{b}</li>' for b in bullets
            )
            blocks.append(f'<ul style="margin:8px 0 14px 0;padding-left:20px;">{items_html}</ul>')
            bullets.clear()

    for raw in lines:
        s = raw.strip()
        if not s:
            _flush_bullets()
            continue
        m_bul = re.match(r"^(?:[-*•]|\d+[.)、])\s+(.*)$", s)
        if m_bul:
            bullets.append(_inline_md_escape(m_bul.group(1).strip()))
        else:
            _flush_bullets()
            for para in _split_long_paragraph(s):
                blocks.append(f'<p style="margin:0 0 12px 0;line-height:1.76;">{_inline_md_escape(para)}</p>')
    _flush_bullets()
    return "\n".join(blocks)


def _score_badge_style(score: int) -> str:
    """Restrained, dark/light-adaptive score badge (soft emerald >=88, warm amber 80-87, neutral slate)."""
    if score >= 88:
        return (
            "background:rgba(16,185,129,0.12);border:1px solid rgba(16,185,129,0.32);"
            "color:#0f766e;"
        )
    if score >= 80:
        return (
            "background:rgba(217,119,6,0.11);border:1px solid rgba(217,119,6,0.30);"
            "color:#b45309;"
        )
    return (
        "background:rgba(127,127,127,0.12);border:1px solid rgba(127,127,127,0.24);"
        "color:inherit;"
    )


def _score_tier_class(score: int) -> str:
    if score >= 88:
        return "score-high"
    if score >= 80:
        return "score-mid"
    return "score-base"


def _render_rss_figures_html(item: dict[str, Any]) -> str:
    """Render self-hosted original paper figures using absolute GitHub Pages URLs for RSS readers."""
    figs = item.get("figures") or []
    if not figs:
        return ""
    blocks: list[str] = []
    for i, fig in enumerate(figs[:2]):
        if not isinstance(fig, dict):
            continue
        raw_url = str(fig.get("url") or "").strip()
        if not raw_url.startswith("https://"):
            continue
        f_url = html.escape(raw_url, quote=True)
        cap_zh = str(fig.get("caption_zh") or "").strip()
        orig_cap = str(fig.get("orig_caption") or "").strip()
        alt = html.escape(cap_zh or orig_cap or f"原论文配图 {i + 1}", quote=True)
        cap_html = ""
        if cap_zh:
            cap_html = f"<strong>图 {i + 1} 图解：</strong>{html.escape(cap_zh)}"
            if orig_cap:
                short_orig = orig_cap if len(orig_cap) <= 180 else orig_cap[:179].rstrip() + "…"
                cap_html += f'<br/><span style="opacity:0.72;font-size:12px;">原图注：{html.escape(short_orig)}</span>'
        elif orig_cap:
            short_orig = orig_cap if len(orig_cap) <= 220 else orig_cap[:219].rstrip() + "…"
            cap_html = f"<strong>图 {i + 1} 原图注：</strong>{html.escape(short_orig)}"
        blocks.append(
            '<figure style="margin:14px 0 18px 0;padding:10px;border:1px solid rgba(127,127,127,0.20);'
            'border-radius:8px;background:rgba(127,127,127,0.04);">'
            f'<img src="{f_url}" alt="{alt}" style="max-width:100%;height:auto;display:block;margin:0 auto;border-radius:4px;"/>'
            + (
                f'<figcaption style="margin:8px 2px 0 2px;font-size:12.5px;line-height:1.55;opacity:0.86;">{cap_html}</figcaption>'
                if cap_html
                else ""
            )
            + "</figure>"
        )
    return "\n".join(blocks)


def _render_rss_diagram_html(item: dict[str, Any]) -> str:
    """Deterministic SVG-free visual flow card for RSS readers (Folo, NetNewsWire, Reeder)."""
    diag = item.get("diagram")
    if not isinstance(diag, dict):
        return ""
    steps = diag.get("steps") or []
    if len(steps) < 2:
        return ""
    title = html.escape(str(diag.get("title") or "核心机制流程"))
    rows: list[str] = []
    for i, st in enumerate(steps[:5]):
        if not isinstance(st, dict):
            continue
        stage = html.escape(str(st.get("stage") or f"{i + 1}."))
        label = html.escape(str(st.get("label") or ""))
        detail = html.escape(str(st.get("detail") or ""))
        rows.append(
            '<tr><td style="padding:9px 12px;border:1px solid rgba(127,127,127,0.22);'
            'border-radius:6px;background:rgba(127,127,127,0.05);">'
            f'<div style="font-size:11.5px;opacity:0.7;margin-bottom:2px;">{stage}</div>'
            f'<div style="font-size:14px;font-weight:700;line-height:1.35;">{label}</div>'
            + (
                f'<div style="font-size:13px;opacity:0.86;line-height:1.5;margin-top:2px;">{detail}</div>'
                if detail
                else ""
            )
            + "</td></tr>"
        )
        if i < len(steps[:5]) - 1:
            rows.append(
                '<tr><td style="text-align:center;font-size:14px;line-height:1.2;padding:2px 0;opacity:0.55;">↓</td></tr>'
            )
    if not rows:
        return ""
    return (
        '<div style="margin:14px 0 18px 0;padding:12px 14px;border:1px solid rgba(127,127,127,0.20);'
        'border-radius:8px;background:rgba(127,127,127,0.04);">'
        f'<div style="font-size:12.5px;font-weight:700;letter-spacing:0.02em;margin-bottom:10px;opacity:0.88;">流程一图看懂 · {title}</div>'
        '<table role="presentation" style="width:100%;border-collapse:separate;border-spacing:0;">'
        + "".join(rows)
        + "</table></div>"
    )


def _render_web_figures_html(item: dict[str, Any]) -> str:
    """Render self-hosted original paper figures on standalone article web pages."""
    figs = item.get("figures") or []
    if not figs:
        return ""
    blocks: list[str] = []
    for i, fig in enumerate(figs[:2]):
        if not isinstance(fig, dict):
            continue
        fname = str(fig.get("filename") or "").strip()
        if not fname or not re.fullmatch(r"[a-zA-Z0-9._-]+", fname):
            continue
        href = f"../assets/papers/{html.escape(fname, quote=True)}"
        cap_zh = str(fig.get("caption_zh") or "").strip()
        orig_cap = str(fig.get("orig_caption") or "").strip()
        alt = html.escape(cap_zh or orig_cap or f"原论文配图 {i + 1}", quote=True)
        cap_html = ""
        if cap_zh:
            cap_html = f"<strong>图 {i + 1} 图解：</strong>{html.escape(cap_zh)}"
            if orig_cap:
                cap_html += f'<span class="orig-fig-cap">原图注：{html.escape(orig_cap)}</span>'
        elif orig_cap:
            cap_html = f"<strong>图 {i + 1} 原图注：</strong>{html.escape(orig_cap)}"
        blocks.append(
            f'<figure class="paper-fig">'
            f'<a href="{href}" target="_blank" rel="noopener noreferrer">'
            f'<img src="{href}" alt="{alt}" loading="lazy"/>'
            f"</a>"
            + (f"<figcaption>{cap_html}</figcaption>" if cap_html else "")
            + "</figure>"
        )
    return "\n".join(blocks)


def _render_web_diagram_html(item: dict[str, Any]) -> str:
    """Render deterministic mechanism flow diagram with crisp inline SVG arrow connectors."""
    diag = item.get("diagram")
    if not isinstance(diag, dict):
        return ""
    steps = diag.get("steps") or []
    if len(steps) < 2:
        return ""
    title = html.escape(str(diag.get("title") or "核心机制流程"))
    arrow_svg = (
        '<svg class="flow-arrow" viewBox="0 0 24 24" width="18" height="18" '
        'fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" '
        'aria-hidden="true"><path d="M12 5v14"/><path d="m7 14 5 5 5-5"/></svg>'
    )
    parts: list[str] = []
    for i, st in enumerate(steps[:5]):
        if not isinstance(st, dict):
            continue
        stage = html.escape(str(st.get("stage") or f"{i + 1}."))
        label = html.escape(str(st.get("label") or ""))
        detail = html.escape(str(st.get("detail") or ""))
        parts.append(
            '<div class="flow-step">'
            f'<div class="flow-stage">{stage}</div>'
            f'<div class="flow-label">{label}</div>'
            + (f'<div class="flow-detail">{detail}</div>' if detail else "")
            + "</div>"
        )
        if i < len(steps[:5]) - 1:
            parts.append(f'<div class="flow-conn">{arrow_svg}</div>')
    return (
        '<div class="flow-card">'
        f'<div class="flow-title">流程一图看懂 · {title}</div>'
        f'<div class="flow-steps">{"".join(parts)}</div>'
        "</div>"
    )


def render_card_html(item: dict[str, Any], *, show_column_badge: bool = False) -> str:
    """Restrained, dark/light-adaptive editorial RSS HTML for Folo / NetNewsWire / Reeder."""
    col = COLUMN_BY_KEY.get(item.get("column", ""), {})
    score = int(item.get("score", 0))
    tag = html.escape(str(item.get("tag", "")))
    source = html.escape(str(item.get("source_name", "")))
    author = html.escape(str(item.get("author", "")))
    src_url = html.escape(str(item.get("url", "")), quote=True)
    hosted_url = html.escape(article_url(item), quote=True)
    issue_label = html.escape(str(item.get("issue_label", "")))
    pub_text = html.escape(_display_date(item.get("published_at")))
    tldr = str(item.get("tldr") or "").strip()
    cred_note = html.escape(str(item.get("credibility_note") or "").strip())

    badges: list[str] = [
        f'<span style="display:inline-block;padding:2px 8px;border-radius:4px;'
        f'{_score_badge_style(score)}font-size:12px;font-weight:700;">{score} 分</span>'
    ]
    if show_column_badge and col:
        badges.append(
            f'<span style="display:inline-block;padding:2px 8px;border-radius:4px;'
            f'background:rgba(127,127,127,0.14);font-size:12px;font-weight:600;">'
            f'{html.escape(col["title"])}</span>'
        )
    if tag:
        badges.append(
            f'<span style="display:inline-block;padding:2px 8px;border-radius:4px;'
            f'border:1px solid rgba(127,127,127,0.28);font-size:12px;font-weight:500;">'
            f"{tag}</span>"
        )
    if issue_label:
        badges.append(f'<span style="font-size:12px;opacity:0.70;">{issue_label}</span>')

    meta_bits = [b for b in (source, author, pub_text) if b]
    meta_line = " · ".join(meta_bits)
    header_sub = meta_line
    if cred_note:
        header_sub = f"{cred_note} · {meta_line}" if meta_line else cred_note

    parts = [
        '<div style="font-family:-apple-system,BlinkMacSystemFont,\'PingFang SC\',\'Hiragino Sans GB\',sans-serif;line-height:1.75;max-width:680px;">',
        '<div style="background:rgba(127,127,127,0.07);border:1px solid rgba(127,127,127,0.18);'
        'border-radius:8px;padding:12px 16px;margin:0 0 18px 0;">'
        f'<div style="margin:0 0 6px 0;">{" ".join(badges)}</div>'
        + (f'<div style="font-size:12.5px;opacity:0.76;line-height:1.5;">{header_sub}</div>' if header_sub else "")
        + "</div>",
    ]
    if tldr:
        parts.append(
            '<blockquote style="margin:0 0 18px 0;padding:10px 14px;'
            'border-left:3px solid rgba(127,127,127,0.35);background:rgba(127,127,127,0.05);'
            'border-radius:0 6px 6px 0;line-height:1.7;">'
            f"<strong>核心结论：</strong>{_inline_md_escape(tldr)}</blockquote>"
        )

    visual_figs = _render_rss_figures_html(item)
    visual_diag = _render_rss_diagram_html(item)
    visuals_inserted = False

    sections = item.get("sections", [])
    for idx, sec in enumerate(sections):
        label = html.escape(str(sec.get("label", "")))
        body_html = _format_rich_text_html(str(sec.get("text", "")))
        parts.append(
            f'<h3 style="margin:22px 0 10px 0;font-size:15.5px;font-weight:700;color:inherit;'
            f'border-bottom:1px solid rgba(127,127,127,0.18);padding-bottom:5px;">{label}</h3>'
            f"{body_html}"
        )
        # Place paper figures + mechanism diagram right after the plain-language intro (section 1).
        if idx == 0 and (visual_figs or visual_diag):
            parts.append(
                '<h3 style="margin:22px 0 10px 0;font-size:15.5px;font-weight:700;color:inherit;'
                'border-bottom:1px solid rgba(127,127,127,0.18);padding-bottom:5px;">配图与机制拆解</h3>'
            )
            if visual_figs:
                parts.append(visual_figs)
            if visual_diag:
                parts.append(visual_diag)
            visuals_inserted = True

    if not visuals_inserted and (visual_figs or visual_diag):
        parts.append(
            '<h3 style="margin:22px 0 10px 0;font-size:15.5px;font-weight:700;color:inherit;'
            'border-bottom:1px solid rgba(127,127,127,0.18);padding-bottom:5px;">配图与机制拆解</h3>'
        )
        if visual_figs:
            parts.append(visual_figs)
        if visual_diag:
            parts.append(visual_diag)

    takeaways = [str(x).strip() for x in (item.get("takeaways") or []) if str(x).strip()]
    if takeaways:
        li_html = "".join(
            f'<li style="margin:0 0 7px 0;line-height:1.7;">{_inline_md_escape(t)}</li>' for t in takeaways
        )
        parts.append(
            '<h3 style="margin:22px 0 10px 0;font-size:15.5px;font-weight:700;color:inherit;'
            'border-bottom:1px solid rgba(127,127,127,0.18);padding-bottom:5px;">可直接带走的要点</h3>'
            f'<ul style="margin:0 0 14px 0;padding-left:20px;">{li_html}</ul>'
        )

    parts.append(
        '<hr style="border:none;border-top:1px solid rgba(127,127,127,0.20);margin:20px 0 10px 0;"/>'
    )
    links_html = f'<a href="{hosted_url}" style="color:inherit;font-weight:600;">网页排版阅读</a>'
    if src_url:
        links_html += f' &nbsp;·&nbsp; <a href="{src_url}" style="color:inherit;">原始来源 ↗</a>'
    parts.append(f'<p style="margin:0;font-size:12.5px;opacity:0.78;">{links_html}</p>')
    parts.append("</div>")
    return "\n".join(parts)


def render_rss_xml(
    *,
    title: str,
    description: str,
    feed_filename: str,
    items: list[dict[str, Any]],
    now: datetime,
    show_column_badge: bool = False,
) -> str:
    """Build valid RSS 2.0 XML where <link> points to our hosted deep-read article page."""
    self_url = f"{SITE_URL}/{feed_filename}"
    build_date = format_datetime(now.astimezone(timezone.utc), usegmt=True)
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">',
        "  <channel>",
        f"    <title>{_xml_escape(title)}</title>",
        f"    <link>{_xml_escape(SITE_URL + '/')}</link>",
        f"    <description>{_xml_escape(description)}</description>",
        "    <language>zh-CN</language>",
        f"    <lastBuildDate>{build_date}</lastBuildDate>",
        "    <ttl>720</ttl>",
        f'    <atom:link href="{_xml_escape(self_url)}" rel="self" type="application/rss+xml"/>',
    ]
    for it in items:
        col = COLUMN_BY_KEY.get(it.get("column", ""), {})
        prefix = f"[{col['title']}] " if show_column_badge and col else ""
        tag = str(it.get("tag", "")).strip()
        score = int(it.get("score", 0))
        if it.get("column") == "rsi":
            item_title = f"{prefix}[{score}分 · {tag}] {it.get('title', '')}"
        elif tag:
            item_title = f"{prefix}[{tag}] {it.get('title', '')}"
        else:
            item_title = f"{prefix}{it.get('title', '')}"
        guid_val = f"daily-feeds:{it.get('column', '')}:{it.get('id', '')}"
        # CRITICAL: <link> always opens our hosted Chinese deep-read article page!
        hosted_link = article_url(it)
        desc_html = render_card_html(it, show_column_badge=show_column_badge)
        lines.extend(
            [
                "    <item>",
                f"      <title>{_xml_escape(item_title)}</title>",
                f"      <link>{_xml_escape(hosted_link)}</link>",
                f'      <guid isPermaLink="false">{_xml_escape(guid_val)}</guid>',
                f"      <pubDate>{_rfc2822(it.get('published_at'))}</pubDate>",
                f"      <category>{_xml_escape(tag or col.get('title', ''))}</category>",
                f"      <description>{_cdata(desc_html)}</description>",
                "    </item>",
            ]
        )
    lines.extend(["  </channel>", "</rss>", ""])
    return "\n".join(lines)


def render_opml() -> str:
    """Build valid OPML 2.0 listing the 3 curated column feeds for NetNewsWire import."""
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<opml version="2.0">',
        "  <head>",
        f"    <title>{_xml_escape(SITE_TITLE)}</title>",
        "  </head>",
        "  <body>",
        f'    <outline text="{_xml_escape(SITE_TITLE)}" title="{_xml_escape(SITE_TITLE)}">',
    ]
    for col in COLUMNS:
        xml_url = f"{SITE_URL}/{col['filename']}"
        lines.append(
            f'      <outline type="rss" text="{_xml_escape(col["full_title"])}" '
            f'title="{_xml_escape(col["full_title"])}" '
            f'description="{_xml_escape(col["description"])}" '
            f'xmlUrl="{_xml_escape(xml_url)}" '
            f'htmlUrl="{_xml_escape(SITE_URL + "/")}"/>'
        )
    lines.extend(["    </outline>", "  </body>", "</opml>", ""])
    return "\n".join(lines)


_SHARED_EDITORIAL_CSS = """
    :root {
      --bg: #faf9f6;
      --card: #ffffff;
      --text: #1c1917;
      --muted: #57534e;
      --border: #e7e5e4;
      --pill-bg: #f1f0ec;
      --primary: #1c1917;
      --primary-text: #faf9f6;
      --code-bg: #f5f4f0;
      --callout-bg: #f5f4f0;
      --shadow: 0 1px 2px rgba(28, 25, 23, 0.04);
      --score-high-bg: rgba(16, 185, 129, 0.12);
      --score-high-fg: #0f766e;
      --score-high-bd: rgba(16, 185, 129, 0.30);
      --score-mid-bg: rgba(217, 119, 6, 0.11);
      --score-mid-fg: #b45309;
      --score-mid-bd: rgba(217, 119, 6, 0.30);
    }
    @media (prefers-color-scheme: dark) {
      :root {
        --bg: #0f1115;
        --card: #161a22;
        --text: #e7e5e4;
        --muted: #a8a29e;
        --border: #272d38;
        --pill-bg: #202530;
        --primary: #e7e5e4;
        --primary-text: #0f1115;
        --code-bg: #12151c;
        --callout-bg: #1b2029;
        --shadow: 0 1px 3px rgba(0, 0, 0, 0.30);
        --score-high-bg: rgba(16, 185, 129, 0.16);
        --score-high-fg: #6ee7b7;
        --score-high-bd: rgba(110, 231, 183, 0.28);
        --score-mid-bg: rgba(245, 158, 11, 0.15);
        --score-mid-fg: #fcd34d;
        --score-mid-bd: rgba(252, 211, 77, 0.28);
      }
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.8;
      -webkit-font-smoothing: antialiased;
    }
    a { color: inherit; }
    .badge {
      display: inline-block;
      padding: 2px 8px;
      border-radius: 5px;
      font-size: 12px;
      font-weight: 600;
      line-height: 1.45;
    }
    .badge-col { background: var(--pill-bg); color: var(--text); border: 1px solid var(--border); }
    .badge-tag { border: 1px solid var(--border); color: var(--muted); background: transparent; font-weight: 500; }
    .badge-score { background: var(--pill-bg); color: var(--text); border: 1px solid var(--border); }
    .badge-score.score-high { background: var(--score-high-bg); color: var(--score-high-fg); border-color: var(--score-high-bd); }
    .badge-score.score-mid { background: var(--score-mid-bg); color: var(--score-mid-fg); border-color: var(--score-mid-bd); }
    .meta-issue { font-size: 12.5px; color: var(--muted); }
""".strip()


def render_article_page_html(item: dict[str, Any]) -> str:
    """Standalone calm editorial Chinese deep-read page at docs/articles/<slug>.html."""
    col = COLUMN_BY_KEY.get(item.get("column", ""), {})
    col_title = html.escape(col.get("full_title", ""))
    col_short = html.escape(col.get("title", ""))
    tag = html.escape(str(item.get("tag", "")))
    score = int(item.get("score", 0))
    score_cls = _score_tier_class(score)
    title = html.escape(str(item.get("title", "")))
    orig_title = html.escape(str(item.get("original_title", "")))
    src_url = html.escape(str(item.get("url", "")), quote=True)
    source = html.escape(str(item.get("source_name", "")))
    author = html.escape(str(item.get("author", "")))
    issue_label = html.escape(str(item.get("issue_label", "")))
    issue_date = html.escape(str(item.get("issue_date", "")))
    pub = html.escape(_display_date(item.get("published_at")))
    tldr = str(item.get("tldr") or "").strip()
    cred_note = html.escape(str(item.get("credibility_note") or "").strip())

    web_figs = _render_web_figures_html(item)
    web_diag = _render_web_diagram_html(item)
    visuals_inserted = False

    sec_blocks: list[str] = []
    for idx, sec in enumerate(item.get("sections", [])):
        label = html.escape(str(sec.get("label", "")))
        body_html = _format_rich_text_html(str(sec.get("text", "")))
        sec_blocks.append(f'<section class="art-sec"><h2>{label}</h2>{body_html}</section>')
        if idx == 0 and (web_figs or web_diag):
            sec_blocks.append(
                f'<section class="art-sec"><h2>配图与机制拆解</h2>{web_figs}{web_diag}</section>'
            )
            visuals_inserted = True
    if not visuals_inserted and (web_figs or web_diag):
        sec_blocks.append(
            f'<section class="art-sec"><h2>配图与机制拆解</h2>{web_figs}{web_diag}</section>'
        )

    takeaways = [str(x).strip() for x in (item.get("takeaways") or []) if str(x).strip()]
    takeaways_html = ""
    if takeaways:
        lis = "".join(f"<li>{_inline_md_escape(t)}</li>" for t in takeaways)
        takeaways_html = f'<section class="art-sec art-takeaways"><h2>可直接带走的要点</h2><ul>{lis}</ul></section>'

    tldr_html = (
        f'<div class="tldr"><strong>核心结论</strong><p>{_inline_md_escape(tldr)}</p></div>'
        if tldr
        else ""
    )
    orig_line = (
        f'<p class="orig-title">原标题：{orig_title}</p>'
        if orig_title and orig_title != title
        else ""
    )
    cred_line = f'<span class="cred-pill">{cred_note}</span>' if cred_note else ""
    issue_href = f"../issues/{issue_date}.html" if issue_date else "../"
    meta_bits = [b for b in (source, author, pub) if b]
    meta_str = " · ".join(meta_bits)

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1.0"/>
  <title>{title} · {col_title}</title>
  <meta name="description" content="{html.escape((tldr or str(item.get('title','')))[:160])}"/>
  <style>
    {_SHARED_EDITORIAL_CSS}
    .art-wrap {{
      max-width: 700px;
      margin: 0 auto;
      padding: 28px 20px 72px;
    }}
    .top-nav {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      margin-bottom: 24px;
      font-size: 13px;
      color: var(--muted);
    }}
    .top-nav a {{
      text-decoration: none;
      font-weight: 500;
    }}
    .top-nav a:hover {{ color: var(--text); text-decoration: underline; }}
    .article-card {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: clamp(22px, 4vw, 40px);
      box-shadow: var(--shadow);
    }}
    .meta-row {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 7px;
      margin-bottom: 16px;
    }}
    h1 {{
      margin: 0 0 10px 0;
      font-size: clamp(22px, 3.6vw, 28px);
      line-height: 1.36;
      letter-spacing: -0.015em;
      font-weight: 700;
    }}
    .orig-title {{
      margin: 0 0 10px 0;
      font-size: 13px;
      color: var(--muted);
      line-height: 1.5;
    }}
    .byline {{
      margin: 0 0 22px 0;
      font-size: 13px;
      color: var(--muted);
      padding-bottom: 16px;
      border-bottom: 1px solid var(--border);
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px;
    }}
    .cred-pill {{
      display: inline-block;
      padding: 1px 8px;
      border-radius: 4px;
      background: var(--pill-bg);
      color: var(--text);
      font-size: 12px;
      font-weight: 500;
    }}
    .tldr {{
      background: var(--callout-bg);
      border-left: 3px solid var(--muted);
      border-radius: 0 8px 8px 0;
      padding: 14px 16px;
      margin: 0 0 26px 0;
      font-size: 15px;
      line-height: 1.72;
    }}
    .tldr strong {{
      display: block;
      font-size: 12px;
      color: var(--muted);
      margin-bottom: 4px;
      letter-spacing: 0.04em;
    }}
    .tldr p {{ margin: 0; }}
    .art-sec {{ margin: 26px 0; }}
    .art-sec h2 {{
      margin: 0 0 12px 0;
      font-size: 16.5px;
      font-weight: 700;
      color: var(--text);
      line-height: 1.4;
      padding-bottom: 6px;
      border-bottom: 1px solid var(--border);
    }}
    .art-sec p {{
      margin: 0 0 13px 0;
      font-size: 15.5px;
      line-height: 1.8;
    }}
    .art-sec ul {{
      margin: 6px 0 14px 0;
      padding-left: 22px;
      font-size: 15.5px;
      line-height: 1.78;
    }}
    .art-sec li {{ margin-bottom: 8px; }}
    .paper-fig {{
      margin: 14px 0 20px 0;
      padding: 12px;
      border: 1px solid var(--border);
      border-radius: 10px;
      background: var(--callout-bg);
    }}
    .paper-fig img {{
      max-width: 100%;
      height: auto;
      display: block;
      margin: 0 auto;
      border-radius: 6px;
    }}
    .paper-fig figcaption {{
      margin: 10px 4px 0 4px;
      font-size: 13px;
      line-height: 1.6;
      color: var(--text);
    }}
    .orig-fig-cap {{
      display: block;
      margin-top: 4px;
      font-size: 12px;
      color: var(--muted);
      line-height: 1.5;
    }}
    .flow-card {{
      margin: 14px 0 18px 0;
      padding: 16px;
      border: 1px solid var(--border);
      border-radius: 10px;
      background: var(--callout-bg);
    }}
    .flow-title {{
      font-size: 13px;
      font-weight: 700;
      color: var(--text);
      margin-bottom: 12px;
      letter-spacing: 0.01em;
    }}
    .flow-steps {{
      display: flex;
      flex-direction: column;
      align-items: stretch;
    }}
    .flow-step {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 11px 14px;
    }}
    .flow-stage {{
      font-size: 11.5px;
      color: var(--muted);
      margin-bottom: 2px;
    }}
    .flow-label {{
      font-size: 14.5px;
      font-weight: 700;
      line-height: 1.4;
      color: var(--text);
    }}
    .flow-detail {{
      font-size: 13.5px;
      color: var(--muted);
      line-height: 1.55;
      margin-top: 2px;
    }}
    .flow-conn {{
      display: flex;
      justify-content: center;
      padding: 4px 0;
      color: var(--muted);
      opacity: 0.75;
    }}
    .art-takeaways {{
      background: var(--callout-bg);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 16px 20px 8px;
    }}
    .art-takeaways h2 {{ border-bottom-color: var(--border); }}
    .art-foot {{
      margin-top: 30px;
      padding-top: 18px;
      border-top: 1px solid var(--border);
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      font-size: 13px;
    }}
    .btn-link {{
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 8px 14px;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: var(--bg);
      text-decoration: none;
      font-weight: 600;
      font-size: 13px;
    }}
    .btn-link:hover {{ border-color: var(--muted); }}
    .btn-rss {{
      background: var(--primary);
      color: var(--primary-text);
      border-color: var(--primary);
    }}
  </style>
</head>
<body>
  <div class="art-wrap">
    <nav class="top-nav">
      <a href="../">← 返回首页</a>
      <a href="{issue_href}">本期合集 {issue_label}（{issue_date}）</a>
    </nav>
    <article class="article-card">
      <div class="meta-row">
        <span class="badge badge-score {score_cls}">{score} 分</span>
        <span class="badge badge-col">{col_short}</span>
        <span class="badge badge-tag">{tag}</span>
        <span class="meta-issue">{issue_label}</span>
      </div>
      <h1>{title}</h1>
      {orig_line}
      <div class="byline">{cred_line}<span>{meta_str}</span></div>
      {tldr_html}
      {"".join(sec_blocks)}
      {takeaways_html}
      <div class="art-foot">
        <a class="btn-link" href="{src_url}" target="_blank" rel="noopener noreferrer">查看原始来源 ↗</a>
        <a class="btn-link btn-rss" href="../{col.get('filename', 'feed.xml')}">订阅本栏 RSS</a>
      </div>
    </article>
  </div>
</body>
</html>
"""


def render_issue_page_html(
    issue_date: str,
    issue_label: str,
    items: list[dict[str, Any]],
) -> str:
    """Daily edition page at docs/issues/<YYYY-MM-DD>.html grouping that day's items by column."""
    sections: list[str] = []
    for col in COLUMNS:
        col_items = [it for it in items if it.get("column") == col["key"]]
        if not col_items:
            continue
        rows = []
        for it in col_items:
            slug = article_slug(it)
            href = f"../articles/{slug}.html"
            tldr = html.escape(str(it.get("tldr") or (it.get("sections") or [{}])[0].get("text", ""))[:180])
            score_val = int(it.get("score", 0))
            score_cls = _score_tier_class(score_val)
            rows.append(
                f"""
                <a class="digest-row" href="{href}">
                  <div class="d-meta">
                    <span class="badge badge-score {score_cls}">{score_val} 分</span>
                    <span class="badge badge-tag">{html.escape(str(it.get('tag','')))}</span>
                    <span class="meta-issue">{html.escape(str(it.get('source_name','')))}</span>
                  </div>
                  <h3>{html.escape(str(it.get('title','')))}</h3>
                  <p>{tldr}</p>
                </a>
                """.strip()
            )
        sections.append(
            f'<section class="col-block">'
            f'<h2>{html.escape(col["full_title"])}（{len(col_items)} 篇）</h2>'
            f'<div class="digest-list">{"".join(rows)}</div></section>'
        )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1.0"/>
  <title>{html.escape(issue_label)}（{html.escape(issue_date)}） · {html.escape(SITE_TITLE)}</title>
  <style>
    {_SHARED_EDITORIAL_CSS}
    .wrap {{ max-width: 740px; margin: 0 auto; padding: 30px 20px 64px; }}
    .top-nav {{ margin-bottom: 18px; font-size: 13px; color: var(--muted); }}
    .top-nav a {{ text-decoration: none; font-weight: 500; }}
    h1 {{ margin: 0 0 6px 0; font-size: 26px; line-height: 1.3; }}
    .sub {{ margin: 0 0 28px 0; color: var(--muted); font-size: 14px; }}
    .col-block {{ margin-bottom: 30px; }}
    .col-block h2 {{ margin: 0 0 12px 0; font-size: 18px; padding-left: 10px; border-left: 3px solid var(--muted); }}
    .digest-list {{ display: flex; flex-direction: column; gap: 12px; }}
    .digest-row {{
      display: block; text-decoration: none; background: var(--card);
      border: 1px solid var(--border); border-radius: 10px; padding: 16px 18px; box-shadow: var(--shadow);
    }}
    .digest-row:hover {{ border-color: var(--muted); }}
    .d-meta {{ display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin-bottom: 6px; }}
    .digest-row h3 {{ margin: 0 0 6px 0; font-size: 16px; line-height: 1.45; }}
    .digest-row p {{ margin: 0; font-size: 13.5px; color: var(--muted); line-height: 1.65; }}
  </style>
</head>
<body>
  <div class="wrap">
    <nav class="top-nav"><a href="../">← 返回首页</a></nav>
    <h1>{html.escape(issue_label)} 每日精选合集</h1>
    <p class="sub">{html.escape(issue_date)} · 共 {len(items)} 篇深度中文拆解</p>
    {"".join(sections)}
  </div>
</body>
</html>
"""


def _render_preview_card(item: dict[str, Any]) -> str:
    col = COLUMN_BY_KEY.get(item.get("column", ""), {})
    score = int(item.get("score", 0))
    score_cls = _score_tier_class(score)
    tag = html.escape(str(item.get("tag", "")))
    title = html.escape(str(item.get("title", "")))
    href_hosted = f"articles/{article_slug(item)}.html"
    src_url = html.escape(str(item.get("url", "#")), quote=True)
    source = html.escape(str(item.get("source_name", "")))
    issue_label = html.escape(str(item.get("issue_label", "")))
    pub = html.escape(_display_date(item.get("published_at")))
    col_key = html.escape(str(item.get("column", "")))

    tldr = str(item.get("tldr") or "").strip()
    preview_text = tldr or str((item.get("sections") or [{}])[0].get("text", "")).strip()
    if len(preview_text) > 190:
        preview_text = preview_text[:189].rstrip() + "…"

    return f"""
        <article class="item-card" data-col="{col_key}">
          <div class="item-meta">
            <span class="badge badge-score {score_cls}">{score} 分</span>
            <span class="badge badge-col">{html.escape(col.get("title", ""))}</span>
            <span class="badge badge-tag">{tag}</span>
            <span class="meta-issue">{issue_label}</span>
          </div>
          <h3><a href="{href_hosted}">{title}</a></h3>
          <p class="item-preview">{html.escape(preview_text)}</p>
          <div class="item-foot">
            <span>{source} · {pub}</span>
            <span class="foot-links">
              <a class="read-more" href="{href_hosted}">阅读深度拆解 →</a>
              <a class="src-link" href="{src_url}" target="_blank" rel="noopener noreferrer">来源 ↗</a>
            </span>
          </div>
        </article>
    """.strip()


def render_index_html(
    *,
    items_by_column: dict[str, list[dict[str, Any]]],
    all_items: list[dict[str, Any]],
    issue_label: str,
    issue_date: str,
    now: datetime,
) -> str:
    """Build self-contained, mobile-friendly, light/dark static landing page."""
    updated_str = now.astimezone(TZ).strftime("%Y-%m-%d %H:%M CST")
    total_count = len(all_items)

    sub_cards = []
    for col in COLUMNS:
        feed_url = f"{SITE_URL}/{col['filename']}"
        count = len(items_by_column.get(col["key"], []))
        sub_cards.append(
            f"""
        <div class="sub-card" style="--accent:{col['accent']}">
          <div class="sub-head">
            <h2>{html.escape(col['full_title'])}</h2>
            <span class="count-pill">{count} 篇深度拆解</span>
          </div>
          <p class="sub-desc">{html.escape(col['description'])}</p>
          <div class="sub-actions">
            <code class="feed-url">{html.escape(feed_url)}</code>
            <button type="button" class="btn btn-copy" data-copy="{html.escape(feed_url, quote=True)}">复制 RSS</button>
          </div>
        </div>
            """.strip()
        )

    master_url = f"{SITE_URL}/feed.xml"
    opml_url = f"{SITE_URL}/subscriptions.opml"
    issue_href = f"issues/{html.escape(issue_date)}.html"

    preview_items = all_items[:18]
    if preview_items:
        cards_html = "\n".join(_render_preview_card(it) for it in preview_items)
    else:
        cards_html = '<div class="empty-state">本期暂无达到 80 分门槛的新条目，宁缺毋滥。</div>'

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1.0"/>
  <title>{html.escape(SITE_TITLE)}</title>
  <meta name="description" content="{html.escape(SITE_DESCRIPTION)}"/>
  <link rel="alternate" type="application/rss+xml" title="{html.escape(SITE_TITLE)}（总订阅）" href="{html.escape(master_url)}"/>
  <link rel="alternate" type="application/rss+xml" title="《Kaggle 观察》" href="{SITE_URL}/feed-kaggle.xml"/>
  <link rel="alternate" type="application/rss+xml" title="《RSI 实战专栏》" href="{SITE_URL}/feed-rsi.xml"/>
  <link rel="alternate" type="application/rss+xml" title="《AI 副业与实战访谈》" href="{SITE_URL}/feed-sidehustle.xml"/>
  <style>
    {_SHARED_EDITORIAL_CSS}
    .wrap {{ max-width: 980px; margin: 0 auto; padding: 36px 20px 64px; }}
    header {{ display: flex; flex-direction: column; gap: 12px; margin-bottom: 28px; }}
    .eyebrow {{ display: inline-flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: 13px; color: var(--muted); }}
    .dot {{ width: 8px; height: 8px; border-radius: 999px; background: #10b981; display: inline-block; }}
    h1 {{ margin: 0; font-size: clamp(26px, 4vw, 34px); letter-spacing: -0.02em; line-height: 1.25; }}
    .subtitle {{ margin: 0; color: var(--muted); font-size: 15px; max-width: 70ch; }}
    .top-actions {{ display: flex; flex-wrap: wrap; gap: 10px; margin-top: 6px; }}
    .btn {{
      display: inline-flex; align-items: center; justify-content: center; gap: 6px;
      padding: 9px 14px; border-radius: 8px; border: 1px solid var(--border);
      background: var(--card); color: var(--text); font-size: 13px; font-weight: 600;
      cursor: pointer; text-decoration: none;
    }}
    .btn:hover {{ border-color: var(--muted); opacity: 0.92; }}
    .btn-primary {{ background: var(--primary); color: var(--primary-text); border-color: var(--primary); }}
    .sub-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(275px, 1fr)); gap: 14px; margin-bottom: 34px; }}
    .sub-card {{
      background: var(--card); border: 1px solid var(--border); border-top: 3px solid var(--accent);
      border-radius: 12px; padding: 16px; box-shadow: var(--shadow); display: flex; flex-direction: column; gap: 10px;
    }}
    .sub-head {{ display: flex; align-items: center; justify-content: space-between; gap: 8px; }}
    .sub-head h2 {{ margin: 0; font-size: 16px; }}
    .count-pill {{ font-size: 12px; color: var(--muted); background: var(--pill-bg); padding: 2px 8px; border-radius: 999px; white-space: nowrap; }}
    .sub-desc {{ margin: 0; font-size: 13px; color: var(--muted); flex: 1; }}
    .sub-actions {{ display: flex; align-items: center; gap: 8px; }}
    .feed-url {{
      flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
      font-size: 11px; padding: 6px 8px; border-radius: 6px; background: var(--code-bg);
      color: var(--muted); font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    }}
    .btn-copy {{ padding: 6px 10px; font-size: 12px; white-space: nowrap; }}
    .section-bar {{ display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 16px; }}
    .section-bar h2 {{ margin: 0; font-size: 19px; }}
    .filters {{ display: flex; flex-wrap: wrap; gap: 6px; }}
    .filter-btn {{
      border: 1px solid var(--border); background: var(--card); color: var(--muted);
      border-radius: 999px; padding: 5px 12px; font-size: 12px; font-weight: 600; cursor: pointer;
    }}
    .filter-btn.active {{ background: var(--primary); color: var(--primary-text); border-color: var(--primary); }}
    .items-list {{ display: flex; flex-direction: column; gap: 14px; }}
    .item-card {{
      background: var(--card); border: 1px solid var(--border); border-radius: 12px;
      padding: 18px 20px; box-shadow: var(--shadow);
    }}
    .item-meta {{ display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin-bottom: 8px; }}
    .item-card h3 {{ margin: 0 0 8px 0; font-size: 17.5px; line-height: 1.4; }}
    .item-card h3 a {{ color: var(--text); text-decoration: none; }}
    .item-card h3 a:hover {{ text-decoration: underline; }}
    .item-preview {{ margin: 0; font-size: 14px; color: var(--muted); line-height: 1.65; }}
    .item-foot {{
      display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
      gap: 8px; margin-top: 12px; padding-top: 10px; border-top: 1px solid var(--border);
      font-size: 12.5px; color: var(--muted);
    }}
    .foot-links {{ display: inline-flex; align-items: center; gap: 14px; }}
    .read-more {{ font-weight: 700; text-decoration: none; }}
    .read-more:hover {{ text-decoration: underline; }}
    .src-link {{ color: var(--muted); text-decoration: none; }}
    .src-link:hover {{ color: var(--text); text-decoration: underline; }}
    .empty-state {{
      padding: 28px; text-align: center; background: var(--card); border: 1px dashed var(--border);
      border-radius: 12px; color: var(--muted); font-size: 14px;
    }}
    footer {{
      margin-top: 40px; padding-top: 18px; border-top: 1px solid var(--border);
      font-size: 12px; color: var(--muted); display: flex; flex-wrap: wrap; justify-content: space-between; gap: 8px;
    }}
    .toast {{
      position: fixed; bottom: 24px; left: 50%; transform: translateX(-50%);
      background: var(--primary); color: var(--primary-text); padding: 8px 16px; border-radius: 999px;
      font-size: 13px; font-weight: 600; opacity: 0; pointer-events: none; transition: opacity 0.2s ease;
    }}
    .toast.show {{ opacity: 1; }}
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div class="eyebrow">
        <span class="dot"></span>
        <span>每日 08:00 &amp; 14:00 CST 自动更新 · 最新期数：<a href="{issue_href}">{html.escape(issue_label)}（{html.escape(issue_date)}）</a> · 更新于 {html.escape(updated_str)}</span>
      </div>
      <h1>{html.escape(SITE_TITLE)}</h1>
      <p class="subtitle">{html.escape(SITE_DESCRIPTION)} 每篇都抓真实社区讨论与高赞回复 / 论文正文 / 视频简介拆解为独立中文深度阅读页（非链接搬运），点击标题直达本站文章；RSS 内文含完整拆解，适合 iOS / macOS NetNewsWire 直接读。</p>
      <div class="top-actions">
        <button type="button" class="btn btn-primary btn-copy" data-copy="{html.escape(master_url, quote=True)}">复制总订阅 feed.xml</button>
        <a class="btn" href="{issue_href}">查看本期合集 {html.escape(issue_label)}</a>
        <a class="btn" href="{html.escape(opml_url)}" download="subscriptions.opml">下载 OPML 导入</a>
      </div>
    </header>

    <section class="sub-grid" aria-label="分栏订阅">
      {"".join(sub_cards)}
    </section>

    <section aria-label="最新深度拆解">
      <div class="section-bar">
        <h2>最新深度拆解（存档 {total_count} 篇）</h2>
        <div class="filters" role="tablist">
          <button type="button" class="filter-btn active" data-filter="all">全部</button>
          <button type="button" class="filter-btn" data-filter="kaggle">Kaggle 观察</button>
          <button type="button" class="filter-btn" data-filter="rsi">RSI 实战专栏</button>
          <button type="button" class="filter-btn" data-filter="sidehustle">AI 副业与实战访谈</button>
        </div>
      </div>
      <div class="items-list" id="items-list">
        {cards_html}
      </div>
    </section>

    <footer>
      <span>仅收录公开来源 · 自动隐私校验后发布</span>
      <span>支持 NetNewsWire / Reeder / Follow 等标准 RSS 2.0 阅读器</span>
    </footer>
  </div>
  <div class="toast" id="toast">已复制 RSS 地址</div>
  <script>
    (function () {{
      var toast = document.getElementById("toast");
      var timer = null;
      function showToast(msg) {{
        toast.textContent = msg;
        toast.classList.add("show");
        clearTimeout(timer);
        timer = setTimeout(function () {{ toast.classList.remove("show"); }}, 1600);
      }}
      document.querySelectorAll("[data-copy]").forEach(function (btn) {{
        btn.addEventListener("click", function () {{
          var text = btn.getAttribute("data-copy");
          if (navigator.clipboard && navigator.clipboard.writeText) {{
            navigator.clipboard.writeText(text).then(function () {{
              showToast("已复制：" + text.split("/").pop());
            }}).catch(function () {{ showToast("请手动复制地址"); }});
          }}
        }});
      }});
      var filterBtns = document.querySelectorAll(".filter-btn");
      var cards = document.querySelectorAll(".item-card");
      filterBtns.forEach(function (btn) {{
        btn.addEventListener("click", function () {{
          var f = btn.getAttribute("data-filter");
          filterBtns.forEach(function (b) {{ b.classList.remove("active"); }});
          btn.classList.add("active");
          cards.forEach(function (c) {{
            c.style.display = (f === "all" || c.getAttribute("data-col") === f) ? "" : "none";
          }});
        }});
      }});
    }})();
  </script>
</body>
</html>
"""


def write_all_outputs(
    docs_dir: Path,
    items: list[dict[str, Any]],
    *,
    issue_label: str,
    issue_date: str,
    now: datetime,
) -> dict[str, Path]:
    """Write articles/*.html, issues/*.html, RSS XMLs, OPML, index.html, and .nojekyll."""
    docs_dir.mkdir(parents=True, exist_ok=True)
    articles_dir = docs_dir / "articles"
    issues_dir = docs_dir / "issues"
    articles_dir.mkdir(parents=True, exist_ok=True)
    issues_dir.mkdir(parents=True, exist_ok=True)

    sorted_all = sorted(
        items,
        key=lambda x: (x.get("published_at", ""), int(x.get("score", 0))),
        reverse=True,
    )
    items_by_col: dict[str, list[dict[str, Any]]] = {c["key"]: [] for c in COLUMNS}
    items_by_date: dict[str, list[dict[str, Any]]] = {}
    label_by_date: dict[str, str] = {issue_date: issue_label}

    written: dict[str, Path] = {}
    for it in sorted_all:
        slug = article_slug(it)
        it["slug"] = slug
        k = it.get("column", "")
        if k in items_by_col:
            items_by_col[k].append(it)
        d = str(it.get("issue_date") or issue_date)
        items_by_date.setdefault(d, []).append(it)
        if it.get("issue_label") and d not in label_by_date:
            label_by_date[d] = str(it["issue_label"])

        ap = articles_dir / f"{slug}.html"
        ap.write_text(render_article_page_html(it), encoding="utf-8")

    # Always render current issue page even if 0 items (shows clean empty edition)
    items_by_date.setdefault(issue_date, [])
    for d, day_items in items_by_date.items():
        ip = issues_dir / f"{d}.html"
        ip.write_text(render_issue_page_html(d, label_by_date.get(d, issue_label), day_items), encoding="utf-8")

    for col in COLUMNS:
        col_items = items_by_col[col["key"]][:MAX_FEED_ITEMS_PER_COLUMN]
        xml = render_rss_xml(
            title=f"{col['full_title']} · 每日精选",
            description=col["description"],
            feed_filename=col["filename"],
            items=col_items,
            now=now,
            show_column_badge=False,
        )
        p = docs_dir / col["filename"]
        p.write_text(xml, encoding="utf-8")
        written[col["key"]] = p

    master_xml = render_rss_xml(
        title=f"{SITE_TITLE}（三栏合集）",
        description=SITE_DESCRIPTION,
        feed_filename="feed.xml",
        items=sorted_all[:MAX_MASTER_FEED_ITEMS],
        now=now,
        show_column_badge=True,
    )
    p_master = docs_dir / "feed.xml"
    p_master.write_text(master_xml, encoding="utf-8")
    written["master"] = p_master

    p_opml = docs_dir / "subscriptions.opml"
    p_opml.write_text(render_opml(), encoding="utf-8")
    written["opml"] = p_opml

    p_index = docs_dir / "index.html"
    p_index.write_text(
        render_index_html(
            items_by_column=items_by_col,
            all_items=sorted_all,
            issue_label=issue_label,
            issue_date=issue_date,
            now=now,
        ),
        encoding="utf-8",
    )
    written["index"] = p_index

    p_nojekyll = docs_dir / ".nojekyll"
    p_nojekyll.write_text("", encoding="utf-8")
    written["nojekyll"] = p_nojekyll
    return written
