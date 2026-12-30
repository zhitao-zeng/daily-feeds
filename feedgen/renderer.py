"""Render RSS 2.0 XML feeds, OPML 2.0, and the static landing page."""

from __future__ import annotations

import html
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


def render_card_html(item: dict[str, Any], *, show_column_badge: bool = False) -> str:
    """NetNewsWire-friendly, light/dark-safe semantic HTML for an RSS item."""
    col = COLUMN_BY_KEY.get(item.get("column", ""), {})
    accent = col.get("accent", "#2563eb")
    score = int(item.get("score", 0))
    tag = html.escape(str(item.get("tag", "")))
    source = html.escape(str(item.get("source_name", "")))
    author = html.escape(str(item.get("author", "")))
    url = html.escape(str(item.get("url", "")), quote=True)
    issue_label = html.escape(str(item.get("issue_label", "")))
    pub_text = html.escape(_display_date(item.get("published_at")))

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
        badges.append(
            f'<span style="font-size:12px;opacity:0.75;">{issue_label}</span>'
        )

    parts = [
        '<div style="font-family:-apple-system,BlinkMacSystemFont,\'PingFang SC\',sans-serif;line-height:1.68;">',
        f'<p style="margin:0 0 12px 0;">{" ".join(badges)}</p>',
    ]
    for sec in item.get("sections", []):
        label = html.escape(str(sec.get("label", "")))
        text = html.escape(str(sec.get("text", ""))).replace("\n", "<br/>")
        parts.append(
            f'<p style="margin:0 0 10px 0;">'
            f'<strong style="color:{accent};">{label}：</strong>{text}'
            f"</p>"
        )

    meta_bits = [b for b in (source, author, pub_text) if b]
    meta_line = " · ".join(meta_bits)
    parts.append(
        '<hr style="border:none;border-top:1px solid rgba(127,127,127,0.22);margin:14px 0 10px 0;"/>'
    )
    parts.append(
        f'<p style="margin:0;font-size:13px;opacity:0.8;">{meta_line}'
        + (f' &nbsp;|&nbsp; <a href="{url}">阅读原文 / 来源 ↗</a>' if url else "")
        + "</p>"
    )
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
    """Build valid RSS 2.0 XML with Atom self-link and HTML CDATA descriptions."""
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
        link = str(it.get("url", SITE_URL + "/"))
        desc_html = render_card_html(it, show_column_badge=show_column_badge)
        lines.extend(
            [
                "    <item>",
                f"      <title>{_xml_escape(item_title)}</title>",
                f"      <link>{_xml_escape(link)}</link>",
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


def _render_preview_card(item: dict[str, Any]) -> str:
    col = COLUMN_BY_KEY.get(item.get("column", ""), {})
    accent = col.get("accent", "#2563eb")
    score = int(item.get("score", 0))
    tag = html.escape(str(item.get("tag", "")))
    title = html.escape(str(item.get("title", "")))
    url = html.escape(str(item.get("url", "#")), quote=True)
    source = html.escape(str(item.get("source_name", "")))
    issue_label = html.escape(str(item.get("issue_label", "")))
    pub = html.escape(_display_date(item.get("published_at")))
    col_key = html.escape(str(item.get("column", "")))

    sections_html = []
    for sec in item.get("sections", []):
        label = html.escape(str(sec.get("label", "")))
        text = html.escape(str(sec.get("text", ""))).replace("\n", "<br/>")
        sections_html.append(
            f'<div class="sec"><span class="sec-label" style="color:{accent}">{label}：</span>{text}</div>'
        )

    return f"""
        <article class="item-card" data-col="{col_key}">
          <div class="item-meta">
            <span class="badge badge-col" style="background:{accent}">{html.escape(col.get("title", ""))}</span>
            <span class="badge badge-tag" style="border-color:{accent};color:{accent}">{tag}</span>
            <span class="badge badge-score">{score}/100</span>
            <span class="meta-issue">{issue_label}</span>
          </div>
          <h3><a href="{url}" target="_blank" rel="noopener noreferrer">{title}</a></h3>
          <div class="item-body">
            {"".join(sections_html)}
          </div>
          <div class="item-foot">
            <span>{source} · {pub}</span>
            <a href="{url}" target="_blank" rel="noopener noreferrer">原文 ↗</a>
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
            <span class="count-pill">{count} 条精选</span>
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

    # Show up to 15 latest items across all 3 columns
    preview_items = all_items[:15]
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
    :root {{
      --bg: #f6f7f9;
      --card: #ffffff;
      --text: #111827;
      --muted: #6b7280;
      --border: #e5e7eb;
      --pill-bg: #eef2f7;
      --primary: #111827;
      --primary-text: #ffffff;
      --code-bg: #f3f4f6;
      --shadow: 0 1px 3px rgba(15, 23, 42, 0.05);
    }}
    @media (prefers-color-scheme: dark) {{
      :root {{
        --bg: #0b0e14;
        --card: #131823;
        --text: #e5e7eb;
        --muted: #9ca3af;
        --border: #252c3b;
        --pill-bg: #1f2735;
        --primary: #e5e7eb;
        --primary-text: #0b0e14;
        --code-bg: #0f141d;
        --shadow: 0 1px 4px rgba(0, 0, 0, 0.35);
      }}
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.65;
      -webkit-font-smoothing: antialiased;
    }}
    .wrap {{
      max-width: 980px;
      margin: 0 auto;
      padding: 36px 20px 64px;
    }}
    header {{
      display: flex;
      flex-direction: column;
      gap: 12px;
      margin-bottom: 28px;
    }}
    .eyebrow {{
      display: inline-flex;
      align-items: center;
      gap: 8px;
      font-size: 13px;
      color: var(--muted);
    }}
    .dot {{
      width: 8px;
      height: 8px;
      border-radius: 999px;
      background: #10b981;
      display: inline-block;
    }}
    h1 {{
      margin: 0;
      font-size: clamp(26px, 4vw, 34px);
      letter-spacing: -0.02em;
      line-height: 1.25;
    }}
    .subtitle {{
      margin: 0;
      color: var(--muted);
      font-size: 15px;
      max-width: 68ch;
    }}
    .top-actions {{
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
      margin-top: 6px;
    }}
    .btn {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 6px;
      padding: 9px 14px;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: var(--card);
      color: var(--text);
      font-size: 13px;
      font-weight: 600;
      cursor: pointer;
      text-decoration: none;
      transition: transform 0.12s ease, opacity 0.15s ease, border-color 0.15s ease;
    }}
    .btn:hover {{ border-color: var(--muted); opacity: 0.92; }}
    .btn:active {{ transform: translateY(1px); }}
    .btn-primary {{
      background: var(--primary);
      color: var(--primary-text);
      border-color: var(--primary);
    }}
    .sub-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(275px, 1fr));
      gap: 14px;
      margin-bottom: 34px;
    }}
    .sub-card {{
      background: var(--card);
      border: 1px solid var(--border);
      border-top: 3px solid var(--accent);
      border-radius: 12px;
      padding: 16px;
      box-shadow: var(--shadow);
      display: flex;
      flex-direction: column;
      gap: 10px;
    }}
    .sub-head {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
    }}
    .sub-head h2 {{
      margin: 0;
      font-size: 16px;
    }}
    .count-pill {{
      font-size: 12px;
      color: var(--muted);
      background: var(--pill-bg);
      padding: 2px 8px;
      border-radius: 999px;
      white-space: nowrap;
    }}
    .sub-desc {{
      margin: 0;
      font-size: 13px;
      color: var(--muted);
      flex: 1;
    }}
    .sub-actions {{
      display: flex;
      align-items: center;
      gap: 8px;
    }}
    .feed-url {{
      flex: 1;
      min-width: 0;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
      font-size: 11px;
      padding: 6px 8px;
      border-radius: 6px;
      background: var(--code-bg);
      color: var(--muted);
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    }}
    .btn-copy {{
      padding: 6px 10px;
      font-size: 12px;
      white-space: nowrap;
    }}
    .section-bar {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      margin-bottom: 16px;
    }}
    .section-bar h2 {{
      margin: 0;
      font-size: 19px;
    }}
    .filters {{
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
    }}
    .filter-btn {{
      border: 1px solid var(--border);
      background: var(--card);
      color: var(--muted);
      border-radius: 999px;
      padding: 5px 12px;
      font-size: 12px;
      font-weight: 600;
      cursor: pointer;
    }}
    .filter-btn.active {{
      background: var(--primary);
      color: var(--primary-text);
      border-color: var(--primary);
    }}
    .items-list {{
      display: flex;
      flex-direction: column;
      gap: 14px;
    }}
    .item-card {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 18px 20px;
      box-shadow: var(--shadow);
    }}
    .item-meta {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 6px;
      margin-bottom: 8px;
    }}
    .badge {{
      display: inline-block;
      padding: 2px 8px;
      border-radius: 4px;
      font-size: 11.5px;
      font-weight: 600;
      line-height: 1.4;
    }}
    .badge-col {{ color: #ffffff; }}
    .badge-tag {{ border: 1px solid currentColor; background: transparent; }}
    .badge-score {{ background: var(--pill-bg); color: var(--text); }}
    .meta-issue {{ font-size: 12px; color: var(--muted); margin-left: 2px; }}
    .item-card h3 {{
      margin: 0 0 10px 0;
      font-size: 17px;
      line-height: 1.4;
    }}
    .item-card h3 a {{
      color: var(--text);
      text-decoration: none;
    }}
    .item-card h3 a:hover {{ text-decoration: underline; }}
    .item-body {{
      display: flex;
      flex-direction: column;
      gap: 7px;
      font-size: 14px;
    }}
    .sec-label {{ font-weight: 600; }}
    .item-foot {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      margin-top: 12px;
      padding-top: 10px;
      border-top: 1px solid var(--border);
      font-size: 12px;
      color: var(--muted);
    }}
    .item-foot a {{
      color: var(--text);
      text-decoration: none;
      font-weight: 600;
    }}
    .item-foot a:hover {{ text-decoration: underline; }}
    .empty-state {{
      padding: 28px;
      text-align: center;
      background: var(--card);
      border: 1px dashed var(--border);
      border-radius: 12px;
      color: var(--muted);
      font-size: 14px;
    }}
    footer {{
      margin-top: 40px;
      padding-top: 18px;
      border-top: 1px solid var(--border);
      font-size: 12px;
      color: var(--muted);
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      gap: 8px;
    }}
    .toast {{
      position: fixed;
      bottom: 24px;
      left: 50%;
      transform: translateX(-50%);
      background: var(--primary);
      color: var(--primary-text);
      padding: 8px 16px;
      border-radius: 999px;
      font-size: 13px;
      font-weight: 600;
      opacity: 0;
      pointer-events: none;
      transition: opacity 0.2s ease;
    }}
    .toast.show {{ opacity: 1; }}
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div class="eyebrow">
        <span class="dot"></span>
        <span>每日 08:00 CST 自动更新 · 最新期数：{html.escape(issue_label)}（{html.escape(issue_date)}） · 更新于 {html.escape(updated_str)}</span>
      </div>
      <h1>{html.escape(SITE_TITLE)}</h1>
      <p class="subtitle">{html.escape(SITE_DESCRIPTION)} 质量门槛 ≥ 80 分，每栏每日最多 5 条；没有够格条目就留空，绝不注水。所有来源均为公开信息，可直接订阅到 iOS / macOS NetNewsWire。</p>
      <div class="top-actions">
        <button type="button" class="btn btn-primary btn-copy" data-copy="{html.escape(master_url, quote=True)}">复制总订阅 feed.xml</button>
        <a class="btn" href="{html.escape(opml_url)}" download="subscriptions.opml">下载 OPML 一键导入</a>
        <a class="btn" href="https://github.com/zhitao-zeng/daily-feeds" target="_blank" rel="noopener noreferrer">GitHub 源码 ↗</a>
      </div>
    </header>

    <section class="sub-grid" aria-label="分栏订阅">
      {"".join(sub_cards)}
    </section>

    <section aria-label="最新精选预览">
      <div class="section-bar">
        <h2>最新精选预览（当前存档 {total_count} 条）</h2>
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
            }}).catch(function () {{
              showToast("请手动复制地址");
            }});
          }} else {{
            var ta = document.createElement("textarea");
            ta.value = text;
            document.body.appendChild(ta);
            ta.select();
            document.execCommand("copy");
            document.body.removeChild(ta);
            showToast("已复制：" + text.split("/").pop());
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
    """Write all RSS XML files, OPML, index.html, and .nojekyll into docs_dir."""
    docs_dir.mkdir(parents=True, exist_ok=True)
    sorted_all = sorted(
        items,
        key=lambda x: (x.get("published_at", ""), int(x.get("score", 0))),
        reverse=True,
    )
    items_by_col: dict[str, list[dict[str, Any]]] = {c["key"]: [] for c in COLUMNS}
    for it in sorted_all:
        k = it.get("column", "")
        if k in items_by_col:
            items_by_col[k].append(it)

    written: dict[str, Path] = {}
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
