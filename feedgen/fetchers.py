"""Fault-isolated public source fetchers for all three columns."""

from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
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
    HN_SHOW_HN_URL,
    KAGGLE_BASE_COMPETITIONS,
    RSI_RSS_FEEDS,
    SIDEHUSTLE_RSS_FEEDS,
    SIDEHUSTLE_YOUTUBE_FEEDS,
)
from .state import item_fingerprint

logger = logging.getLogger(__name__)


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


def fetch_kaggle_candidates(token_path: Path = KAGGLE_TOKEN_PATH, seen: set[str] | None = None) -> FetchResult:
    """Fetch public competitions, top/active notebooks, and public top-5 leaderboards."""
    res = FetchResult()
    seen_set = seen or set()
    if not token_path.exists():
        res.errors.append(f"Kaggle token missing: {token_path}")
        res.sources_failed += 1
        return res
    token = token_path.read_text(encoding="utf-8").strip()
    if not token:
        res.errors.append("Kaggle token file is empty")
        res.sources_failed += 1
        return res

    comps_by_slug: dict[str, dict[str, Any]] = {}
    for sort_by in ("recentlyCreated", "prize"):
        url = f"https://www.kaggle.com/api/v1/competitions/list?sortBy={sort_by}&page=1"
        try:
            data = kaggle_get_json(url, token)
            if isinstance(data, list):
                for raw in data[:20]:
                    if isinstance(raw, dict):
                        sc = _safe_comp_dict(raw)
                        if sc["slug"]:
                            comps_by_slug[sc["slug"]] = sc
            res.sources_ok += 1
        except Exception as exc:
            res.errors.append(f"kaggle competitions ({sort_by}): {exc}")
            res.sources_failed += 1

    # Add newly launched / high-prize Featured & Research competitions as candidate cards
    now_utc = datetime.now(timezone.utc)
    tracked_slugs: list[str] = list(KAGGLE_BASE_COMPETITIONS)
    for sc in comps_by_slug.values():
        cat = sc["category"]
        if cat in ("Featured", "Research") and _is_cash_prize(sc["reward"]):
            if sc["slug"] not in tracked_slugs and len(tracked_slugs) < 10:
                tracked_slugs.append(sc["slug"])
            # Emit competition overview candidate (public only)
            url = sc["url"]
            if item_fingerprint(url) not in seen_set:
                summary = (
                    f"类型：{cat} | 奖金：{sc['reward']} | 主办：{sc['organization'] or 'Kaggle'} | "
                    f"上线：{sc['enabled_date'] or '见主页'} | 队伍数：{sc['team_count']} | "
                    f"截止：{sc['deadline'] or '未标注'} | 指标：{sc['metric'] or '见主页'}\n简介：{sc['description']}"
                )
                pub_dt = parse_datetime(sc["enabled_date"]) if sc["enabled_date"] else now_utc
                res.entries.append(
                    RawEntry(
                        source_name=f"Kaggle Comp · {sc['slug']}",
                        title=f"[新赛/高奖金] {sc['title']} ({sc['reward']}, {sc['team_count']} 队)",
                        url=url,
                        summary=summary,
                        published=pub_dt or now_utc,
                        author=sc["organization"],
                        extra={"kind": "competition", "slug": sc["slug"], "comp": sc},
                    )
                )

    # Fetch public kernels & top-5 leaderboard for tracked competitions
    top_kernels_by_slug: dict[str, list[dict[str, Any]]] = {}
    for slug in tracked_slugs:
        comp_info = comps_by_slug.get(slug, {"slug": slug, "title": slug, "reward": "", "team_count": 0, "deadline": ""})
        lb_lines: list[str] = []
        # Public leaderboard top 5 (used as context inside competition scout reports, not bare score-only filler!)
        try:
            lb_url = f"https://www.kaggle.com/api/v1/competitions/{slug}/leaderboard/view"
            lb_data = kaggle_get_json(lb_url, token)
            subs = (lb_data.get("submissions") or lb_data.get("submissionsNullable") or [])[:5]
            for idx, s in enumerate(subs, 1):
                team = str(s.get("teamName") or s.get("teamNameNullable") or "Team").strip()
                score = str(s.get("score") or s.get("scoreNullable") or "").strip()
                sdate = str(s.get("submissionDate") or s.get("submissionDateNullable") or "")[:10]
                lb_lines.append(f"#{idx} {team}: {score} ({sdate})")
            res.sources_ok += 1
        except Exception as exc:
            res.errors.append(f"kaggle leaderboard ({slug}): {exc}")
            res.sources_failed += 1

        # Public notebooks: top-voted + recently run
        seen_kernel_refs: set[str] = set()
        slug_top_list: list[dict[str, Any]] = []
        for sort_by, page_size in (("voteCount", 8), ("dateRun", 5)):
            try:
                k_url = (
                    f"https://www.kaggle.com/api/v1/kernels/list"
                    f"?competition={slug}&sortBy={sort_by}&pageSize={page_size}"
                )
                kdata = kaggle_get_json(k_url, token)
                if isinstance(kdata, list):
                    for k in kdata:
                        if not isinstance(k, dict) or k.get("isPrivate"):
                            continue
                        ref = str(k.get("ref") or "").strip()
                        if not ref or ref in seen_kernel_refs:
                            continue
                        seen_kernel_refs.add(ref)
                        if sort_by == "voteCount":
                            slug_top_list.append({
                                "ref": ref,
                                "title": str(k.get("title") or ref).strip(),
                                "author": str(k.get("author") or "").strip(),
                                "totalVotes": int(k.get("totalVotes") or 0),
                            })
                        k_page = f"https://www.kaggle.com/code/{ref}"
                        if item_fingerprint(k_page) in seen_set:
                            continue
                        votes = int(k.get("totalVotes") or 0)
                        if sort_by == "dateRun" and votes < 2:
                            continue
                        author = str(k.get("author") or "").strip()
                        title = str(k.get("title") or ref).strip()
                        run_dt = parse_datetime(k.get("lastRunTime")) or now_utc
                        lang = str(k.get("language") or "")
                        hw = "GPU" if k.get("enableGpu") else ("TPU" if k.get("enableTpu") else "CPU")
                        res.entries.append(
                            RawEntry(
                                source_name=f"Kaggle Notebook · {slug}",
                                title=f"[{comp_info.get('title', slug)}] {title} ({votes}赞)",
                                url=k_page,
                                summary=(
                                    f"竞赛：{comp_info.get('title', slug)} ({slug}) | 作者：{author} | "
                                    f"赞数：{votes} | 最近运行：{run_dt.strftime('%Y-%m-%d')} | "
                                    f"语言：{lang or 'python'} | 算力：{hw} | 排序来源：{sort_by}"
                                ),
                                published=run_dt,
                                author=author,
                                extra={"kind": "kernel", "slug": slug, "ref": ref, "votes": votes, "sort_by": sort_by},
                            )
                        )
                res.sources_ok += 1
            except Exception as exc:
                res.errors.append(f"kaggle kernels ({slug}/{sort_by}): {exc}")
                res.sources_failed += 1
        top_kernels_by_slug[slug] = slug_top_list
        # Enrich competition entry summary with leaderboard top-5 + top-3 notebook titles
        for ce in res.entries:
            if (ce.extra or {}).get("kind") == "competition" and (ce.extra or {}).get("slug") == slug:
                extra_bits = []
                if lb_lines:
                    extra_bits.append("公开榜 Top 5：" + "；".join(lb_lines[:5]))
                if slug_top_list:
                    extra_bits.append(
                        "高赞公开方案：" + "；".join(f"{k['title']} ({k['totalVotes']}赞, {k['author']})" for k in slug_top_list[:3])
                    )
                if extra_bits:
                    ce.summary = ce.summary + "\n" + "\n".join(extra_bits)
    res.meta["top_kernels_by_slug"] = top_kernels_by_slug

    # Interleave competitions, leaderboards, and top notebooks so Issue curation covers diverse signals.
    comps = [e for e in res.entries if (e.extra or {}).get("kind") == "competition"]
    lbs = [e for e in res.entries if (e.extra or {}).get("kind") == "leaderboard"]
    kernels = [e for e in res.entries if (e.extra or {}).get("kind") == "kernel"]
    comps.sort(key=lambda e: e.published or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    lbs.sort(key=lambda e: e.published or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    kernels.sort(
        key=lambda e: (int((e.extra or {}).get("votes", 0)), e.published or datetime.min.replace(tzinfo=timezone.utc)),
        reverse=True,
    )
    interleaved: list[RawEntry] = []
    for bucket_idx in range(max(len(comps), len(lbs), len(kernels), 0)):
        if bucket_idx < len(comps):
            interleaved.append(comps[bucket_idx])
        if bucket_idx < len(lbs):
            interleaved.append(lbs[bucket_idx])
        if bucket_idx < len(kernels):
            interleaved.append(kernels[bucket_idx])
        if bucket_idx + 1 < len(kernels) and bucket_idx % 2 == 0:
            interleaved.append(kernels[bucket_idx + 1])
    # Deduplicate preserving order
    deduped: list[RawEntry] = []
    seen_urls: set[str] = set()
    for e in interleaved:
        key = (e.extra or {}).get("dedup_key") or e.url
        if key in seen_urls:
            continue
        seen_urls.add(key)
        deduped.append(e)
    res.entries = deduped
    return res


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
        )
    )


def fetch_rsi_candidates(seen: set[str] | None = None, max_age_days: int = 30) -> FetchResult:
    """Fetch curated RSI RSS feeds + keyword-filtered arXiv cs.AI/cs.LG/cs.SE RSS."""
    res = FetchResult()
    seen_set = seen or set()
    cutoff = datetime.now(timezone.utc) - timedelta(days=max_age_days)

    def _load_rsi_feed(name: str, url: str) -> tuple[str, list[RawEntry], str | None]:
        try:
            raw = fetch_bytes(url, timeout=18, retries=1)
            entries = parse_feed(raw, name, max_items=15)
            return name, entries, None
        except Exception as exc:
            return name, [], str(exc)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = [pool.submit(_load_rsi_feed, n, u) for n, u in RSI_RSS_FEEDS]
        for fut in as_completed(futs):
            name, entries, err = fut.result()
            if err:
                res.errors.append(f"rsi {name}: {err}")
                res.sources_failed += 1
                continue
            for e in entries:
                if item_fingerprint(e.url) in seen_set:
                    continue
                if e.published and e.published < cutoff:
                    continue
                res.entries.append(e)
            res.sources_ok += 1

    # arXiv RSI RSS with tight keyword filter
    name, url = ARXIV_RSI_FEED
    try:
        raw = fetch_bytes(url, timeout=25, retries=2)
        entries = parse_feed(raw, name, max_items=150)
        matched = 0
        for e in entries:
            if item_fingerprint(e.url) in seen_set:
                continue
            if _is_arxiv_rsi_relevant(e.title, e.summary):
                res.entries.append(e)
                matched += 1
                if matched >= 12:
                    break
        res.sources_ok += 1
    except Exception as exc:
        res.errors.append(f"rsi {name}: {exc}")
        res.sources_failed += 1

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

    with ThreadPoolExecutor(max_workers=3) as pool:
        futs = [pool.submit(_load_sh_feed, n, u) for n, u in SIDEHUSTLE_YOUTUBE_FEEDS + SIDEHUSTLE_RSS_FEEDS]
        for fut in as_completed(futs):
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
    try:
        data = fetch_json(HN_SHOW_HN_URL, timeout=20, retries=2)
        for hit in data.get("hits", []):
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
    except Exception as exc:
        res.errors.append(f"sidehustle HN Show HN: {exc}")
        res.sources_failed += 1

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
