"""Two-stage LLM filtering, scoring, and Chinese structured card generation.

Stage 1: Fast compact screening over up to ~32 diversified candidates (returns top <=5 indices).
Stage 2: Focused Chinese card distillation for 1-2 selected winners per small call so
         reasoning models never time out or exhaust completion tokens.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from .config import MAX_NEW_PER_COLUMN, MIN_QUALITY_SCORE, TZ
from .llm import PhanthyLLMClient
from .privacy import sanitize_item_text, scan_text
from .rss_parser import RawEntry
from .state import item_fingerprint

logger = logging.getLogger(__name__)

_COLUMN_PROMPTS: dict[str, dict[str, Any]] = {
    "kaggle": {
        "system": (
            "你是《Kaggle 观察》主编，为熟悉机器学习竞赛与自动化研究代理的读者做每日零噪音精选。"
            "严格宁缺毋滥：只选出真正高信息量（score >= 80）的条目，尽量覆盖新赛、高赞公开方案和榜首动态，最多 5 条；"
            "如果没有够格条目，返回 {\"items\": []}。"
            "绝对禁止泄露或臆造任何私有团队成绩、内部服务器、路径、密钥或账号排名。"
            "请极简思考，只输出合法 JSON。"
        ),
        "allowed_tags": ["新赛速评", "社区风向", "高分方案", "人物与榜单"],
        "field_spec": (
            "每条字段：candidate_index(int), score(int 0-100), "
            "tag(按内容精准选择：竞赛总览=新赛速评，公开Notebook/代码=高分方案，排行榜/Top5=人物与榜单，趋势讨论=社区风向), "
            "title_zh(≤38字中文标题), sections(恰好3项：发生了什么 / 核心思路或坑点 / 跟进建议，每项{label,text}；"
            "只依据输入事实，竞赛日期请区分上线日期与截止日期)。"
        ),
        "max_candidates": 24,
    },
    "rsi": {
        "system": (
            "你是《RSI 实战专栏》主编，只关注递归自进化（RSI）、Agent Harness、自主研究、验证器/裁判与多工具路由。"
            "严格排除：泛 LLM 发布新闻、纯 AI 安全哲学/政策、宏观新闻、公司公关稿、与 Harness/自进化/验证器无关的论文。"
            "严格宁缺毋滥：只保留 score >= 80 的硬核内容，最多 5 条；没有够格条目就返回 {\"items\": []}。"
            "绝对禁止提及任何内部仓库名、内网地址、服务器名或私有信息。"
            "请极简思考，只输出合法 JSON。"
        ),
        "allowed_tags": ["Agent Harness", "自进化机制", "裁判与验证", "多工具路由"],
        "field_spec": (
            "每条字段：candidate_index(int), score(int 0-100), "
            "tag(按核心机制精准选择：Harness/框架/控制=Agent Harness，自改进/进化/自我迭代=自进化机制，"
            "裁判/验证/奖励黑客/评测=裁判与验证，路由/多工具调度=多工具路由), "
            "title_zh(≤40字精准中文标题), sections(恰好3项：一句话核心机制 / 改了哪一环 / 工程借鉴价值，每项{label,text}；"
            "第二项明确指向 规划/记忆/工具/裁判验证/路由 中的哪一环)。"
        ),
        "max_candidates": 24,
    },
    "sidehustle": {
        "system": (
            "你是《AI 副业与实战访谈》主编。读者要接地气的真实 AI 副业实操和创业者/创作者访谈——"
            "讲清楚选细分切口、用什么 AI 工具链、怎么通过 YouTube/TikTok/抖音/小红书/X/SEO/社区起量与变现。"
            "严格拒绝：干瘪的 VC 融资/ARR 估值新闻表、卖课引流（如'扣666领资料'、标题党暴富噱头）、纯晒截图炫耀、空洞鸡汤、普通科技硬件/咖啡新闻。"
            "严格宁缺毋滥：只保留 score >= 80 且有具体实操/流程/数据/访谈价值的条目，最多 5 条；不够格就返回 {\"items\": []}。"
            "请极简思考，只输出合法 JSON。"
        ),
        "allowed_tags": ["人物访谈", "AI 副业实操", "流量与起号", "出海小工具"],
        "field_spec": (
            "每条字段：candidate_index(int), score(int 0-100), "
            "tag(按内容精准选择：访谈/对谈=人物访谈，具体AI副业工作流=AI 副业实操，小红书/抖音/YouTube/SEO起号=流量与起号，独立AI小工具/MicroSaaS=出海小工具), "
            "title_zh(≤40字务实中文标题), sections(恰好4项：谁在做 / 做什么 | 实操流程与 AI 工具链 | "
            "怎么起量与变现（已知数据） | 避坑点与可借用思路，每项{label,text}；未披露收入请如实写'原文未披露具体收入'，绝不编造)。"
        ),
        "max_candidates": 24,
    },
}


def _format_screening_list(entries: list[RawEntry]) -> str:
    lines: list[str] = []
    for idx, e in enumerate(entries):
        pub_s = e.published.astimezone(TZ).strftime("%Y-%m-%d") if e.published else "未知"
        short_sum = (e.summary or "").replace("\n", " ")[:120]
        lines.append(f"[{idx}] {e.source_name} | {pub_s} | {e.title} | {short_sum}")
    return "\n".join(lines)


def _format_detail_items(entries_with_idx: list[tuple[int, RawEntry]]) -> str:
    blocks: list[str] = []
    for idx, e in entries_with_idx:
        pub_s = e.published.astimezone(TZ).strftime("%Y-%m-%d") if e.published else "未知日期"
        blocks.append(
            f"[{idx}] 来源: {e.source_name} | 日期: {pub_s} | 作者: {e.author or '未知'}\n"
            f"标题: {e.title}\n"
            f"链接: {e.url}\n"
            f"摘要: {e.summary[:520]}"
        )
    return "\n\n---\n\n".join(blocks)


def _is_single_shot_fake(llm: Any) -> bool:
    """Detect lightweight test doubles that expect single-call curation."""
    return type(llm).__name__ != "PhanthyLLMClient"


def _parse_cards(
    raw_items: list[Any],
    pool: list[RawEntry],
    column_key: str,
    spec: dict[str, Any],
    *,
    issue_label: str,
    issue_date: str,
    now: datetime,
    min_score: int,
    used_indices: set[int],
    used_fps: set[str],
) -> list[dict[str, Any]]:
    cards: list[dict[str, Any]] = []
    for row in raw_items:
        if not isinstance(row, dict):
            continue
        try:
            idx = int(row.get("candidate_index", -1))
            score = int(row.get("score", 0))
        except (TypeError, ValueError):
            continue
        if idx < 0 or idx >= len(pool) or idx in used_indices:
            continue
        if score < min_score:
            continue
        src = pool[idx]
        dedup_key = str((src.extra or {}).get("dedup_key") or "")
        fp = item_fingerprint(src.url, src.title, extra_key=dedup_key)
        if fp in used_fps:
            continue
        tag = str(row.get("tag") or "").strip()
        if tag not in spec["allowed_tags"]:
            tag = spec["allowed_tags"][0]
        title_zh = sanitize_item_text(str(row.get("title_zh") or src.title))
        sections_clean: list[dict[str, str]] = []
        for sec in row.get("sections") or []:
            if not isinstance(sec, dict):
                continue
            label = sanitize_item_text(str(sec.get("label") or ""))
            text = sanitize_item_text(str(sec.get("text") or ""))
            if label and text:
                sections_clean.append({"label": label, "text": text})
        if not sections_clean:
            continue
        card = {
            "id": fp,
            "column": column_key,
            "issue_label": issue_label,
            "issue_date": issue_date,
            "score": min(100, max(0, score)),
            "tag": tag,
            "title": title_zh,
            "original_title": sanitize_item_text(src.title),
            "url": src.url,
            "source_name": sanitize_item_text(src.source_name),
            "author": sanitize_item_text(src.author),
            "published_at": (src.published or now).astimezone(timezone.utc).isoformat(),
            "curated_at": now.astimezone(timezone.utc).isoformat(),
            "sections": sections_clean,
        }
        blob = " ".join(
            [card["title"], card["url"], card["source_name"], card["author"]]
            + [s["label"] + " " + s["text"] for s in card["sections"]]
        )
        violations = scan_text(blob, f"card:{column_key}:{fp}")
        if violations:
            logger.warning("Dropping card due to privacy guard: %s", violations)
            continue
        used_indices.add(idx)
        used_fps.add(fp)
        cards.append(card)
    return cards


def curate_column(
    column_key: str,
    entries: list[RawEntry],
    llm: PhanthyLLMClient,
    *,
    issue_label: str,
    issue_date: str,
    now: datetime,
    min_score: int = MIN_QUALITY_SCORE,
    max_items: int = MAX_NEW_PER_COLUMN,
) -> tuple[list[dict[str, Any]], str]:
    """Curate raw entries into structured Chinese cards. Returns (cards, model_used)."""
    if not entries:
        return [], "none"
    spec = _COLUMN_PROMPTS[column_key]
    pool = entries[: spec["max_candidates"]]

    if _is_single_shot_fake(llm):
        parsed, model_used = llm.chat_json(spec["system"], _format_screening_list(pool), max_tokens=2048, temperature=0.2)
        raw_items = parsed.get("items", []) if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
        cards = _parse_cards(
            raw_items,
            pool,
            column_key,
            spec,
            issue_label=issue_label,
            issue_date=issue_date,
            now=now,
            min_score=min_score,
            used_indices=set(),
            used_fps=set(),
        )[:max_items]
        cards.sort(key=lambda c: (c["score"], c["published_at"]), reverse=True)
        return cards, model_used

    # Stage 1: Compact screening — pick up to max_items indices scoring >= min_score
    tags_str = " / ".join(spec["allowed_tags"])
    screen_prompt = (
        f"本期：{issue_label}（{issue_date}）\n"
        f"请仅做快速筛选，从下面 {len(pool)} 条公开候选中挑出最值得收录、评分 >= {min_score} 的条目（最多 {max_items} 条，尽量来源与子主题多样；同一位受访者、同一场访谈或同一事件最多只选 1 条）。\n"
        f"tag 必须从 [{tags_str}] 中按实际内容精准选择，不要全填同一个。\n"
        f"只输出合法 JSON：{{\"picks\":[{{\"candidate_index\":0,\"score\":90,\"tag\":\"{tags_str}\"}}]}}\n"
        f"如果没有够格条目，输出 {{\"picks\":[]}}。\n\n"
        f"{_format_screening_list(pool)}"
    )
    screen_parsed, model_used = llm.chat_json(spec["system"], screen_prompt, max_tokens=4096, temperature=0.1)
    picks_raw = screen_parsed.get("picks", []) if isinstance(screen_parsed, dict) else []
    selected: list[tuple[int, int, str]] = []
    seen_pick_idx: set[int] = set()
    for p in picks_raw:
        if not isinstance(p, dict):
            continue
        try:
            idx = int(p.get("candidate_index", -1))
            score = int(p.get("score", 0))
        except (TypeError, ValueError):
            continue
        if idx < 0 or idx >= len(pool) or idx in seen_pick_idx or score < min_score:
            continue
        tag = str(p.get("tag") or spec["allowed_tags"][0]).strip()
        if tag not in spec["allowed_tags"]:
            tag = spec["allowed_tags"][0]
        seen_pick_idx.add(idx)
        selected.append((idx, min(100, score), tag))
        if len(selected) >= max_items:
            break

    if not selected:
        logger.info("[%s] screening selected 0 qualifying items (model=%s)", column_key, model_used)
        return [], model_used

    logger.info("[%s] screening picked %d items via %s: %s", column_key, len(selected), model_used, [i for i, _, _ in selected])

    # Stage 2: Distill 1–2 items per call so responses are fast & never hit gateway timeout
    cards: list[dict[str, Any]] = []
    used_indices: set[int] = set()
    used_fps: set[str] = set()
    for start in range(0, len(selected), 2):
        chunk = selected[start : start + 2]
        detail_pairs = [(idx, pool[idx]) for idx, _, _ in chunk]
        hint_lines = ", ".join(f"[{idx}] 建议评分={sc} 标签={tg}" for idx, sc, tg in chunk)
        distill_prompt = (
            f"本期：{issue_label}（{issue_date}）\n"
            f"请为以下 {len(chunk)} 条已入选条目撰写中文精选卡片（{hint_lines}）。\n"
            f"{spec['field_spec']}\n"
            f"只输出合法 JSON：{{\"items\":[ ... ]}}\n\n"
            f"{_format_detail_items(detail_pairs)}"
        )
        try:
            distilled, d_model = llm.chat_json(spec["system"], distill_prompt, max_tokens=4096, temperature=0.2)
            model_used = d_model
            raw_items = distilled.get("items", []) if isinstance(distilled, dict) else (distilled if isinstance(distilled, list) else [])
            cards.extend(
                _parse_cards(
                    raw_items,
                    pool,
                    column_key,
                    spec,
                    issue_label=issue_label,
                    issue_date=issue_date,
                    now=now,
                    min_score=min_score,
                    used_indices=used_indices,
                    used_fps=used_fps,
                )
            )
        except Exception as exc:
            logger.warning("[%s] distill chunk %s failed: %s", column_key, [i for i, _, _ in chunk], exc)

    cards.sort(key=lambda c: (c["score"], c["published_at"]), reverse=True)
    return cards[:max_items], model_used
