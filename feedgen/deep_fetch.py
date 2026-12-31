"""Deep content fetchers: Kaggle discussions & comments, arXiv HTML papers, YouTube videos, and open articles."""

from __future__ import annotations

import html
import json
import logging
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

from .config import KAGGLE_TOKEN_PATH, SITE_URL
from .http_client import fetch_bytes, fetch_bytes_with_meta, fetch_json, kaggle_get_json
from .rss_parser import RawEntry, strip_html

logger = logging.getLogger(__name__)

MAX_PAPER_FIGURES = 2
MAX_FIGURE_BYTES = 2_500_000  # 2.5 MB hard cap
_MIN_RASTER_BYTES = 1024
_MIN_SVG_BYTES = 350
_ALLOWED_IMG_TYPES = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/svg+xml": ".svg",
}
_EXT_ALLOWLIST = {".png", ".jpg", ".jpeg", ".webp", ".svg"}
_SKIP_IMG_RE = re.compile(r"(icon|logo|badge|avatar|emoji|math|inline|spinner|pixel|button|\.gif(?:\?|$))", re.I)
_SKIP_CAPTION_PREFIX_RE = re.compile(r"^\s*(?:table|algorithm|listing|equation)\s*\d*", re.I)
_FIG_PRIORITY_KW_RE = re.compile(
    r"\b(overview|architecture|framework|pipeline|method|workflow|diagram|system|paradigm|loop|harness|agent|flowchart|illustration)\b",
    re.I,
)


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


def extract_arxiv_id(url: str, *, strip_version: bool = False) -> str:
    """Extract canonical arXiv identifier (e.g. 2612.48731 or 2612.48731v1) from URL."""
    m = re.search(r"arxiv\.org/(?:abs|pdf|html)/([0-9]{4}\.[0-9]{4,5}(?:v\d+)?)", url or "")
    if not m:
        return ""
    aid = m.group(1)
    if strip_version:
        aid = re.sub(r"v\d+$", "", aid)
    return aid


def sanitize_asset_filename(arxiv_id: str, fig_index: int, ext: str) -> str:
    """Build a traversal-free filename under docs/assets/papers/."""
    safe_id = re.sub(r"[^0-9.]", "", arxiv_id or "") or "paper"
    safe_id = safe_id.strip(".") or "paper"
    idx = max(1, int(fig_index))
    safe_ext = (ext or "").lower()
    if safe_ext == ".jpeg":
        safe_ext = ".jpg"
    if safe_ext not in _EXT_ALLOWLIST:
        safe_ext = ".png"
    return f"{safe_id}-fig{idx}{safe_ext}"


def _detect_image_ext(data: bytes, content_type: str, img_url: str) -> str:
    """Validate image magic bytes and/or Content-Type so HTML error pages never slip in."""
    if not data:
        return ""
    ct = (content_type or "").split(";", 1)[0].strip().lower()
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    head_txt = data[:1024].decode("utf-8", errors="ignore").lstrip().lower()
    if ("<svg" in head_txt) and ("<html" not in head_txt) and ("<!doctype html" not in head_txt):
        return ".svg"
    if ct in _ALLOWED_IMG_TYPES and ("<html" not in head_txt):
        return _ALLOWED_IMG_TYPES[ct]
    # Reject unknown binary or HTML payload
    return ""


def parse_arxiv_figure_candidates(html_text: str, base_url: str, max_figures: int = MAX_PAPER_FIGURES) -> list[dict[str, str]]:
    """Parse arXiv/ar5iv HTML <figure> blocks and pick 1-2 highest-signal figures."""
    if not html_text:
        return []
    m_base = re.search(r'<base[^>]+href=["\']([^"\']+)["\']', html_text, re.I)
    resolve_base = m_base.group(1).strip() if m_base else base_url
    figs = re.findall(r"<figure[^>]*>.*?</figure>", html_text, re.S | re.I)
    candidates: list[tuple[int, int, dict[str, str]]] = []
    seen_urls: set[str] = set()

    for orig_idx, fig_html in enumerate(figs):
        # Extract caption text first to skip Table/Algorithm figures
        m_cap = re.search(r"<figcaption[^>]*>(.*?)</figcaption>", fig_html, re.S | re.I)
        cap_raw = m_cap.group(1) if m_cap else ""
        cap_txt = re.sub(r"<[^>]+>", " ", cap_raw)
        cap_txt = html.unescape(re.sub(r"\s+", " ", cap_txt)).strip()
        if len(cap_txt) > 360:
            cap_txt = cap_txt[:359].rstrip() + "…"
        if cap_txt and _SKIP_CAPTION_PREFIX_RE.match(cap_txt):
            continue

        img_tags = re.findall(r"<img\b[^>]*>", fig_html, re.I)
        obj_tags = re.findall(r"<object\b[^>]*>", fig_html, re.I)
        media_tags = [(t, r'\b(?:src|data-src)=["\']([^"\']+)["\']') for t in img_tags] + [
            (t, r'\bdata=["\']([^"\']+)["\']') for t in obj_tags
        ]
        if not media_tags:
            continue
        chosen_src = ""
        for tag, attr_re in media_tags:
            m_src = re.search(attr_re, tag, re.I)
            if not m_src:
                continue
            src = html.unescape(m_src.group(1).strip())
            if not src or src.startswith("data:"):
                continue
            if _SKIP_IMG_RE.search(src) or _SKIP_IMG_RE.search(tag):
                continue
            # Skip tiny explicit icon dimensions
            m_w = re.search(r'\bwidth=["\']?(\d+)', tag, re.I)
            m_h = re.search(r'\bheight=["\']?(\d+)', tag, re.I)
            if (m_w and int(m_w.group(1)) < 80) or (m_h and int(m_h.group(1)) < 80):
                continue
            # Prefer raster/svg image formats over weird assets
            clean_path = src.split("?", 1)[0].lower()
            if "." in clean_path.rsplit("/", 1)[-1]:
                ext = "." + clean_path.rsplit(".", 1)[-1]
                if ext not in _EXT_ALLOWLIST:
                    continue
            chosen_src = src
            break
        if not chosen_src:
            continue

        full_url = urljoin(resolve_base, chosen_src)
        if not full_url.startswith(("http://", "https://")) or full_url in seen_urls:
            continue
        seen_urls.add(full_url)

        score = 0
        if re.search(r"\bfig(?:ure)?\.?\s*1\b", cap_txt, re.I):
            score += 50
        elif re.search(r"\bfig(?:ure)?\.?\s*2\b", cap_txt, re.I):
            score += 20
        if _FIG_PRIORITY_KW_RE.search(cap_txt):
            score += 30
        if len(cap_txt) >= 30:
            score += 10
        if orig_idx == 0:
            score += 5
        candidates.append((score, -orig_idx, {"img_url": full_url, "orig_caption": cap_txt, "orig_idx": str(orig_idx)}))

    candidates.sort(key=lambda t: (t[0], t[1]), reverse=True)
    picked = [item for _, _, item in candidates[:max_figures]]
    picked.sort(key=lambda d: int(d["orig_idx"]))
    return [{"img_url": d["img_url"], "orig_caption": d["orig_caption"]} for d in picked]


def _extract_article_text_from_arxiv_html(text: str, max_chars: int) -> str:
    if "<article" not in text:
        return ""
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
    if len(body) <= max_chars:
        return body
    head = body[: int(max_chars * 0.65)]
    exp_match = re.search(r"##\s*(?:\d+\.?\s*)?(?:Experiments?|Results?|Evaluation|Empirical)", body[len(head) :], re.I)
    if exp_match:
        pos = len(head) + exp_match.start()
        tail = body[pos : pos + int(max_chars * 0.35)]
        return head.rstrip() + "\n\n...\n\n" + tail.strip()
    return head.rstrip() + "…"


def fetch_arxiv_html_and_figures(
    arxiv_url: str,
    *,
    assets_dir: Path | None = None,
    max_chars: int = 5800,
    max_figures: int = MAX_PAPER_FIGURES,
) -> tuple[str, list[dict[str, str]]]:
    """Fetch arXiv HTML (with ar5iv fallback), return (paper_digest, downloaded_figures)."""
    raw_aid = extract_arxiv_id(arxiv_url, strip_version=False)
    clean_aid = extract_arxiv_id(arxiv_url, strip_version=True)
    if not raw_aid:
        return "", []

    html_text = ""
    used_base_url = ""
    for candidate_url in (
        f"https://arxiv.org/html/{raw_aid}",
        f"https://ar5iv.labs.arxiv.org/html/{clean_aid}",
    ):
        try:
            raw = fetch_bytes(candidate_url, timeout=22, retries=1)
            decoded = raw.decode("utf-8", errors="replace")
            if "<article" in decoded or "<figure" in decoded:
                html_text = decoded
                used_base_url = candidate_url
                break
        except Exception as exc:
            logger.debug("arXiv HTML unavailable at %s: %s", candidate_url, exc)
            continue

    if not html_text:
        return "", []

    digest = _extract_article_text_from_arxiv_html(html_text, max_chars=max_chars)
    figures_out: list[dict[str, str]] = []
    if assets_dir is not None and max_figures > 0:
        fig_candidates = parse_arxiv_figure_candidates(html_text, used_base_url, max_figures=max_figures)
        if fig_candidates:
            assets_dir.mkdir(parents=True, exist_ok=True)
            saved_idx = 0
            for cand in fig_candidates:
                if saved_idx >= max_figures:
                    break
                try:
                    img_bytes, content_type = fetch_bytes_with_meta(cand["img_url"], timeout=18, retries=1)
                except Exception as exc:
                    logger.debug("Figure download failed for %s: %s", cand["img_url"], exc)
                    continue
                if len(img_bytes) > MAX_FIGURE_BYTES:
                    logger.info("Skipping oversized figure (%d bytes): %s", len(img_bytes), cand["img_url"])
                    continue
                ext = _detect_image_ext(img_bytes, content_type, cand["img_url"])
                if not ext:
                    logger.debug("Skipping non-image figure payload (%s): %s", content_type, cand["img_url"])
                    continue
                min_size = _MIN_SVG_BYTES if ext == ".svg" else _MIN_RASTER_BYTES
                if len(img_bytes) < min_size:
                    continue
                saved_idx += 1
                fname = sanitize_asset_filename(clean_aid, saved_idx, ext)
                out_path = assets_dir / fname
                out_path.write_bytes(img_bytes)
                figures_out.append(
                    {
                        "filename": fname,
                        "url": f"{SITE_URL}/assets/papers/{fname}",
                        "orig_caption": cand["orig_caption"],
                        "caption_zh": "",
                    }
                )
    return digest, figures_out


def fetch_arxiv_html_digest(arxiv_url: str, max_chars: int = 5800) -> str:
    """Fetch arXiv HTML paper text (Abstract + Intro + Method + Results numbers)."""
    digest, _ = fetch_arxiv_html_and_figures(arxiv_url, assets_dir=None, max_chars=max_chars)
    return digest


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
    assets_dir: Path | None = None,
    figures_out: list[dict[str, str]] | None = None,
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
            paper_text, figs = fetch_arxiv_html_and_figures(
                entry.url,
                assets_dir=assets_dir,
                max_chars=5800,
                max_figures=MAX_PAPER_FIGURES,
            )
            if figs and figures_out is not None:
                figures_out.extend(figs)
            if paper_text:
                chunks.append("【arXiv 论文正文摘录】\n" + paper_text)
            if figs:
                cap_lines = [f"- 图 {i+1} 原图注：{f['orig_caption'] or '（无原图注）'}" for i, f in enumerate(figs)]
                chunks.append("【已提取原论文关键配图】\n" + "\n".join(cap_lines))
        else:
            page_text = fetch_webpage_digest(entry.url, max_chars=5000)
            if page_text:
                chunks.append("【原文正文摘录】\n" + page_text)
        # Also keep the rich RSS / HF Daily Papers metadata summary if available
        if extra.get("full_summary"):
            chunks.append("【来源元数据与摘要】\n" + str(extra["full_summary"])[:2200])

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
