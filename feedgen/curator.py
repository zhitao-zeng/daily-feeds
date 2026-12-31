"""Two-stage deep curation: compact screening -> live deep fetch -> rich Chinese article distillation.

Stage 1: Fast compact screening over up to ~24 diversified candidates (top <=5 indices).
Stage 2: Pull REAL full source body for each winner (Kaggle discussions + top replies, arXiv HTML,
         YouTube full description/captions, open article text) and distill 1 deep Chinese article
         per call (500-800 chars + TL;DR + concrete takeaways) so zero filler sneaks in.
"""

from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import MAX_NEW_PER_COLUMN, MIN_QUALITY_SCORE, TZ
from .deep_fetch import enrich_entry_for_distill
from .llm import PhanthyLLMClient
from .privacy import sanitize_item_text, scan_text
from .rss_parser import RawEntry
from .state import item_fingerprint

logger = logging.getLogger(__name__)

_ANTI_FILLER_RULE = (
    "严格禁止套话与空话：禁止写“注意截止日期”“公开榜不代表私榜”“需要进一步观察”"
    "“原文未披露具体数据因此建议小步试错”“关注官方指标”等任何通用废话。"
    "每一条分析必须引用输入正文中的具体算法名、模型名、工具名、代码细节、作者/团队名、章节或量化数字。"
    "排版要求（极其重要）：每个 section 必须写成短段落（每段 2–3 句话，段间用空行 \\n\\n 分隔）"
    "或结构化要点列表（`- **小标题**：具体说明`），严禁把 300–500 字揉成一整块文字墙！"
    "如果输入正文信息单薄、无法支撑一篇 500 字以上的扎实中文拆解，请直接给出 score < 80（不要硬凑字数）。"
)

_COLUMN_PROMPTS: dict[str, dict[str, Any]] = {
    "kaggle": {
        "system": (
            "你是《Kaggle 观察》首席社区编辑，专注于 Kaggle 论坛讨论、主办方规则澄清、数据泄漏/指标缺陷争议、"
            "抖榜/私榜风险争论、选手与 Grandmaster 观点交锋以及新赛设计的社区反响。"
            "严格禁止写具体 Notebook 方案拆解、代码片段、超参数列表或模型调优教程——读者只需要看懂“社区在争什么、暴露了什么坑、风向往哪走”。"
            "每篇成品是发布在独立网页的中文社区深读稿（500–800字），必须引用原帖发起人、关键评论者、官方回复与真实赞数/回复数/论证细节。"
            + _ANTI_FILLER_RULE
            + "绝对禁止泄露或臆造任何私有团队成绩、内部服务器、路径、密钥或账号排名。"
            "请极简思考，只输出合法 JSON。"
        ),
        "allowed_tags": ["社区热议", "主办方与规则", "数据与避坑", "人物与观点", "新赛风向"],
        "field_spec": (
            "输出字段：\n"
            "- candidate_index (int)\n"
            "- score (int 0-100): 有真实社区交锋、官方回复、数据/规则坑点或高信息密度观点才给 >= 80；水贴、纯找队友、纯代码贴直接 < 80\n"
            "- tag (string): 仅限 社区热议 / 主办方与规则 / 数据与避坑 / 人物与观点 / 新赛风向\n"
            "- title_zh (string): 锋利具体、一眼看出讨论冲突或核心结论的中文标题（≤38字）\n"
            "- tldr (string): 2句话核心结论（对应“核心结论”：直接说清社区在争论什么、或揭露了什么关键事实/官方表态）\n"
            "- sections (array of {label, text}, 恰好 3 项，总计 500–800 中文字，可用换行与 '- ' 列表)：\n"
            "  1. label='讨论背景与发起人'（交代发起人、所属竞赛/论坛、赞数与回复热度，以及为什么引发讨论）\n"
            "  2. label='各方观点与高赞评论拆解'（逐条拆解正反方论点、统计推演、边界案例及主办方/Kaggle Staff 回复，严禁写代码实现或超参）\n"
            "  3. label='赛场风向与避坑判断'（判断这对竞赛生态、规则风险、抖榜/私榜可靠性，或新赛是否值得投入关注意味着什么）\n"
            "- takeaways (array of 3 concise concrete bullet strings, 对应“可直接带走的要点”)"
        ),
        "max_candidates": 24,
    },
    "rsi": {
        "system": (
            "你是《RSI 实战专栏》主编，只关注递归自进化（RSI）、Agent Harness、自主研究、验证器/裁判与多工具路由。"
            "严格排除：泛 LLM 发布新闻、纯 AI 安全哲学/政策、宏观新闻、公司公关稿、与 Harness/自进化/验证器无关的论文。"
            "读者偏好：先用 30 秒大白话和流程直觉瞬间听懂，再看真实可信度核查与可借用的工程招数。"
            "每篇成品是发布在独立网页的中文技术精读稿（600–950字），必须基于抓到的论文/博客正文写透机制和实验数字。"
            + _ANTI_FILLER_RULE
            + "绝对禁止提及任何内部仓库名、内网地址、服务器名或私有信息。"
            "请极简思考，只输出合法 JSON。"
        ),
        "allowed_tags": ["Agent Harness", "自进化机制", "裁判与验证", "多工具路由"],
        "field_spec": (
            "输出字段：\n"
            "- candidate_index (int)\n"
            "- score (int 0-100): 干货充足且高度相关 >= 80，否则 < 80\n"
            "- tag (string): 仅限 Agent Harness / 自进化机制 / 裁判与验证 / 多工具路由\n"
            "- title_zh (string): 精准好懂的技术中文标题（≤40字）\n"
            "- tldr (string): 2句话核心结论（先说人话点出改动，再报出关键量化结果）\n"
            "- credibility_note (string, 可选≤40字): 一行可信度标签，例如 'arXiv 预印本 · 作者自报 · 已开源代码' 或 '官方工程博客 · 含实测基准'\n"
            "- diagram (object, 必填): 供程序确定性渲染为可视化流程卡片（严禁输出 HTML/SVG 标签）：\n"
            "  {\"title\": \"一句话看懂核心流程（≤18字）\", \"steps\": [\n"
            "    {\"stage\": \"1. 原来卡在哪\", \"label\": \"≤10字短标题\", \"detail\": \"一句大白话（≤26字）\"},\n"
            "    {\"stage\": \"2. 核心改动\", \"label\": \"≤10字短标题\", \"detail\": \"一句大白话（≤26字）\"},\n"
            "    {\"stage\": \"3. 验证/闭环\", \"label\": \"≤10字短标题\", \"detail\": \"一句大白话（≤26字）\"},\n"
            "    {\"stage\": \"4. 实际收益\", \"label\": \"≤10字短标题\", \"detail\": \"一句大白话（≤26字）\"}\n"
            "  ]}\n"
            "- figure_captions (array of strings, 若正文含【已提取原论文关键配图】则按顺序为每张图写1句≤45字的中文图解，说明读者该看图里哪块；无配图则输出 [])\n"
            "- sections (array of {label, text}, 恰好 4 项，每段 2–3 句或使用 '- **小标题**：说明' 列表)：\n"
            "  1. label='30 秒大白话（一听就懂）'（用日常或工程类比讲清「原来卡在哪 → 这篇动了哪一刀 → 换来什么实际好处」，严禁堆砌未解释的缩写和公式）\n"
            "  2. label='核心机制与关键步骤'（按输入正文拆清流程、关键组件与为什么有效，避免干抄公式）\n"
            "  3. label='可信度与实验核查'（明确写出是 arXiv 预印本还是顶会录用、是否作者自报、有没有开源代码/HF 社区热度/独立复现、真实 benchmark 数字与局限）\n"
            "  4. label='对 RSI / Agent Harness 实战的直接启发'（用列表分开写：能直接借用的具体招数 + 不值得照搬的坑）\n"
            "- takeaways (array of 3 concise concrete bullet strings)"
        ),
        "max_candidates": 24,
    },
    "sidehustle": {
        "system": (
            "你是《AI 副业与实战访谈》主编。读者的审美锚点非常明确——类似《如何无限增加赚钱难度：让AI消灭你的商业常识》："
            "要锋利、接地气、反噱头的真实 AI 商业常识、真伪需求辨析、变现坑点与深度复盘/创业者访谈——"
            "讲透为什么很多人用 AI 反而更难赚钱、怎么选真需求与细分切口、真实工作流与 AI 工具链、以及渠道起量与变现账本。"
            "严格拒绝：港媒/门户式“兼职月入10万AI萌宠”花边短讯、卖课引流（'扣666领资料'、暴富噱头）、"
            "干瘪的 VC 融资/ARR 估值表、纯工具清单合集、纯晒截图炫耀、空洞鸡汤、普通科技硬件/咖啡新闻。"
            "每篇成品是发布在独立网页的中文深度拆解稿（500–800字）。"
            + _ANTI_FILLER_RULE
            + "请极简思考，只输出合法 JSON。"
        ),
        "allowed_tags": ["商业常识", "人物访谈", "AI 副业实操", "出海小工具"],
        "field_spec": (
            "输出字段：\n"
            "- candidate_index (int)\n"
            "- score (int 0-100): 必须有真实商业逻辑、真伪需求判断、具体工作流/工具/渠道细节或深度访谈干货才给 >= 80；花边短讯/工具清单/空泛个案直接 < 80\n"
            "- tag (string): 仅限 商业常识 / 人物访谈 / AI 副业实操 / 出海小工具\n"
            "- title_zh (string): 锋利务实的中文标题（≤40字，不写标题党）\n"
            "- tldr (string): 2句话核心结论（直接点出反直觉商业判断、切口或真实变现逻辑）\n"
            "- sections (array of {label, text}, 恰好 4 项，总计 500–800 中文字，可用换行与 '- ' 列表)：\n"
            "  1. label='真问题还是伪需求'（切中了谁的什么痛点，或反面案例错在哪）\n"
            "  2. label='商业逻辑、实操流程与 AI 工具链'（具体步骤、工具、产品/内容做法与交付成本）\n"
            "  3. label='起量渠道与变现账本'（已知的流量打法、定价、转化与真实数据，未披露之处如实点明并分析商业闭环）\n"
            "  4. label='反常识教训与可复制动作'\n"
            "- takeaways (array of 3 concise concrete bullet strings)"
        ),
        "max_candidates": 32,
    },
}


def _format_screening_list(entries: list[RawEntry]) -> str:
    lines: list[str] = []
    for idx, e in enumerate(entries):
        pub_s = e.published.astimezone(TZ).strftime("%Y-%m-%d") if e.published else "未知"
        short_sum = (e.summary or "").replace("\n", " ")[:140]
        lines.append(f"[{idx}] {e.source_name} | {pub_s} | {e.title} | {short_sum}")
    return "\n".join(lines)


def _is_single_shot_fake(llm: Any) -> bool:
    return type(llm).__name__ != "PhanthyLLMClient"


def _build_slug(issue_date: str, column_key: str, fp: str) -> str:
    d = re.sub(r"[^0-9-]", "", issue_date)[:10] or "issue"
    c = re.sub(r"[^a-z0-9]", "", column_key.lower()) or "item"
    return f"{d}-{c}-{fp[:12]}"


def _sanitize_diagram(raw_diagram: Any) -> dict[str, Any] | None:
    """Validate and clean structured LLM diagram JSON for deterministic rendering."""
    if not isinstance(raw_diagram, dict):
        return None
    title = sanitize_item_text(str(raw_diagram.get("title") or ""))[:48]
    raw_steps = raw_diagram.get("steps")
    if not isinstance(raw_steps, list):
        return None
    steps: list[dict[str, str]] = []
    for i, st in enumerate(raw_steps[:5]):
        if not isinstance(st, dict):
            continue
        stage = sanitize_item_text(str(st.get("stage") or f"{i + 1}. 步骤"))[:24]
        label = sanitize_item_text(str(st.get("label") or ""))[:32]
        detail = sanitize_item_text(str(st.get("detail") or ""))[:90]
        if label or detail:
            steps.append({"stage": stage, "label": label or stage, "detail": detail})
    if len(steps) < 2:
        return None
    return {"title": title or "核心机制流程", "steps": steps}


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
    figures_by_idx: dict[int, list[dict[str, str]]] | None = None,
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
        tldr = sanitize_item_text(str(row.get("tldr") or ""))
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
        takeaways = [
            sanitize_item_text(str(t))
            for t in (row.get("takeaways") or [])
            if sanitize_item_text(str(t))
        ][:5]
        credibility_note = sanitize_item_text(str(row.get("credibility_note") or ""))[:80]
        diagram = _sanitize_diagram(row.get("diagram"))
        attached_figs: list[dict[str, str]] = []
        raw_figs = (figures_by_idx or {}).get(idx) or []
        raw_caps = row.get("figure_captions") if isinstance(row.get("figure_captions"), list) else []
        for f_i, f_meta in enumerate(raw_figs[:2]):
            cap_zh = sanitize_item_text(str(raw_caps[f_i] if f_i < len(raw_caps) else ""))[:140]
            attached_figs.append(
                {
                    "filename": str(f_meta.get("filename") or ""),
                    "url": str(f_meta.get("url") or ""),
                    "orig_caption": sanitize_item_text(str(f_meta.get("orig_caption") or ""))[:360],
                    "caption_zh": cap_zh,
                }
            )
        card = {
            "id": fp,
            "slug": _build_slug(issue_date, column_key, fp),
            "column": column_key,
            "issue_label": issue_label,
            "issue_date": issue_date,
            "score": min(100, max(0, score)),
            "tag": tag,
            "title": title_zh,
            "original_title": sanitize_item_text(src.title),
            "tldr": tldr,
            "url": src.url,
            "source_name": sanitize_item_text(src.source_name),
            "author": sanitize_item_text(src.author),
            "published_at": (src.published or now).astimezone(timezone.utc).isoformat(),
            "curated_at": now.astimezone(timezone.utc).isoformat(),
            "sections": sections_clean,
            "takeaways": takeaways,
        }
        if credibility_note:
            card["credibility_note"] = credibility_note
        if diagram:
            card["diagram"] = diagram
        if attached_figs:
            card["figures"] = attached_figs
        diag_blob = ""
        if diagram:
            diag_blob = diagram["title"] + " " + " ".join(s["stage"] + " " + s["label"] + " " + s["detail"] for s in diagram["steps"])
        fig_blob = " ".join(f["caption_zh"] + " " + f["orig_caption"] for f in attached_figs)
        blob = " ".join(
            [card["title"], card["tldr"], card["url"], card["source_name"], card["author"], credibility_note, diag_blob, fig_blob]
            + [s["label"] + " " + s["text"] for s in card["sections"]]
            + card["takeaways"]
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
    fetch_meta: dict[str, Any] | None = None,
    assets_dir: Path | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """Curate raw entries into deep Chinese articles. Returns (cards, model_used)."""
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

    # Stage 1: Compact screening — pick up to max_items diverse candidates scoring >= min_score
    tags_str = " / ".join(spec["allowed_tags"])
    screen_prompt = (
        f"本期：{issue_label}（{issue_date}）\n"
        f"请仅做快速筛选，从下面 {len(pool)} 条公开候选中挑出信息密度最高、值得深挖成 500–800 字中文拆解稿的条目（最多 {max_items} 条，评分 >= {min_score}）。\n"
        f"多样性要求：同一位受访者、同一场访谈、同一竞赛的重复条目或同一事件最多只选 1–2 条；优先高赞高回复的社区讨论、官方规则澄清、数据/指标争议、人物观点、新赛风向、完整长视频或论文（拒绝纯代码贴与找队友贴）。\n"
        f"tag 必须从 [{tags_str}] 中按实际内容精准选择。\n"
        f"只输出合法 JSON：{{\"picks\":[{{\"candidate_index\":0,\"score\":90,\"tag\":\"{spec['allowed_tags'][0]}\"}}]}}\n"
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

    # Stage 2: Parallel deep-fetch + LLM distillation (max_workers=4), preserving deterministic order.
    cards: list[dict[str, Any]] = []
    used_indices: set[int] = set()
    used_fps: set[str] = set()

    def _distill_one(pos_item: tuple[int, tuple[int, int, str]]) -> tuple[int, int, int, dict[str, Any] | None, str | None, list[dict[str, str]], Exception | None]:
        pos, (idx, hint_score, hint_tag) = pos_item
        entry = pool[idx]
        extracted_figs: list[dict[str, str]] = []
        try:
            deep_body = enrich_entry_for_distill(
                column_key,
                entry,
                assets_dir=assets_dir if column_key == "rsi" else None,
                figures_out=extracted_figs if column_key == "rsi" else None,
            )
            body_len = len(deep_body)
            pub_s = entry.published.astimezone(TZ).strftime("%Y-%m-%d") if entry.published else "未知日期"
            distill_prompt = (
                f"本期：{issue_label}（{issue_date}）\n"
                f"请基于下面抓取的真实正文，撰写 1 篇发布在独立网页的中文深度拆解稿（建议评分={hint_score}，建议标签={hint_tag}；若正文干货不足请如实把 score 降到 79 以下）。\n"
                f"{spec['field_spec']}\n"
                f"只输出合法 JSON：{{\"item\": {{ ... }}}}\n\n"
                f"[{idx}] 来源: {entry.source_name} | 日期: {pub_s} | 作者: {entry.author or '未知'}\n"
                f"标题: {entry.title}\n"
                f"链接: {entry.url}\n\n"
                f"{deep_body}"
            )
            distilled, d_model = llm.chat_json(spec["system"], distill_prompt, max_tokens=8192, temperature=0.25)
            raw_obj = (
                distilled.get("item")
                if isinstance(distilled, dict) and isinstance(distilled.get("item"), dict)
                else None
            )
            if raw_obj is None and isinstance(distilled, dict) and distilled.get("items"):
                raw_obj = distilled["items"][0]
            return pos, idx, body_len, raw_obj, d_model, extracted_figs, None
        except Exception as exc:
            return pos, idx, 0, None, None, extracted_figs, exc

    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(_distill_one, enumerate(selected)))

    # Process results strictly in original screening order for deterministic dedup & model tracking.
    results.sort(key=lambda r: r[0])
    for _pos, idx, body_len, raw_obj, d_model, extracted_figs, err in results:
        entry = pool[idx]
        if err is not None:
            logger.warning("[%s] distill item [%d] failed: %s", column_key, idx, err)
            continue
        logger.info(
            "[%s] deep-fetched [%d] (%d chars, %d figs): %s",
            column_key, idx, body_len, len(extracted_figs), entry.title[:60],
        )
        if d_model:
            model_used = d_model
        if raw_obj is None:
            continue
        raw_obj["candidate_index"] = idx
        cards.extend(
            _parse_cards(
                [raw_obj],
                pool,
                column_key,
                spec,
                issue_label=issue_label,
                issue_date=issue_date,
                now=now,
                min_score=min_score,
                used_indices=used_indices,
                used_fps=used_fps,
                figures_by_idx={idx: extracted_figs} if extracted_figs else None,
            )
        )

    cards.sort(key=lambda c: (c["score"], c["published_at"], c["id"]), reverse=True)
    return cards[:max_items], model_used
