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


def _format_rich_text_html(text: str) -> str:
    """Render paragraphs and '- ' / '• ' bullet lists cleanly as HTML."""
    lines = [ln.rstrip() for ln in (text or "").splitlines()]
    blocks: list[str] = []
    bullets: list[str] = []

    def _flush_bullets() -> None:
        if bullets:
            items_html = "".join(f'<li style="margin:0 0 6px 0;">{b}</li>' for b in bullets)
            blocks.append(f'<ul style="margin:6px 0 12px 0;padding-left:20px;">{items_html}</ul>')
            bullets.clear()

    for raw in lines:
        s = raw.strip()
        if not s:
            _flush_bullets()
            continue
        m_bul = re.match(r"^(?:[-*•]|\d+[.)、])\s+(.*)$", s)
        if m_bul:
            bullets.append(html.escape(m_bul.group(1).strip()))
        else:
            _flush_bullets()
            blocks.append(f'<p style="margin:0 0 12px 0;">{html.escape(s)}</p>')
    _flush_bullets()
    return "\n".join(blocks)


def render_card_html(item: dict[str, Any], *, show_column_badge: bool = False) -> str:
    """Full rich Chinese deep-read HTML for NetNewsWire / RSS readers."""
    col = COLUMN_BY_KEY.get(item.get("column", ""), {})
    accent = col.get("accent", "#2563eb")
    score = int(item.get("score", 0))
    tag = html.escape(str(item.get("tag", "")))
    source = html.escape(str(item.get("source_name", "")))
    author = html.escape(str(item.get("author", "")))
    src_url = html.escape(str(item.get("url", "")), quote=True)
    hosted_url = html.escape(article_url(item), quote=True)
    issue_label = html.escape(str(item.get("issue_label", "")))
    pub_text = html.escape(_display_date(item.get("published_at")))
    tldr = str(item.get("tldr") or "").strip()

    badges: list[str] = []
    if show_column_badge and col:
        badges.append(
            f'<span style="display:inline-block;padding:2px 8px;border-radius:4px;'
            f'background:{accent};color:#ffffff;font-size:12px;font-weight:600;">'
            f'{html.escape(col["title"])}</span>'
        )
    if tag:
        badges.append(
            f'<span style="display:inline-block;padding:2px 8px;border-radius:4px;'
            f'border:1px solid {accent};color:{accent};font-size:12px;font-weight:600;">'
            f"{tag}</span>"
        )
    badges.append(
        f'<span style="display:inline-block;padding:2px 8px;border-radius:4px;'
        f'background:rgba(127,127,127,0.14);font-size:12px;font-weight:600;">'
        f"{score}/100</span>"
    )
    if issue_label:
        badges.append(f'<span style="font-size:12px;opacity:0.75;">{issue_label}</span>')

    parts = [
        '<div style="font-family:-apple-system,BlinkMacSystemFont,\'PingFang SC\',sans-serif;line-height:1.72;">',
        f'<p style="margin:0 0 14px 0;">{" ".join(badges)}</p>',
    ]
    if tldr:
        parts.append(
            f'<blockquote style="margin:0 0 16px 0;padding:10px 14px;'
            f'border-left:3px solid {accent};background:rgba(127,127,127,0.08);border-radius:0 6px 6px 0;">'
            f"<strong>核心结论：</strong>{html.escape(tldr)}</blockquote>"
        )
    for sec in item.get("sections", []):
        label = html.escape(str(sec.get("label", "")))
        body_html = _format_rich_text_html(str(sec.get("text", "")))
        parts.append(
            f'<h3 style="margin:16px 0 8px 0;font-size:15px;color:{accent};">{label}</h3>'
            f"{body_html}"
        )

    takeaways = [str(x).strip() for x in (item.get("takeaways") or []) if str(x).strip()]
    if takeaways:
        li_html = "".join(f'<li style="margin:0 0 6px 0;">{html.escape(t)}</li>' for t in takeaways)
        parts.append(
            f'<h3 style="margin:16px 0 8px 0;font-size:15px;color:{accent};">可直接带走的要点</h3>'
            f'<ul style="margin:0 0 12px 0;padding-left:20px;">{li_html}</ul>'
        )

    meta_bits = [b for b in (source, author, pub_text) if b]
    meta_line = " · ".join(meta_bits)
    parts.append(
        '<hr style="border:none;border-top:1px solid rgba(127,127,127,0.22);margin:18px 0 10px 0;"/>'
    )
    links_html = f'<a href="{hosted_url}">网页排版阅读</a>'
    if src_url:
        links_html += f' &nbsp;|&nbsp; <a href="{src_url}">原始来源 ↗</a>'
    parts.append(f'<p style="margin:0;font-size:13px;opacity:0.82;">{meta_line}<br/>{links_html}</p>')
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
      --bg: #f6f7f9;
      --card: #ffffff;
      --text: #111827;
      --muted: #6b7280;
      --border: #e5e7eb;
      --pill-bg: #eef2f7;
      --primary: #111827;
      --primary-text: #ffffff;
      --code-bg: #f3f4f6;
      --callout-bg: #f1f5f9;
      --shadow: 0 1px 3px rgba(15, 23, 42, 0.05);
    }
    @media (prefers-color-scheme: dark) {
      :root {
        --bg: #0b0e14;
        --card: #131823;
        --text: #e5e7eb;
        --muted: #9ca3af;
        --border: #252c3b;
        --pill-bg: #1f2735;
        --primary: #e5e7eb;
        --primary-text: #0b0e14;
        --code-bg: #0f141d;
        --callout-bg: #1a2232;
        --shadow: 0 1px 4px rgba(0, 0, 0, 0.35);
      }
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.75;
      -webkit-font-smoothing: antialiased;
    }
    a { color: inherit; }
    .badge {
      display: inline-block;
      padding: 2px 9px;
      border-radius: 5px;
      font-size: 12px;
      font-weight: 600;
      line-height: 1.45;
    }
    .badge-col { color: #ffffff; }
    .badge-tag { border: 1px solid currentColor; background: transparent; }
    .badge-score { background: var(--pill-bg); color: var(--text); }
    .meta-issue { font-size: 12.5px; color: var(--muted); }
""".strip()


def render_article_page_html(item: dict[str, Any]) -> str:
    """Standalone editorial Chinese deep-read page at docs/articles/<slug>.html."""
    col = COLUMN_BY_KEY.get(item.get("column", ""), {})
    accent = col.get("accent", "#2563eb")
    col_title = html.escape(col.get("full_title", ""))
    col_short = html.escape(col.get("title", ""))
    tag = html.escape(str(item.get("tag", "")))
    score = int(item.get("score", 0))
    title = html.escape(str(item.get("title", "")))
    orig_title = html.escape(str(item.get("original_title", "")))
    src_url = html.escape(str(item.get("url", "")), quote=True)
    source = html.escape(str(item.get("source_name", "")))
    author = html.escape(str(item.get("author", "")))
    issue_label = html.escape(str(item.get("issue_label", "")))
    issue_date = html.escape(str(item.get("issue_date", "")))
    pub = html.escape(_display_date(item.get("published_at")))
    tldr = str(item.get("tldr") or "").strip()

    sec_blocks: list[str] = []
    for sec in item.get("sections", []):
        label = html.escape(str(sec.get("label", "")))
        body_html = _format_rich_text_html(str(sec.get("text", "")))
        sec_blocks.append(f'<section class="art-sec"><h2>{label}</h2>{body_html}</section>')

    takeaways = [str(x).strip() for x in (item.get("takeaways") or []) if str(x).strip()]
    takeaways_html = ""
    if takeaways:
        lis = "".join(f"<li>{html.escape(t)}</li>" for t in takeaways)
        takeaways_html = f'<section class="art-sec art-takeaways"><h2>可直接带走的要点</h2><ul>{lis}</ul></section>'

    tldr_html = f'<div class="tldr"><strong>核心结论</strong><p>{html.escape(tldr)}</p></div>' if tldr else ""
    orig_line = (
        f'<p class="orig-title">原标题：{orig_title}</p>'
        if orig_title and orig_title != title
        else ""
    )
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
      max-width: 740px;
      margin: 0 auto;
      padding: 28px 20px 64px;
    }}
    .top-nav {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      margin-bottom: 24px;
      font-size: 13.5px;
      color: var(--muted);
    }}
    .top-nav a {{
      text-decoration: none;
      font-weight: 600;
    }}
    .top-nav a:hover {{ color: var(--text); text-decoration: underline; }}
    .article-card {{
      background: var(--card);
      border: 1px solid var(--border);
      border-top: 4px solid {accent};
      border-radius: 14px;
      padding: clamp(22px, 4vw, 38px);
      box-shadow: var(--shadow);
    }}
    .meta-row {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px;
      margin-bottom: 14px;
    }}
    h1 {{
      margin: 0 0 10px 0;
      font-size: clamp(22px, 3.6vw, 29px);
      line-height: 1.32;
      letter-spacing: -0.015em;
    }}
    .orig-title {{
      margin: 0 0 10px 0;
      font-size: 13px;
      color: var(--muted);
    }}
    .byline {{
      margin: 0 0 22px 0;
      font-size: 13px;
      color: var(--muted);
      padding-bottom: 16px;
      border-bottom: 1px solid var(--border);
    }}
    .tldr {{
      background: var(--callout-bg);
      border-left: 4px solid {accent};
      border-radius: 0 8px 8px 0;
      padding: 14px 16px;
      margin: 0 0 24px 0;
      font-size: 15px;
    }}
    .tldr strong {{
      display: block;
      font-size: 12.5px;
      color: {accent};
      margin-bottom: 4px;
      letter-spacing: 0.02em;
    }}
    .tldr p {{ margin: 0; }}
    .art-sec {{ margin: 22px 0; }}
    .art-sec h2 {{
      margin: 0 0 10px 0;
      font-size: 17px;
      color: {accent};
      line-height: 1.35;
    }}
    .art-sec p {{
      margin: 0 0 12px 0;
      font-size: 15.5px;
    }}
    .art-sec ul {{
      margin: 6px 0 12px 0;
      padding-left: 22px;
      font-size: 15.5px;
    }}
    .art-sec li {{ margin-bottom: 7px; }}
    .art-takeaways {{
      background: var(--callout-bg);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 14px 18px 6px;
    }}
    .art-foot {{
      margin-top: 28px;
      padding-top: 18px;
      border-top: 1px solid var(--border);
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      font-size: 13.5px;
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
      background: {accent};
      color: #ffffff;
      border-color: {accent};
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
        <span class="badge badge-col" style="background:{accent}">{col_short}</span>
        <span class="badge badge-tag" style="border-color:{accent};color:{accent}">{tag}</span>
        <span class="badge badge-score">{score}/100</span>
        <span class="meta-issue">{issue_label}</span>
      </div>
      <h1>{title}</h1>
      {orig_line}
      <p class="byline">{meta_str}</p>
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
            rows.append(
                f"""
                <a class="digest-row" href="{href}">
                  <div class="d-meta">
                    <span class="badge badge-tag" style="border-color:{col['accent']};color:{col['accent']}">{html.escape(str(it.get('tag','')))}</span>
                    <span class="badge badge-score">{int(it.get('score',0))}/100</span>
                    <span class="meta-issue">{html.escape(str(it.get('source_name','')))}</span>
                  </div>
                  <h3>{html.escape(str(it.get('title','')))}</h3>
                  <p>{tldr}</p>
                </a>
                """.strip()
            )
        sections.append(
            f'<section class="col-block" style="--accent:{col["accent"]}">'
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
    .wrap {{ max-width: 820px; margin: 0 auto; padding: 30px 20px 64px; }}
    .top-nav {{ margin-bottom: 18px; font-size: 13.5px; color: var(--muted); }}
    .top-nav a {{ text-decoration: none; font-weight: 600; }}
    h1 {{ margin: 0 0 6px 0; font-size: 28px; line-height: 1.3; }}
    .sub {{ margin: 0 0 28px 0; color: var(--muted); font-size: 14px; }}
    .col-block {{ margin-bottom: 30px; }}
    .col-block h2 {{ margin: 0 0 12px 0; font-size: 19px; padding-left: 10px; border-left: 4px solid var(--accent); }}
    .digest-list {{ display: flex; flex-direction: column; gap: 12px; }}
    .digest-row {{
      display: block; text-decoration: none; background: var(--card);
      border: 1px solid var(--border); border-radius: 12px; padding: 16px 18px; box-shadow: var(--shadow);
    }}
    .digest-row:hover {{ border-color: var(--accent); }}
    .d-meta {{ display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin-bottom: 6px; }}
    .digest-row h3 {{ margin: 0 0 6px 0; font-size: 16.5px; line-height: 1.4; }}
    .digest-row p {{ margin: 0; font-size: 13.5px; color: var(--muted); line-height: 1.6; }}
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
    accent = col.get("accent", "#2563eb")
    score = int(item.get("score", 0))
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
            <span class="badge badge-col" style="background:{accent}">{html.escape(col.get("title", ""))}</span>
            <span class="badge badge-tag" style="border-color:{accent};color:{accent}">{tag}</span>
            <span class="badge badge-score">{score}/100</span>
            <span class="meta-issue">{issue_label}</span>
          </div>
          <h3><a href="{href_hosted}">{title}</a></h3>
          <p class="item-preview">{html.escape(preview_text)}</p>
          <div class="item-foot">
            <span>{source} · {pub}</span>
            <span class="foot-links">
              <a class="read-more" style="color:{accent}" href="{href_hosted}">阅读深度拆解 →</a>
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
        <span>每日 08:00 CST 自动更新 · 最新期数：<a href="{issue_href}">{html.escape(issue_label)}（{html.escape(issue_date)}）</a> · 更新于 {html.escape(updated_str)}</span>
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
