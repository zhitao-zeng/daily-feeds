"""Deep content fetchers: Kaggle notebooks, arXiv HTML papers, YouTube videos, and open articles."""

from __future__ import annotations

import html
import json
import logging
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .config import KAGGLE_TOKEN_PATH
from .http_client import fetch_bytes, kaggle_get_json
from .rss_parser import RawEntry, strip_html

logger = logging.getLogger(__name__)


def _clean_whitespace(text: str, max_chars: int) -> str:
    text = html.unescape(text or "")
    text = re.sub(r"[ \t\r]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) > max_chars:
        text = text[: max_chars - 1].rstrip() + "…"
    return text


def _extract_ipynb_text(raw_source: str, max_chars: int = 4500) -> str:
    """Extract Markdown notes + key code lines (models/imports/CV/scores) from .ipynb or .py source."""
    if not raw_source:
        return ""
    stripped = raw_source.strip()
    md_parts: list[str] = []
    code_highlights: list[str] = []

    if stripped.startswith("{") and '"cells"' in stripped:
        try:
            nb = json.loads(stripped)
            for cell in nb.get("cells") or []:
                ctype = cell.get("cell_type")
                src = cell.get("source") or ""
                if isinstance(src, list):
                    src = "".join(str(x) for x in src)
                else:
                    src = str(src)
                src = src.strip()
                if not src:
                    continue
                if ctype == "markdown":
                    md_parts.append(src[:900])
                elif ctype == "code":
                    for line in src.splitlines():
                        ls = line.strip()
                        if not ls or ls.startswith("#!") or len(ls) > 220:
                            continue
                        if re.search(
                            r"(^import |^from |class \w+|def \w+|XGB|LGBM|CatBoost|Transformer|AutoModel|Lora|Torch|Optuna|Stratified|KFold|GroupKFold|Tfidf|Logistic|Ridge|RandomForest|score|cv|loss|lr|epoch|batch|model_name|MODEL|PROMPT|seed|print\(f|submission|verify|circuit|t_count|depth|gate|simu|anneal|mcts|beam|search)",
                            ls,
                            re.IGNORECASE,
                        ):
                            code_highlights.append(ls)
        except Exception:
            return _clean_whitespace(stripped, max_chars)
    else:
        for line in stripped.splitlines():
            ls = line.strip()
            if ls and len(ls) <= 220:
                code_highlights.append(ls)

    sections: list[str] = []
    if md_parts:
        sections.append("【Notebook Markdown 说明】\n" + "\n".join(md_parts)[: max_chars // 2])
    if code_highlights:
        # Deduplicate while preserving order
        seen_l: set[str] = set()
        uniq: list[str] = []
        for l in code_highlights:
            if l not in seen_l:
                seen_l.add(l)
                uniq.append(l)
        sections.append("【关键代码与模型/指标线索】\n" + "\n".join(uniq[:80]))
    return _clean_whitespace("\n\n".join(sections), max_chars)


def pull_kaggle_notebook_digest(ref: str, token: str, max_chars: int = 4500) -> str:
    """Pull a public Kaggle notebook via REST API and extract readable technical content."""
    if "/" not in ref:
        return ""
    user, slug = ref.split("/", 1)
    url = f"https://www.kaggle.com/api/v1/kernels/pull?userName={quote(user)}&kernelSlug={quote(slug)}"
    data = kaggle_get_json(url, token, timeout=25, retries=1)
    blob = data.get("blob") or {}
    source = str(blob.get("source") or blob.get("sourceNullable") or "")
    return _extract_ipynb_text(source, max_chars=max_chars)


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
    kaggle_top_kernels_by_slug: dict[str, list[dict[str, Any]]] | None = None,
) -> str:
    """Fetch deep source body right before Stage 2 distillation so only winners pay network cost."""
    extra = entry.extra or {}
    chunks: list[str] = []

    if column_key == "kaggle":
        token = kaggle_token_path.read_text(encoding="utf-8").strip() if kaggle_token_path.exists() else ""
        kind = extra.get("kind", "")
        if token and kind == "kernel":
            ref = str(extra.get("ref") or "")
            if not ref and "/code/" in entry.url:
                ref = entry.url.split("/code/", 1)[1].strip("/")
            if ref:
                try:
                    nb_text = pull_kaggle_notebook_digest(ref, token, max_chars=5200)
                    if nb_text:
                        chunks.append(nb_text)
                except Exception as exc:
                    logger.warning("Failed pulling Kaggle kernel %s: %s", ref, exc)
        elif token and kind in ("competition", "leaderboard"):
            slug = str(extra.get("slug") or "")
            top_k = (kaggle_top_kernels_by_slug or {}).get(slug, [])[:3]
            for k in top_k:
                ref = str(k.get("ref") or "")
                title = str(k.get("title") or ref)
                votes = k.get("totalVotes") or 0
                author = k.get("author") or ""
                if not ref:
                    continue
                try:
                    nb_text = pull_kaggle_notebook_digest(ref, token, max_chars=1800)
                    if nb_text:
                        chunks.append(f"=== 高赞公开方案：{title} (作者: {author}, {votes}赞, {ref}) ===\n{nb_text}")
                except Exception as exc:
                    logger.warning("Failed pulling comp notebook %s: %s", ref, exc)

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
