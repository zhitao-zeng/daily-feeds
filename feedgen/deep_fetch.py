"""Deep content fetchers: Kaggle discussions & comments, arXiv HTML papers, YouTube videos, and open articles."""

from __future__ import annotations

import html
import json
import logging
import re
import time
from pathlib import Path
from typing import Any

from .config import KAGGLE_TOKEN_PATH
from .http_client import fetch_bytes, fetch_json, kaggle_get_json
from .rss_parser import RawEntry, strip_html

logger = logging.getLogger(__name__)


def _clean_whitespace(text: str, max_chars: int) -> str:
    text = html.unescape(text or "")
    text = re.sub(r"[ \t\r]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) > max_chars:
        text = text[: max_chars - 1].rstrip() + "…"
    return text


def _html_to_text(raw_html: str, max_chars: int = 2400) -> str:
    """Convert discussion post/comment HTML to readable plain text preserving paragraphs."""
    if not raw_html:
        return ""
    s = str(raw_html)
    # Strip code blocks / pre blocks briefly or shorten them so discussions stay focused on arguments, not code dumps.
    s = re.sub(r"<pre[^>]*>.*?</pre>", "[代码段略]", s, flags=re.S | re.I)
    s = re.sub(r"</p\s*>|<br\s*/?>|</li\s*>|</h[1-6]>", "\n", s, flags=re.I)
    s = re.sub(r"<li[^>]*>", "- ", s, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    return _clean_whitespace(s, max_chars)


def _format_discussion_thread(
    topic: dict[str, Any],
    comments: list[dict[str, Any]],
    *,
    max_chars: int = 6200,
) -> str:
    """Format a Kaggle discussion topic and its highest-voted comments/replies for curation."""
    title = str(topic.get("title") or "").strip()
    author = str(topic.get("authorName") or "匿名").strip()
    forum_name = str(topic.get("forumName") or "").strip()
    post_date = str(topic.get("postDate") or "")[:10]
    votes = int(topic.get("votes") or 0)
    comment_count = int(topic.get("commentCount") or len(comments))
    body = _html_to_text(str(topic.get("content") or topic.get("contentNullable") or ""), max_chars=2400)

    parts = [
        f"讨论标题：{title}",
        f"所属版块/竞赛：{forum_name or 'Kaggle'} | 发起人：{author} | 发帖：{post_date} | 热度：{votes} 赞 / {comment_count} 回复",
    ]
    if body:
        parts.append("【主楼原文】\n" + body)

    def _collect_top_replies(replies: list[dict[str, Any]], limit: int = 2) -> list[str]:
        valid = [r for r in (replies or []) if isinstance(r, dict) and str(r.get("content") or "").strip()]
        valid.sort(key=lambda r: (int(r.get("votes") or 0), len(r.get("replies") or [])), reverse=True)
        out: list[str] = []
        for r in valid[:limit]:
            r_author = str(r.get("authorName") or "匿名").strip()
            r_votes = int(r.get("votes") or 0)
            r_date = str(r.get("postDate") or "")[:10]
            r_txt = _html_to_text(str(r.get("content") or ""), max_chars=420)
            if r_txt:
                out.append(f"  ↳ [{r_author} | {r_votes}赞 | {r_date}] {r_txt}")
        return out

    valid_comments = [c for c in (comments or []) if isinstance(c, dict) and str(c.get("content") or "").strip()]
    valid_comments.sort(
        key=lambda c: (int(c.get("votes") or 0), len(c.get("replies") or [])),
        reverse=True,
    )
    cmt_blocks: list[str] = []
    for c in valid_comments[:10]:
        c_author = str(c.get("authorName") or "匿名").strip()
        c_votes = int(c.get("votes") or 0)
        c_date = str(c.get("postDate") or "")[:10]
        c_txt = _html_to_text(str(c.get("content") or ""), max_chars=650)
        if not c_txt:
            continue
        block = f"- [{c_author} | {c_votes}赞 | {c_date}] {c_txt}"
        sub_replies = _collect_top_replies(c.get("replies") or [], limit=2)
        if sub_replies:
            block += "\n" + "\n".join(sub_replies)
        cmt_blocks.append(block)
    if cmt_blocks:
        parts.append("【高赞评论与回复】\n" + "\n".join(cmt_blocks))
    return _clean_whitespace("\n\n".join(parts), max_chars)


def fetch_kaggle_discussion_digest(topic_id: int, token: str, max_chars: int = 6200) -> str:
    """Fetch a Kaggle discussion topic body and top comments via official v1 REST API."""
    if not topic_id or not token:
        return ""
    topic_data = kaggle_get_json(
        f"https://www.kaggle.com/api/v1/discussions/{topic_id}/get",
        token,
        timeout=20,
        retries=2,
    )
    time.sleep(0.3)
    topic = (topic_data.get("topic") if isinstance(topic_data, dict) else None) or topic_data or {}
    comments: list[dict[str, Any]] = []
    try:
        cmt_data = kaggle_get_json(
            f"https://www.kaggle.com/api/v1/discussions/{topic_id}/comments?pageSize=25",
            token,
            timeout=20,
            retries=1,
        )
        time.sleep(0.3)
        if isinstance(cmt_data, dict):
            comments = cmt_data.get("comments") or []
    except Exception as exc:
        logger.debug("Comments unavailable for Kaggle topic %s: %s", topic_id, exc)
    return _format_discussion_thread(topic, comments, max_chars=max_chars)


def _fetch_hn_discussion_digest(object_id: str, orig_url: str = "", max_chars: int = 5800) -> str:
    """Fetch Hacker News story & top comments (plus linked article snippet if reachable)."""
    if not object_id:
        return ""
    parts: list[str] = []
    try:
        item = fetch_json(f"https://hn.algolia.com/api/v1/items/{object_id}", timeout=18, retries=1)
        title = str(item.get("title") or "").strip()
        story_text = _html_to_text(str(item.get("text") or ""), max_chars=1200)
        parts.append(f"HN 讨论标题：{title} | 得分：{item.get('points') or 0}")
        if story_text:
            parts.append("【发起帖正文】\n" + story_text)
        kids = [c for c in (item.get("children") or []) if isinstance(c, dict) and c.get("text")]
        kids.sort(key=lambda c: (len(c.get("children") or []), len(str(c.get("text") or ""))), reverse=True)
        cmt_lines: list[str] = []
        for c in kids[:10]:
            c_author = str(c.get("author") or "anon").strip()
            c_txt = _html_to_text(str(c.get("text") or ""), max_chars=520)
            if c_txt:
                cmt_lines.append(f"- [{c_author}] {c_txt}")
        if cmt_lines:
            parts.append("【HN 高互动评论】\n" + "\n".join(cmt_lines))
    except Exception as exc:
        logger.debug("HN item fetch failed %s: %s", object_id, exc)
    if orig_url and "news.ycombinator.com" not in orig_url:
        if "kaggle.com" in orig_url:
            m = re.search(r"/discussion/(\d+)", orig_url)
            if m and KAGGLE_TOKEN_PATH.exists():
                tok = KAGGLE_TOKEN_PATH.read_text(encoding="utf-8").strip()
                if tok:
                    try:
                        kd = fetch_kaggle_discussion_digest(int(m.group(1)), tok, max_chars=2600)
                        if kd:
                            parts.append("【原 Kaggle 讨论帖摘录】\n" + kd)
                    except Exception:
                        pass
        else:
            page_txt = fetch_webpage_digest(orig_url, max_chars=2000)
            if page_txt:
                parts.append("【原文链接摘录】\n" + page_txt)
    return _clean_whitespace("\n\n".join(parts), max_chars)


def fetch_arxiv_html_digest(arxiv_url: str, max_chars: int = 5800) -> str:
    """Fetch arXiv HTML paper text (Abstract + Intro + Method + Results numbers)."""
    m = re.search(r"arxiv\.org/(?:abs|pdf|html)/([0-9]{4}\.[0-9]{4,5}(?:v\d+)?)", arxiv_url)
    if not m:
        return ""
    aid = m.group(1)
    html_url = f"https://arxiv.org/html/{aid}"
    try:
        raw = fetch_bytes(html_url, timeout=22, retries=1)
    except Exception as exc:
        logger.debug("arXiv HTML unavailable for %s: %s", aid, exc)
        return ""
    text = raw.decode("utf-8", errors="replace")
    if "<article" not in text:
        return ""
    # Focus on <article> body and strip references/scripts/styles/svg
    m_art = re.search(r"<article[^>]*>(.*)</article>", text, re.S | re.I)
    body = m_art.group(1) if m_art else text
    body = re.sub(r"<(script|style|svg|math|figure|nav|footer)[^>]*>.*?</\1>", " ", body, flags=re.S | re.I)
    body = re.sub(r'<section[^>]*id="bib"[^>]*>.*</section>', " ", body, flags=re.S | re.I)
    body = re.sub(r"<h([1-4])[^>]*>", "\n\n## ", body, flags=re.I)
    body = re.sub(r"</h[1-4]>", "\n", body, flags=re.I)
    body = re.sub(r"</p\s*>|<br\s*/?>|</li\s*>", "\n", body, flags=re.I)
    body = re.sub(r"<[^>]+>", " ", body)
    body = html.unescape(body)
    body = re.sub(r"[ \t]+", " ", body)
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    if len(body) < 400:
        return ""
    # Keep first chunk (Abstract/Intro/Method) + snippet of Experiments/Results if present
    if len(body) <= max_chars:
        return body
    head = body[: int(max_chars * 0.65)]
    exp_match = re.search(r"##\s*(?:\d+\.?\s*)?(?:Experiments?|Results?|Evaluation|Empirical)", body[len(head) :], re.I)
    if exp_match:
        pos = len(head) + exp_match.start()
        tail = body[pos : pos + int(max_chars * 0.35)]
        return head.rstrip() + "\n\n...\n\n" + tail.strip()
    return head.rstrip() + "…"


def _parse_captions_xml_or_json(raw: bytes) -> str:
    s = raw.decode("utf-8", errors="replace").strip()
    if not s:
        return ""
    if s.startswith("{"):
        try:
            data = json.loads(s)
            segs: list[str] = []
            for ev in data.get("events") or []:
                for sg in ev.get("segs") or []:
                    utf8 = sg.get("utf8")
                    if utf8 and utf8.strip():
                        segs.append(utf8.strip())
            return _clean_whitespace(" ".join(segs), 3500)
        except Exception:
            return ""
    # XML timedtext
    texts = re.findall(r"<text[^>]*>(.*?)</text>", s, re.S)
    if texts:
        return _clean_whitespace(" ".join(html.unescape(t) for t in texts), 3500)
    return ""


def fetch_youtube_digest(video_url: str, max_chars: int = 5000) -> tuple[str, int]:
    """Fetch full YouTube video metadata, full description, and captions when accessible.

    Returns (digest_text, length_seconds). Returns ("", 0) on error.
    """
    if "/shorts/" in video_url:
        return "", 0
    try:
        raw = fetch_bytes(
            video_url,
            timeout=20,
            retries=1,
            headers={"Accept-Language": "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7"},
        )
    except Exception as exc:
        logger.debug("YouTube watch page failed %s: %s", video_url, exc)
        return "", 0

    page = raw.decode("utf-8", errors="replace")
    m = re.search(r"ytInitialPlayerResponse\s*=\s*(\{.*?\});\s*(?:var|</script>)", page, re.S)
    if not m:
        return "", 0
    try:
        pr = json.loads(m.group(1))
    except Exception:
        return "", 0

    vd = pr.get("videoDetails") or {}
    length_sec = int(vd.get("lengthSeconds") or 0)
    title = str(vd.get("title") or "").strip()
    author = str(vd.get("author") or "").strip()
    views = str(vd.get("viewCount") or "").strip()
    desc = str(vd.get("shortDescription") or "").strip()

    parts = [
        f"视频标题：{title}",
        f"频道：{author} | 时长：{length_sec // 60}分{length_sec % 60}秒 | 播放量：{views}",
    ]
    if desc:
        parts.append("【完整视频简介与章节】\n" + _clean_whitespace(desc, 2600))

    # Try fetching preferred language caption track (zh -> en -> first non-asr)
    tracks = ((pr.get("captions") or {}).get("playerCaptionsTracklistRenderer") or {}).get("captionTracks") or []
    preferred: list[dict[str, Any]] = []
    for lang_prefix in ("zh-Hans", "zh-CN", "zh", "en"):
        preferred.extend(t for t in tracks if str(t.get("languageCode") or "").startswith(lang_prefix))
    if not preferred and tracks:
        preferred = tracks[:1]
    for tr in preferred[:2]:
        bu = str(tr.get("baseUrl") or "").strip()
        if not bu:
            continue
        try:
            cap_raw = fetch_bytes(bu + "&fmt=json3", timeout=10, retries=0)
            cap_text = _parse_captions_xml_or_json(cap_raw)
            if len(cap_text) > 120:
                parts.append("【视频字幕/口播摘录】\n" + cap_text)
                break
        except Exception:
            continue

    return _clean_whitespace("\n\n".join(parts), max_chars), length_sec


def fetch_webpage_digest(url: str, max_chars: int = 5000) -> str:
    """Fetch readable body text from an open public article URL."""
    if any(skip in url for skip in ("youtube.com", "youtu.be", "news.google.com/rss/articles/", "kaggle.com")):
        return ""
    try:
        raw = fetch_bytes(url, timeout=16, retries=1)
    except Exception:
        return ""
    text = raw.decode("utf-8", errors="replace")
    if len(text) < 500:
        return ""
    # Skip obvious login/CAPTCHA walls
    low = text[:4000].lower()
    if any(w in low for w in ("cf-browser-verification", "just a moment...", "recaptcha", "hcaptcha")):
        return ""
    m_art = re.search(r"<article[^>]*>(.*?)</article>", text, re.S | re.I) or re.search(
        r"<main[^>]*>(.*?)</main>", text, re.S | re.I
    )
    body = m_art.group(1) if m_art else text
    body = re.sub(r"<(script|style|nav|footer|header|aside|svg|form)[^>]*>.*?</\1>", " ", body, flags=re.S | re.I)
    body = re.sub(r"</p\s*>|<br\s*/?>|</h[1-6]>|</li\s*>", "\n", body, flags=re.I)
    body = re.sub(r"<[^>]+>", " ", body)
    cleaned = _clean_whitespace(body, max_chars)
    if len(cleaned) < 250:
        return ""
    return cleaned


def enrich_entry_for_distill(
    column_key: str,
    entry: RawEntry,
    *,
    kaggle_token_path: Path = KAGGLE_TOKEN_PATH,
) -> str:
    """Fetch deep source body right before Stage 2 distillation so only winners pay network cost."""
    extra = entry.extra or {}
    chunks: list[str] = []

    if column_key == "kaggle":
        token = kaggle_token_path.read_text(encoding="utf-8").strip() if kaggle_token_path.exists() else ""
        kind = str(extra.get("kind") or "")
        if kind == "discussion" and token:
            tid = int(extra.get("topic_id") or 0)
            if not tid:
                m = re.search(r"/discussion/(\d+)", entry.url)
                tid = int(m.group(1)) if m else 0
            if tid:
                try:
                    disc_text = fetch_kaggle_discussion_digest(tid, token, max_chars=6200)
                    if disc_text:
                        chunks.append(disc_text)
                except Exception as exc:
                    logger.warning("Failed fetching Kaggle discussion %s: %s", tid, exc)
        elif kind == "competition" and token:
            slug = str(extra.get("slug") or "")
            if slug:
                try:
                    tdata = kaggle_get_json(
                        f"https://www.kaggle.com/api/v1/competitions/{slug}/topics?sortBy=hot&page=1",
                        token,
                        timeout=20,
                        retries=1,
                    )
                    time.sleep(0.3)
                    topics = [t for t in ((tdata.get("topics") if isinstance(tdata, dict) else []) or []) if not t.get("isSticky")][:3]
                    for tp in topics:
                        tid = int(tp.get("id") or 0)
                        if not tid:
                            continue
                        try:
                            td = fetch_kaggle_discussion_digest(tid, token, max_chars=1800)
                            if td:
                                chunks.append(td)
                        except Exception:
                            continue
                except Exception as exc:
                    logger.warning("Failed fetching competition discussions for %s: %s", slug, exc)
        elif kind == "hn":
            oid = str(extra.get("object_id") or "")
            orig_url = str(extra.get("orig_url") or "")
            hn_text = _fetch_hn_discussion_digest(oid, orig_url=orig_url, max_chars=5800)
            if hn_text:
                chunks.append(hn_text)
        elif kind == "youtube" or "youtube.com/watch" in entry.url:
            yt_text, _ = fetch_youtube_digest(entry.url, max_chars=5200)
            if yt_text:
                chunks.append(yt_text)

    elif column_key == "rsi":
        if "arxiv.org/" in entry.url:
            paper_text = fetch_arxiv_html_digest(entry.url, max_chars=5800)
            if paper_text:
                chunks.append("【arXiv 论文正文摘录】\n" + paper_text)
        else:
            page_text = fetch_webpage_digest(entry.url, max_chars=5000)
            if page_text:
                chunks.append("【原文正文摘录】\n" + page_text)
        # Also keep the rich RSS description from egguo / aprilvkuo if available
        if extra.get("full_summary"):
            chunks.append("【精选摘要全文】\n" + str(extra["full_summary"])[:2200])

    elif column_key == "sidehustle":
        full_summary = str(extra.get("full_summary") or "").strip()
        is_podcast = bool(
            extra.get("is_podcast")
            or "xiaoyuzhoufm.com/episode/" in entry.url
            or "startupsfortherestofus.com/episodes/" in entry.url
        )
        if "youtube.com/watch" in entry.url:
            yt_text, length_sec = fetch_youtube_digest(entry.url, max_chars=5200)
            if yt_text:
                chunks.append(yt_text)
        elif is_podcast:
            dur = str(extra.get("duration") or "").strip()
            if dur:
                chunks.append(f"播客时长：{dur}")
            if full_summary:
                chunks.append("【播客 Show Notes 与章节详情】\n" + full_summary[:6000])
            # Only fetch webpage if RSS show notes are thin and URL is not Xiaoyuzhou SPA shell.
            if len(full_summary) < 1200 and "xiaoyuzhoufm.com" not in entry.url:
                page_text = fetch_webpage_digest(entry.url, max_chars=5000)
                if page_text:
                    chunks.append("【节目网页正文摘录】\n" + page_text)
        else:
            page_text = fetch_webpage_digest(entry.url, max_chars=5800)
            if page_text:
                chunks.append("【原文正文摘录】\n" + page_text)
            if full_summary and len(full_summary) >= 400 and (not page_text or len(full_summary) > len(page_text)):
                chunks.append("【RSS 正文全文】\n" + full_summary[:6000])

    if not chunks:
        return (str(extra.get("full_summary") or "") or entry.summary)[:6000]
    if extra.get("full_summary") and any("Show Notes" in c or "RSS 正文全文" in c for c in chunks):
        combined = "\n\n".join(chunks)
    else:
        combined = entry.summary[:800] + "\n\n" + "\n\n".join(chunks)
    return _clean_whitespace(combined, 6800)
