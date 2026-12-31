"""Fault-isolated public source fetchers for all three columns."""

from __future__ import annotations

import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .config import KAGGLE_TOKEN_PATH
from .http_client import fetch_bytes, fetch_json, kaggle_get_json
from .rss_parser import RawEntry, parse_datetime, parse_feed, strip_html
from .sources import (
    ARXIV_EXCLUDE_KEYWORDS,
    ARXIV_RSI_FEED,
    ARXIV_STRONG_KEYWORDS,
    HF_DAILY_PAPERS_URL,
    HN_KAGGLE_URL,
    HN_SHOW_HN_URL,
    KAGGLE_BASE_COMPETITIONS,
    KAGGLE_DISCUSSION_NOISE_RE,
    KAGGLE_PRODUCT_ANNOUNCEMENTS_FORUM,
    KAGGLE_YOUTUBE_FEED,
    RSI_BLOG_PREFILTER_RE,
    RSI_PREFILTER_SOURCES,
    RSI_RSS_FEEDS,
    SIDEHUSTLE_RSS_FEEDS,
    SIDEHUSTLE_YOUTUBE_FEEDS,
)
from .state import item_fingerprint

logger = logging.getLogger(__name__)

_KAGGLE_NOISE_RE = re.compile(KAGGLE_DISCUSSION_NOISE_RE, re.I)
_KAGGLE_HIGH_SIGNAL_RE = re.compile(
    r"(leak|bug|rule|allowed|ban|clarif|metric|grader|shake|overfit|generaliz|"
    r"deadline|disqualif|sunset|announc|eval|queue|disk|timeout|limit|postmortem|lesson|why|weird|inconsist)",
    re.I,
)


@dataclass
class FetchResult:
    entries: list[RawEntry] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    sources_ok: int = 0
    sources_failed: int = 0
    meta: dict[str, Any] = field(default_factory=dict)


def _comp_slug(comp: dict[str, Any]) -> str:
    ref = str(comp.get("ref") or comp.get("url") or comp.get("urlNullable") or "").strip()
    if "/" in ref:
        return ref.rstrip("/").split("/")[-1]
    return ref


def _is_cash_prize(reward: str) -> bool:
    r = (reward or "").lower()
    if not r or r in ("knowledge", "kudos", "swag"):
        return False
    return any(tok in r for tok in ("usd", "$", "eur", "£", "000"))


def _safe_comp_dict(comp: dict[str, Any]) -> dict[str, Any]:
    """Keep strictly public competition fields; never copy userRank*/userTeam* personal data."""
    slug = _comp_slug(comp)
    url = f"https://www.kaggle.com/competitions/{slug}"
    return {
        "slug": slug,
        "title": str(comp.get("title") or comp.get("titleNullable") or slug).strip(),
        "url": url,
        "category": str(comp.get("category") or comp.get("categoryNullable") or "").strip(),
        "reward": str(comp.get("reward") or comp.get("rewardNullable") or "").strip(),
        "team_count": comp.get("teamCount") or 0,
        "deadline": str(comp.get("deadline") or "")[:10],
        "enabled_date": str(comp.get("enabledDate") or comp.get("enabledDateNullable") or "")[:10],
        "description": strip_html(str(comp.get("description") or comp.get("descriptionNullable") or ""), 280),
        "organization": str(comp.get("organizationName") or comp.get("organizationNameNullable") or "").strip(),
        "metric": str(comp.get("evaluationMetric") or comp.get("evaluationMetricNullable") or "").strip(),
    }


def _is_noisy_kaggle_topic(title: str, is_sticky: bool = False) -> bool:
    t = (title or "").strip()
    if not t:
        return True
    # Keep bug reports, rule clarifications, and announcements even if they mention "team merge".
    is_bug_or_rule = bool(re.search(r"(\[bug|bug\s+report|rule|clarif|cap\s+.*dropped|limit\s+changed|allowed)", t, re.I))
    if not is_bug_or_rule and _KAGGLE_NOISE_RE.search(t):
        return True
    if is_sticky and not _KAGGLE_HIGH_SIGNAL_RE.search(t):
        return True
    return False


def _topic_heat_score(votes: int, comments: int, title: str, last_dt: datetime | None, now_utc: datetime) -> float:
    base = votes * 2.0 + comments * 3.0
    if _KAGGLE_HIGH_SIGNAL_RE.search(title or ""):
        base += 14.0
    if last_dt is not None:
        age_days = max(0.0, (now_utc - last_dt).total_seconds() / 86400.0)
        recency = max(0.0, 20.0 - age_days * 1.2)
        base += recency
    return base


def _kaggle_topic_url(raw_url: str, topic_id: int) -> str:
    u = (raw_url or "").strip()
    if u.startswith("http"):
        return u
    if u.startswith("/"):
        return f"https://www.kaggle.com{u}"
    return f"https://www.kaggle.com/discussions/general/{topic_id}"


def fetch_kaggle_candidates(token_path: Path = KAGGLE_TOKEN_PATH, seen: set[str] | None = None) -> FetchResult:
    """Fetch Kaggle community discussions, host/platform announcements, and open community debates.

    Strictly avoids pulling .ipynb Notebook source code or solver implementations.
    """
    res = FetchResult()
    seen_set = seen or set()
    now_utc = datetime.now(timezone.utc)
    cutoff_topics = now_utc - timedelta(days=45)
    cutoff_announcements = now_utc - timedelta(days=90)
    cutoff_hn = now_utc - timedelta(days=180)
    cutoff_yt = now_utc - timedelta(days=60)

    token = token_path.read_text(encoding="utf-8").strip() if token_path.exists() else ""
    if not token:
        res.errors.append(f"Kaggle token missing or empty: {token_path}")
        res.sources_failed += 1

    def _kget(url: str) -> Any:
        data = kaggle_get_json(url, token, timeout=25, retries=2)
        time.sleep(0.1)
        return data

    comps_by_slug: dict[str, dict[str, Any]] = {}
    tracked_slugs: list[str] = list(KAGGLE_BASE_COMPETITIONS)
    seen_topic_ids: set[int] = set()
    topic_entries: list[RawEntry] = []
    hot_titles_by_slug: dict[str, list[str]] = {}

    if token:
        # 1. Active & newly launched Featured/Research cash-prize competitions (parallel meta overview)
        def _fetch_comp_list(sort_by: str) -> tuple[str, list[dict[str, Any]], str | None]:
            url = f"https://www.kaggle.com/api/v1/competitions/list?sortBy={sort_by}&page=1"
            try:
                data = _kget(url)
                items = [
                    _safe_comp_dict(raw)
                    for raw in (data[:20] if isinstance(data, list) else [])
                    if isinstance(raw, dict)
                ]
                return sort_by, [sc for sc in items if sc["slug"]], None
            except Exception as exc:
                return sort_by, [], str(exc)

        with ThreadPoolExecutor(max_workers=2) as pool:
            comp_results = list(pool.map(_fetch_comp_list, ("recentlyCreated", "prize")))
        for sort_by, items, err in comp_results:
            if err:
                res.errors.append(f"kaggle competitions ({sort_by}): {err}")
                res.sources_failed += 1
                continue
            for sc in items:
                comps_by_slug[sc["slug"]] = sc
            res.sources_ok += 1

        for sc in comps_by_slug.values():
            cat = sc["category"]
            if cat in ("Featured", "Research") and _is_cash_prize(sc["reward"]):
                if sc["slug"] not in tracked_slugs and len(tracked_slugs) < 10:
                    tracked_slugs.append(sc["slug"])

    # 2–4 & 6–7: Fetch all Kaggle per-competition topics, global hot topics,
    # official announcements, HN debates, and Kaggle YouTube RSS in parallel.
    def _fetch_comp_topics(slug: str) -> tuple[str, str, Any, str | None]:
        comp_info = comps_by_slug.get(slug, {"slug": slug, "title": slug})
        comp_title = str(comp_info.get("title") or slug).strip()
        try:
            t_url = f"https://www.kaggle.com/api/v1/competitions/{slug}/topics?sortBy=hot&page=1"
            return slug, comp_title, _kget(t_url), None
        except Exception as exc:
            return slug, comp_title, None, str(exc)

    def _fetch_global_topics() -> tuple[Any, str | None]:
        try:
            g_url = "https://www.kaggle.com/api/v1/discussions/topics/list?category=competitions&sortBy=hot&pageSize=20"
            return _kget(g_url), None
        except Exception as exc:
            return None, str(exc)

    def _fetch_announcements() -> tuple[Any, str | None]:
        try:
            a_url = (
                "https://www.kaggle.com/api/v1/discussions/topics/list"
                f"?forumSlug={KAGGLE_PRODUCT_ANNOUNCEMENTS_FORUM}&sortBy=new&pageSize=8"
            )
            return _kget(a_url), None
        except Exception as exc:
            return None, str(exc)

    def _fetch_hn_kaggle() -> tuple[Any, str | None]:
        try:
            return fetch_json(HN_KAGGLE_URL, timeout=18, retries=1), None
        except Exception as exc:
            return None, str(exc)

    def _fetch_kaggle_yt() -> tuple[bytes | None, str | None]:
        _, yt_url = KAGGLE_YOUTUBE_FEED
        try:
            return fetch_bytes(yt_url, timeout=18, retries=1), None
        except Exception as exc:
            return None, str(exc)

    with ThreadPoolExecutor(max_workers=6) as pool:
        comp_topic_futs = [pool.submit(_fetch_comp_topics, slug) for slug in tracked_slugs] if token else []
        global_fut = pool.submit(_fetch_global_topics) if token else None
        ann_fut = pool.submit(_fetch_announcements) if token else None
        hn_fut = pool.submit(_fetch_hn_kaggle)
        yt_fut = pool.submit(_fetch_kaggle_yt)

        # Collect in deterministic submission order on main thread (no shared mutation in workers).
        for fut in comp_topic_futs:
            slug, comp_title, tdata, err = fut.result()
            if err:
                res.errors.append(f"kaggle topics ({slug}): {err}")
                res.sources_failed += 1
                continue
            topics = tdata.get("topics") if isinstance(tdata, dict) else []
            slug_titles: list[str] = []
            for tp in (topics or [])[:15]:
                if not isinstance(tp, dict):
                    continue
                tid = int(tp.get("id") or 0)
                title = str(tp.get("title") or "").strip()
                is_sticky = bool(tp.get("isSticky"))
                if not tid or tid in seen_topic_ids or _is_noisy_kaggle_topic(title, is_sticky=is_sticky):
                    continue
                votes = int(tp.get("votes") or 0)
                comments = int(tp.get("commentCount") or 0)
                high_sig = bool(_KAGGLE_HIGH_SIGNAL_RE.search(title))
                if votes < 2 and comments < 2 and not high_sig:
                    continue
                post_dt = parse_datetime(tp.get("postDate")) or now_utc
                last_dt = parse_datetime(tp.get("lastCommentPostDate") or tp.get("lastCommentDate")) or post_dt
                if last_dt < cutoff_topics and not is_sticky:
                    continue
                slug_titles.append(f"“{title}”({votes}赞/{comments}评)")
                t_page = _kaggle_topic_url(str(tp.get("topicUrl") or tp.get("url") or ""), tid)
                if item_fingerprint(t_page) in seen_set:
                    continue
                seen_topic_ids.add(tid)
                author = str(tp.get("authorName") or tp.get("authorNameNullable") or "").strip()
                heat = _topic_heat_score(votes, comments, title, last_dt, now_utc)
                topic_entries.append(
                    RawEntry(
                        source_name=f"Kaggle 讨论 · {slug}",
                        title=f"[{comp_title}] {title} ({votes}赞/{comments}评)",
                        url=t_page,
                        summary=(
                            f"竞赛：{comp_title} ({slug}) | 发起人：{author or '匿名'} | "
                            f"热度：{votes} 赞 / {comments} 回复 | 发帖：{post_dt.strftime('%Y-%m-%d')} | "
                            f"最近互动：{last_dt.strftime('%Y-%m-%d')}"
                        ),
                        published=last_dt,
                        author=author,
                        extra={
                            "kind": "discussion",
                            "slug": slug,
                            "topic_id": tid,
                            "votes": votes,
                            "comment_count": comments,
                            "forum_name": comp_title,
                            "heat": heat,
                        },
                    )
                )
            hot_titles_by_slug[slug] = slug_titles[:4]
            res.sources_ok += 1

        if global_fut is not None:
            gdata, err = global_fut.result()
            if err:
                res.errors.append(f"kaggle global competition topics: {err}")
                res.sources_failed += 1
            else:
                for tp in (gdata.get("topics") if isinstance(gdata, dict) else []) or []:
                    if not isinstance(tp, dict):
                        continue
                    tid = int(tp.get("id") or 0)
                    title = str(tp.get("title") or "").strip()
                    if not tid or tid in seen_topic_ids or _is_noisy_kaggle_topic(title):
                        continue
                    votes = int(tp.get("votes") or 0)
                    comments = int(tp.get("commentCount") or 0)
                    if votes < 4 and comments < 4:
                        continue
                    post_dt = parse_datetime(tp.get("postDate")) or now_utc
                    last_dt = parse_datetime(tp.get("lastCommentDate") or tp.get("lastCommentPostDate")) or post_dt
                    if last_dt < cutoff_topics:
                        continue
                    raw_url = str(tp.get("url") or tp.get("topicUrl") or "")
                    t_page = _kaggle_topic_url(raw_url, tid)
                    if item_fingerprint(t_page) in seen_set:
                        continue
                    seen_topic_ids.add(tid)
                    forum_name = str(tp.get("forumName") or "Kaggle 竞赛").strip()
                    author = str(tp.get("authorName") or "").strip()
                    m_slug = re.search(r"/competitions/([^/]+)/", t_page)
                    slug = m_slug.group(1) if m_slug else "global"
                    heat = _topic_heat_score(votes, comments, title, last_dt, now_utc)
                    topic_entries.append(
                        RawEntry(
                            source_name=f"Kaggle 讨论 · {slug}",
                            title=f"[{forum_name}] {title} ({votes}赞/{comments}评)",
                            url=t_page,
                            summary=(
                                f"版块：{forum_name} | 发起人：{author or '匿名'} | "
                                f"热度：{votes} 赞 / {comments} 回复 | 发帖：{post_dt.strftime('%Y-%m-%d')} | "
                                f"最近互动：{last_dt.strftime('%Y-%m-%d')}"
                            ),
                            published=last_dt,
                            author=author,
                            extra={
                                "kind": "discussion",
                                "slug": slug,
                                "topic_id": tid,
                                "votes": votes,
                                "comment_count": comments,
                                "forum_name": forum_name,
                                "heat": heat,
                            },
                        )
                    )
                res.sources_ok += 1

        if ann_fut is not None:
            adata, err = ann_fut.result()
            if err:
                res.errors.append(f"kaggle product announcements: {err}")
                res.sources_failed += 1
            else:
                for tp in (adata.get("topics") if isinstance(adata, dict) else []) or []:
                    if not isinstance(tp, dict):
                        continue
                    tid = int(tp.get("id") or 0)
                    title = str(tp.get("title") or "").strip()
                    if not tid or tid in seen_topic_ids or not title:
                        continue
                    post_dt = parse_datetime(tp.get("postDate")) or now_utc
                    last_dt = parse_datetime(tp.get("lastCommentDate") or tp.get("postDate")) or post_dt
                    if post_dt < cutoff_announcements and last_dt < cutoff_topics:
                        continue
                    t_page = _kaggle_topic_url(str(tp.get("url") or ""), tid)
                    if item_fingerprint(t_page) in seen_set:
                        continue
                    seen_topic_ids.add(tid)
                    votes = int(tp.get("votes") or 0)
                    comments = int(tp.get("commentCount") or 0)
                    author = str(tp.get("authorName") or "Kaggle Team").strip()
                    heat = _topic_heat_score(votes, comments, title, last_dt, now_utc) + 8.0
                    topic_entries.append(
                        RawEntry(
                            source_name="Kaggle 官方公告",
                            title=f"[官方公告] {title} ({votes}赞/{comments}评)",
                            url=t_page,
                            summary=(
                                f"版块：Product Announcements | 发布人：{author} | "
                                f"热度：{votes} 赞 / {comments} 回复 | 发布：{post_dt.strftime('%Y-%m-%d')} | "
                                f"最近互动：{last_dt.strftime('%Y-%m-%d')}"
                            ),
                            published=last_dt,
                            author=author,
                            extra={
                                "kind": "discussion",
                                "slug": "product-announcements",
                                "topic_id": tid,
                                "votes": votes,
                                "comment_count": comments,
                                "forum_name": "Product Announcements",
                                "heat": heat,
                            },
                        )
                    )
                res.sources_ok += 1

        # 5. Optional newly launched cash-prize competitions (strictly from community-reaction meta angle)
        if token:
            new_comp_cutoff = now_utc - timedelta(days=30)
            for sc in comps_by_slug.values():
                if sc["category"] not in ("Featured", "Research") or not _is_cash_prize(sc["reward"]):
                    continue
                pub_dt = parse_datetime(sc["enabled_date"]) if sc["enabled_date"] else None
                if not pub_dt or pub_dt < new_comp_cutoff:
                    continue
                url = sc["url"]
                if item_fingerprint(url) in seen_set:
                    continue
                hot_t = hot_titles_by_slug.get(sc["slug"], [])
                if not hot_t:
                    continue
                summary = (
                    f"类型：{sc['category']} | 奖金：{sc['reward']} | 主办：{sc['organization'] or 'Kaggle'} | "
                    f"上线：{sc['enabled_date']} | 队伍数：{sc['team_count']} | 指标：{sc['metric'] or '见主页'}\n"
                    f"社区热议话题：{'；'.join(hot_t)}\n简介：{sc['description']}"
                )
                topic_entries.append(
                    RawEntry(
                        source_name=f"Kaggle 新赛风向 · {sc['slug']}",
                        title=f"[新赛风向] {sc['title']} ({sc['reward']}, {sc['team_count']} 队)",
                        url=url,
                        summary=summary,
                        published=pub_dt,
                        author=sc["organization"],
                        extra={
                            "kind": "competition",
                            "slug": sc["slug"],
                            "hot_topics": hot_t,
                            "heat": 22.0 + min(20.0, float(sc["team_count"] or 0) / 100.0),
                        },
                    )
                )

        # 6. Supplemental open community source: Hacker News debates about Kaggle
        hn_data, hn_err = hn_fut.result()
        if hn_err:
            res.errors.append(f"kaggle HN discussion: {hn_err}")
            res.sources_failed += 1
        else:
            for hit in (hn_data or {}).get("hits", []):
                title = str(hit.get("title") or "").strip()
                oid = str(hit.get("objectID") or "").strip()
                orig_url = str(hit.get("url") or "").strip()
                pts = int(hit.get("points") or 0)
                cmts = int(hit.get("num_comments") or 0)
                if not title or not oid or cmts < 8:
                    continue
                if "kaggle" not in f"{title} {orig_url}".lower():
                    continue
                pub_dt = parse_datetime(hit.get("created_at"))
                if pub_dt and pub_dt < cutoff_hn:
                    continue
                hn_url = f"https://news.ycombinator.com/item?id={oid}"
                target_url = orig_url or hn_url
                if item_fingerprint(target_url) in seen_set or item_fingerprint(hn_url) in seen_set:
                    continue
                author = str(hit.get("author") or "").strip()
                topic_entries.append(
                    RawEntry(
                        source_name="Hacker News · Kaggle 讨论",
                        title=f"[HN 热议] {title} ({pts} pts / {cmts} 评)",
                        url=hn_url,
                        summary=(
                            f"原文链接：{orig_url or hn_url} | HN 发起：{author} | "
                            f"热度：{pts} points / {cmts} comments"
                        ),
                        published=pub_dt or now_utc,
                        author=author,
                        extra={
                            "kind": "hn",
                            "object_id": oid,
                            "orig_url": orig_url,
                            "slug": "hacker-news",
                            "heat": float(pts) * 0.15 + float(cmts) * 0.4,
                        },
                    )
                )
            res.sources_ok += 1

        # 7. Supplemental open source: Official Kaggle YouTube RSS (full-length videos only, skip /shorts/)
        yt_name, _ = KAGGLE_YOUTUBE_FEED
        raw_yt, yt_err = yt_fut.result()
        if yt_err or raw_yt is None:
            res.errors.append(f"kaggle YouTube RSS: {yt_err}")
            res.sources_failed += 1
        else:
            for e in parse_feed(raw_yt, yt_name, max_items=12):
                if "/shorts/" in e.url:
                    continue
                if e.published and e.published < cutoff_yt:
                    continue
                if item_fingerprint(e.url) in seen_set:
                    continue
                e.extra = {**(e.extra or {}), "kind": "youtube", "slug": "kaggle-youtube", "heat": 18.0}
                topic_entries.append(e)
            res.sources_ok += 1

    # Diversify across competitions/forums so one noisy competition never fills the whole screening list.
    by_slug: dict[str, list[RawEntry]] = {}
    for e in topic_entries:
        slug_key = str((e.extra or {}).get("slug") or e.source_name)
        by_slug.setdefault(slug_key, []).append(e)
    for lst in by_slug.values():
        lst.sort(
            key=lambda e: (float((e.extra or {}).get("heat", 0.0)), e.published or datetime.min.replace(tzinfo=timezone.utc)),
            reverse=True,
        )
    ordered_groups = sorted(
        by_slug.values(),
        key=lambda lst: float((lst[0].extra or {}).get("heat", 0.0)),
        reverse=True,
    )
    diversified: list[RawEntry] = []
    round_idx = 0
    while True:
        added = False
        for lst in ordered_groups:
            if round_idx < len(lst) and round_idx < 4:
                diversified.append(lst[round_idx])
                added = True
        if not added:
            break
        round_idx += 1

    # Deduplicate preserving order
    deduped: list[RawEntry] = []
    seen_urls: set[str] = set()
    for e in diversified:
        key = (e.extra or {}).get("dedup_key") or e.url
        if key in seen_urls:
            continue
        seen_urls.add(key)
        deduped.append(e)
    res.entries = deduped
    return res


_RSI_BLOG_PREFILTER_RE = re.compile(RSI_BLOG_PREFILTER_RE, re.I)


def _is_arxiv_rsi_relevant(title: str, summary: str) -> bool:
    blob = f"{title} {summary}".lower()
    if any(ex in blob for ex in ARXIV_EXCLUDE_KEYWORDS):
        return False
    hits = [kw for kw in ARXIV_STRONG_KEYWORDS if kw in blob]
    return len(hits) >= 2 or any(
        kw in blob
        for kw in (
            "self-improving",
            "self-improvement",
            "recursive self",
            "self-evolving",
            "agent harness",
            "autonomous research",
            "ai scientist",
            "alphaevolve",
            "rlvr",
            "agentic rl",
            "llm-as-a-judge",
        )
    )


def _parse_hf_daily_papers(raw_items: Any, seen_set: set[str], max_items: int = 12) -> list[RawEntry]:
    """Select high-signal RSI/agent/verifier papers from Hugging Face Daily Papers JSON."""
    if not isinstance(raw_items, list):
        return []
    scored: list[tuple[tuple[int, int], RawEntry]] = []
    for row in raw_items:
        if not isinstance(row, dict):
            continue
        paper = row.get("paper") if isinstance(row.get("paper"), dict) else {}
        aid = str(paper.get("id") or "").strip()
        if not aid or not re.match(r"^[0-9]{4}\.[0-9]{4,5}(?:v\d+)?$", aid):
            continue
        clean_aid = re.sub(r"v\d+$", "", aid)
        url = f"https://arxiv.org/abs/{clean_aid}"
        if item_fingerprint(url) in seen_set:
            continue
        title = str(row.get("title") or paper.get("title") or "").strip()
        summary = str(row.get("summary") or paper.get("summary") or "").strip()
        if not title:
            continue
        blob = f"{title} {summary}".lower()
        if any(ex in blob for ex in ARXIV_EXCLUDE_KEYWORDS):
            continue
        upvotes = int(paper.get("upvotes") or 0)
        num_comments = int(row.get("numComments") or 0)
        kw_hits = sum(1 for kw in ARXIV_STRONG_KEYWORDS if kw in blob)
        rsi_rel = _is_arxiv_rsi_relevant(title, summary)
        has_agent_signal = any(w in blob for w in ("agent", "eval", "benchmark", "rl", "reinforcement", "tool", "reasoning", "coding"))
        # Require strong RSI relevance OR at least 1 keyword / agent signal with community upvotes.
        if not rsi_rel and not (kw_hits >= 1 and upvotes >= 2) and not (has_agent_signal and upvotes >= 10):
            continue
        org_obj = row.get("organization") if isinstance(row.get("organization"), dict) else {}
        org = str(org_obj.get("fullname") or org_obj.get("name") or "").strip()
        authors = [str(a.get("name") or "").strip() for a in (paper.get("authors") or [])[:4] if isinstance(a, dict)]
        authors = [a for a in authors if a]
        author_str = ", ".join(authors)
        if org:
            author_str = f"{org} ({author_str})" if author_str else org
        gh_repo = str(paper.get("githubRepo") or "").strip()
        gh_stars = int(paper.get("githubStars") or 0)
        meta_bits = [f"arXiv:{clean_aid}", f"HF {upvotes}↑"]
        if num_comments:
            meta_bits.append(f"{num_comments}评")
        if gh_repo:
            meta_bits.append(f"开源代码:{gh_repo}" + (f" ({gh_stars}★)" if gh_stars else ""))
        pub_dt = parse_datetime(str(row.get("publishedAt") or paper.get("publishedAt") or ""))
        entry = RawEntry(
            source_name="HF Daily Papers",
            title=title,
            url=url,
            summary=f"[{' | '.join(meta_bits)}] {summary[:1400]}",
            published=pub_dt,
            author=author_str,
            extra={
                "arxiv_id": clean_aid,
                "upvotes": upvotes,
                "hf_comments": num_comments,
                "github_repo": gh_repo,
                "github_stars": gh_stars,
                "full_summary": f"[{' | '.join(meta_bits)}]\n{summary}",
            },
        )
        priority = (2 if rsi_rel else 1, upvotes + kw_hits * 5 + (3 if gh_repo else 0))
        scored.append((priority, entry))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [e for _, e in scored[:max_items]]


def fetch_rsi_candidates(seen: set[str] | None = None, max_age_days: int = 30) -> FetchResult:
    """Fetch first-hand RSI RSS/Atom feeds + HF Daily Papers + keyword-filtered arXiv RSS."""
    res = FetchResult()
    seen_set = seen or set()
    cutoff = datetime.now(timezone.utc) - timedelta(days=max_age_days)

    def _load_rsi_feed(name: str, url: str) -> tuple[str, list[RawEntry], str | None]:
        timeout = 32 if "metr.org" in url else 20
        try:
            raw = fetch_bytes(url, timeout=timeout, retries=1)
            entries = parse_feed(raw, name, max_items=18)
            return name, entries, None
        except Exception as exc:
            return name, [], str(exc)

    def _load_arxiv_feed() -> tuple[str, list[RawEntry], str | None]:
        name, url = ARXIV_RSI_FEED
        try:
            raw = fetch_bytes(url, timeout=28, retries=2)
            return name, parse_feed(raw, name, max_items=220), None
        except Exception as exc:
            return name, [], str(exc)

    def _load_hf_papers() -> tuple[list[RawEntry], str | None]:
        try:
            data = fetch_json(HF_DAILY_PAPERS_URL, timeout=20, retries=1)
            return _parse_hf_daily_papers(data, seen_set, max_items=12), None
        except Exception as exc:
            return [], str(exc)

    collected: list[RawEntry] = []
    seen_fp_local: set[str] = set()

    def _add_unique(entry: RawEntry) -> None:
        fp = item_fingerprint(entry.url)
        if fp in seen_set or fp in seen_fp_local:
            return
        seen_fp_local.add(fp)
        collected.append(entry)

    with ThreadPoolExecutor(max_workers=8) as pool:
        hf_fut = pool.submit(_load_hf_papers)
        rsi_futs = [pool.submit(_load_rsi_feed, n, u) for n, u in RSI_RSS_FEEDS]
        arxiv_fut = pool.submit(_load_arxiv_feed)

        # Collect HF Daily Papers first so duplicate arXiv URLs retain HF upvotes/GitHub metadata.
        hf_entries, hf_err = hf_fut.result()
        if hf_err:
            res.errors.append(f"rsi HF Daily Papers: {hf_err}")
            res.sources_failed += 1
        else:
            for e in hf_entries:
                _add_unique(e)
            res.sources_ok += 1

        # Direct official lab & release Atom/RSS feeds
        for fut in rsi_futs:
            name, entries, err = fut.result()
            if err:
                res.errors.append(f"rsi {name}: {err}")
                res.sources_failed += 1
                continue
            for e in entries:
                if e.published and e.published < cutoff:
                    continue
                if name in RSI_PREFILTER_SOURCES:
                    blob = f"{e.title} {e.summary}"
                    if not _RSI_BLOG_PREFILTER_RE.search(blob):
                        continue
                _add_unique(e)
            res.sources_ok += 1

        # arXiv RSI RSS with tight keyword filter
        arxiv_name, arxiv_entries, arxiv_err = arxiv_fut.result()
        if arxiv_err:
            res.errors.append(f"rsi {arxiv_name}: {arxiv_err}")
            res.sources_failed += 1
        else:
            matched = 0
            for e in arxiv_entries:
                if item_fingerprint(e.url) in seen_set or item_fingerprint(e.url) in seen_fp_local:
                    continue
                if _is_arxiv_rsi_relevant(e.title, e.summary):
                    _add_unique(e)
                    matched += 1
                    if matched >= 12:
                        break
            res.sources_ok += 1

    # Diversify across sources (round-robin newest items per source) so one noisy feed never drowns others.
    def _diversify(entries: list[RawEntry]) -> list[RawEntry]:
        by_src: dict[str, list[RawEntry]] = {}
        for e in entries:
            by_src.setdefault(e.source_name, []).append(e)
        for lst in by_src.values():
            lst.sort(key=lambda e: e.published or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
        out: list[RawEntry] = []
        round_idx = 0
        # Prioritize HF Daily Papers and sources with freshest items.
        ordered_srcs = sorted(
            by_src.values(),
            key=lambda lst: (
                1 if lst[0].source_name == "HF Daily Papers" else 0,
                lst[0].published or datetime.min.replace(tzinfo=timezone.utc),
            ),
            reverse=True,
        )
        while True:
            added = False
            for lst in ordered_srcs:
                if round_idx < len(lst):
                    out.append(lst[round_idx])
                    added = True
            if not added:
                break
            round_idx += 1
        return out

    res.entries = _diversify(collected)
    return res


_HN_KEYWORDS = (
    "ai",
    "llm",
    "agent",
    "saas",
    "mrr",
    "revenue",
    "indie",
    "side",
    "solo",
    "youtube",
    "seo",
    "automation",
    "workflow",
    "gpt",
    "claude",
    "video",
    "voice",
    "chrome",
    "extension",
    "plugin",
    "tool",
    "app",
    "creator",
    "monetiz",
    "micro",
)


def fetch_sidehustle_candidates(seen: set[str] | None = None, max_age_days: int = 45) -> FetchResult:
    """Fetch public YouTube RSS, podcasts, blogs, news RSS, and HN Show HN."""
    res = FetchResult()
    seen_set = seen or set()
    cutoff = datetime.now(timezone.utc) - timedelta(days=max_age_days)

    def _load_sh_feed(name: str, url: str) -> tuple[str, list[RawEntry], str | None]:
        try:
            raw = fetch_bytes(url, timeout=25, retries=1)
            entries = parse_feed(raw, name, max_items=12)
            return name, entries, None
        except Exception as exc:
            return name, [], str(exc)

    def _load_hn_show() -> tuple[Any, str | None]:
        try:
            return fetch_json(HN_SHOW_HN_URL, timeout=20, retries=2), None
        except Exception as exc:
            return None, str(exc)

    with ThreadPoolExecutor(max_workers=6) as pool:
        sh_futs = [pool.submit(_load_sh_feed, n, u) for n, u in SIDEHUSTLE_YOUTUBE_FEEDS + SIDEHUSTLE_RSS_FEEDS]
        hn_fut = pool.submit(_load_hn_show)
        # Collect in deterministic order on main thread
        for fut in sh_futs:
            name, entries, err = fut.result()
            if err:
                res.errors.append(f"sidehustle {name}: {err}")
                res.sources_failed += 1
                continue
            for e in entries:
                # Filter out short-form YouTube /shorts/ clips — prioritize full-length interviews & walkthroughs!
                if "/shorts/" in e.url:
                    continue
                # Reject tabloid/clickbait "月入10万" portal blurbs & generic hype noise
                if re.search(r"(月入\s*\d+\s*万|日入\s*过万|扣666|暴富|躺赚|AI萌宠|hk01\.com|香港01)", f"{e.title} {e.summary} {e.url}", re.I):
                    continue
                if item_fingerprint(e.url) in seen_set:
                    continue
                if e.published and e.published < cutoff:
                    continue
                # Lightly pre-filter general tech feeds so prompt stays high-signal
                if name in ("少数派 sspai", "阮一峰的网络日志"):
                    blob = (e.title + " " + e.summary).lower()
                    if not re.search(r"(ai|副业|变现|独立开发|创业|赚钱|出海|自媒体|一人公司|saas|indie|自动化|小红书|抖音|youtube)", blob):
                        continue
                res.entries.append(e)
            res.sources_ok += 1

        # Hacker News Show HN API (public, no auth)
        data, hn_err = hn_fut.result()
        if hn_err:
            res.errors.append(f"sidehustle HN Show HN: {hn_err}")
            res.sources_failed += 1
        else:
            for hit in (data or {}).get("hits", []):
                title = str(hit.get("title") or "").strip()
                oid = str(hit.get("objectID") or "").strip()
                url = str(hit.get("url") or f"https://news.ycombinator.com/item?id={oid}").strip()
                pts = int(hit.get("points") or 0)
                cmts = int(hit.get("num_comments") or 0)
                if not title or item_fingerprint(url) in seen_set:
                    continue
                text_blob = (title + " " + str(hit.get("story_text") or "")).lower()
                if not any(kw in text_blob for kw in _HN_KEYWORDS):
                    continue
                pub = parse_datetime(hit.get("created_at"))
                story_txt = strip_html(str(hit.get("story_text") or ""), 600)
                hn_link = f"https://news.ycombinator.com/item?id={oid}"
                res.entries.append(
                    RawEntry(
                        source_name="Hacker News · Show HN",
                        title=f"{title} ({pts} pts / {cmts} comments)",
                        url=url,
                        summary=f"HN 讨论：{hn_link}\n作者：{hit.get('author') or ''} | 热度：{pts} points, {cmts} comments\n{story_txt}",
                        published=pub,
                        author=str(hit.get("author") or ""),
                        extra={"points": pts, "hn_url": hn_link},
                    )
                )
            res.sources_ok += 1

    # Diversify across sources (round-robin newest items per source) so one noisy feed never drowns others.
    def _diversify(entries: list[RawEntry]) -> list[RawEntry]:
        by_src: dict[str, list[RawEntry]] = {}
        for e in entries:
            by_src.setdefault(e.source_name, []).append(e)
        for lst in by_src.values():
            lst.sort(key=lambda e: e.published or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
        out: list[RawEntry] = []
        round_idx = 0
        # Sort sources by their newest item date
        ordered_srcs = sorted(
            by_src.values(),
            key=lambda lst: lst[0].published or datetime.min.replace(tzinfo=timezone.utc),
            reverse=True,
        )
        while True:
            added = False
            for lst in ordered_srcs:
                if round_idx < len(lst):
                    out.append(lst[round_idx])
                    added = True
            if not added:
                break
            round_idx += 1
        return out

    res.entries = _diversify(res.entries)
    return res
