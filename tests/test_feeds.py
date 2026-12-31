"""Unit tests for hosted articles, issue pages, RSS/OPML validity, dedup, deep parsing, and privacy guard."""

from __future__ import annotations

import json
import logging
import sys
import tempfile
import threading
import time
import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from feedgen.curator import curate_column
from feedgen.deep_fetch import _format_discussion_thread, enrich_entry_for_distill
from feedgen.fetchers import FetchResult, _is_noisy_kaggle_topic
from feedgen.llm import PhanthyLLMClient, _extract_json_block
from feedgen.pipeline import _setup_logging, run_pipeline
from feedgen.privacy import PrivacyViolationError, assert_public_safe, scan_text
from feedgen.renderer import article_slug, article_url, render_opml, render_rss_xml, write_all_outputs
from feedgen.rss_parser import RawEntry, format_duration, parse_feed
from feedgen.state import FeedState, item_fingerprint


class _FakeLLM:
    def chat_json(self, system_prompt: str, user_prompt: str, **kwargs):
        if "Kaggle" in system_prompt:
            return (
                {
                    "items": [
                        {
                            "candidate_index": 0,
                            "score": 89,
                            "tag": "数据与避坑",
                            "title_zh": "Novartis 高分激增引发泄漏质疑，官方否认后统计派继续追问",
                            "tldr": "社区质疑 0.82 公开分违背临床基线，Ryan Holbrook 确认无数据泄漏，但多名选手指出 5-sigma 统计异常仍待解释。",
                            "sections": [
                                {"label": "讨论背景与发起人", "text": "发起人 blindape 在 novartis-breastcancer 发帖，获 72 赞与 46 条回复。"},
                                {"label": "各方观点与高赞评论拆解", "text": "- Ryan Holbrook 置顶回复确认高分提交未利用数据泄漏\n- Ehan Mallick 测算 322 人样本上 0.82 约为 5-sigma 事件"},
                                {"label": "赛场风向与避坑判断", "text": "双研究集等权均值放大了小样本波动风险，盲追公开榜极易严重过拟合。"},
                            ],
                            "takeaways": ["先核算公开测试集样本量与标准误", "留意官方确认边界：无泄漏≠无分布artifact"],
                        },
                        {
                            "candidate_index": 0,
                            "score": 60,
                            "tag": "社区热议",
                            "title_zh": "低分条目应被过滤",
                            "sections": [{"label": "讨论背景与发起人", "text": "不够格"}],
                        },
                    ]
                },
                "fake-model",
            )
        return ({"items": []}, "fake-model")


class TestDailyFeeds(unittest.TestCase):
    def test_hosted_article_and_rss_links(self) -> None:
        now = datetime(2026, 12, 31, 0, 0, tzinfo=timezone.utc)
        sample_item = {
            "id": "abc123def456",
            "column": "rsi",
            "issue_label": "#001",
            "issue_date": "2026-12-31",
            "score": 91,
            "tag": "裁判与验证",
            "title": "包含 ]]> 与 & <特殊字符> 的测试标题",
            "tldr": "通过可验证奖励闭环抑制伪提升。",
            "url": "https://arxiv.org/abs/2612.99999",
            "source_name": "arXiv",
            "author": "Alice",
            "published_at": now.isoformat(),
            "sections": [
                {"label": "核心问题与反直觉发现", "text": "离线单步准确率与闭环表现脱钩。"},
                {"label": "具体机制与关键步骤", "text": "- 回放自轨迹\n- 计算闭环一致性得分"},
            ],
            "takeaways": ["用闭环自轨迹替代固定历史打分"],
        }
        expected_url = article_url(sample_item)
        self.assertTrue(expected_url.startswith("https://zhitao-zeng.github.io/daily-feeds/articles/"))
        self.assertTrue(expected_url.endswith(".html"))

        xml_text = render_rss_xml(
            title="《RSI 实战专栏》",
            description="desc",
            feed_filename="feed-rsi.xml",
            items=[sample_item],
            now=now,
            show_column_badge=True,
        )
        root = ET.fromstring(xml_text.encode("utf-8"))
        self.assertEqual(root.tag, "rss")
        self.assertEqual(root.attrib.get("version"), "2.0")
        items = root.findall(".//item")
        self.assertEqual(len(items), 1)
        # CRITICAL: RSS <link> MUST point to our hosted article page, not raw external URL!
        self.assertEqual(items[0].findtext("link"), expected_url)
        desc = items[0].findtext("description") or ""
        self.assertIn("核心结论", desc)
        self.assertIn("回放自轨迹", desc)
        self.assertIn("可直接带走的要点", desc)
        self.assertIn("https://arxiv.org/abs/2612.99999", desc)

        opml_text = render_opml()
        opml_root = ET.fromstring(opml_text.encode("utf-8"))
        self.assertEqual(opml_root.tag, "opml")
        self.assertEqual(len(opml_root.findall(".//outline[@type='rss']")), 3)

    def test_kaggle_discussion_formatter_and_noise_filter(self) -> None:
        topic = {
            "id": 773131,
            "title": "Yet another data leak competition?",
            "authorName": "blindape",
            "forumName": "Novartis - Breast Cancer Progression Prediction",
            "postDate": "2026-12-27T10:34:23Z",
            "votes": 72,
            "commentCount": 46,
            "content": "<p>A public score of 0.82 implies a trial C-index of 0.98.</p><pre>print('hidden code')</pre>",
        }
        comments = [
            {
                "authorName": "LowVotes",
                "votes": 1,
                "postDate": "2026-12-28T00:00:00Z",
                "content": "<p>Just checking in.</p>",
                "replies": [],
            },
            {
                "authorName": "Ryan Holbrook",
                "votes": 13,
                "postDate": "2026-12-28T15:29:17Z",
                "content": "<p>I can confirm that the high scoring submissions are not exploiting a data leak.</p>",
                "replies": [
                    {
                        "authorName": "Ehan Mallick",
                        "votes": 9,
                        "postDate": "2026-12-28T15:42:25Z",
                        "content": "<p>Showing 0.82 or more would be a 5-sigma event.</p>",
                    }
                ],
            },
        ]
        out = _format_discussion_thread(topic, comments)
        self.assertIn("blindape", out)
        self.assertIn("72 赞 / 46 回复", out)
        self.assertIn("Ryan Holbrook | 13赞", out)
        self.assertIn("Ehan Mallick | 9赞", out)
        self.assertIn("5-sigma event", out)
        self.assertNotIn("hidden code", out)
        self.assertLess(out.index("Ryan Holbrook"), out.index("LowVotes"))

        self.assertTrue(_is_noisy_kaggle_topic("Looking for 1-2 strong teammates for gold"))
        self.assertTrue(_is_noisy_kaggle_topic("Looking to merge: 0.752 solo"))
        self.assertTrue(_is_noisy_kaggle_topic("How to get started + Competition's Official Discord", is_sticky=True))
        self.assertTrue(_is_noisy_kaggle_topic("Got my first Kaggle Course Certificate"))
        self.assertFalse(_is_noisy_kaggle_topic("Yet another data leak competition?"))
        self.assertFalse(_is_noisy_kaggle_topic("[Bug Report] Team merge submission cap dropped", is_sticky=True))

    def test_podcast_rss_show_notes_and_enrichment(self) -> None:
        long_notes = "<p><strong>嘉宾：</strong>张三（创始人）</p>" + "".join(
            f"<p>00:{i:02d}:00 章节讨论第 {i} 个商业验证细节与付费转化漏斗。</p>" for i in range(1, 90)
        )
        rss = f"""<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"
          xmlns:content="http://purl.org/rss/1.0/modules/content/"
          xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">
          <channel>
            <title>Demo Podcast</title>
            <item>
              <title>EP42 | 真需求与 SaaS 留存</title>
              <link>https://www.xiaoyuzhoufm.com/episode/demo42</link>
              <pubDate>Sat, 12 Dec 2026 13:00:00 GMT</pubDate>
              <itunes:duration>2955</itunes:duration>
              <itunes:author>KaiQu</itunes:author>
              <itunes:summary>简短摘要</itunes:summary>
              <description><![CDATA[{long_notes}]]></description>
              <enclosure url="https://example.com/ep42.mp3" type="audio/mpeg" length="12345"/>
            </item>
            <item>
              <title>Missing Link Episode</title>
              <guid>7786fd9f-0e57-565e-a0e2-4a681d8a8365</guid>
              <pubDate>Tue, 08 Dec 2026 10:00:14 +0000</pubDate>
              <description>Should be skipped because guid is not an http URL.</description>
            </item>
          </channel>
        </rss>""".encode("utf-8")
        entries = parse_feed(rss, "42章经")
        self.assertEqual(len(entries), 1)
        ep = entries[0]
        self.assertEqual(ep.author, "KaiQu")
        self.assertTrue((ep.extra or {}).get("is_podcast"))
        self.assertEqual((ep.extra or {}).get("duration"), "49分15秒")
        full = (ep.extra or {}).get("full_summary", "")
        self.assertGreater(len(full), 2200)
        self.assertLessEqual(len(full), 6000)
        self.assertIn("嘉宾：", full)
        self.assertIn("00:10:00", full)
        self.assertNotIn("<p>", full)

        enriched = enrich_entry_for_distill("sidehustle", ep)
        self.assertIn("播客时长：49分15秒", enriched)
        self.assertIn("播客 Show Notes 与章节详情", enriched)
        self.assertIn("00:80:00", enriched)
        self.assertEqual(format_duration("3725"), "1小时02分")
        self.assertEqual(format_duration("00:40:12"), "00:40:12")

    def test_youtube_atom_parser(self) -> None:
        atom = b"""<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom" xmlns:media="http://search.yahoo.com/mrss/">
          <entry>
            <title>Solo Founder Builds AI App</title>
            <link rel="alternate" href="https://www.youtube.com/watch?v=abc123"/>
            <author><name>Starter Story</name></author>
            <published>2026-12-28T10:00:00+00:00</published>
            <media:group><media:description>Concrete workflow and revenue breakdown.</media:description></media:group>
          </entry>
        </feed>"""
        entries = parse_feed(atom, "YT · Starter Story")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].author, "Starter Story")
        self.assertIn("Concrete workflow", entries[0].summary)

    def test_dedup_idempotency(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state_dir = Path(td)
            now = datetime(2026, 12, 31, 0, 0, tzinfo=timezone.utc)
            st = FeedState(state_dir=state_dir)
            fp = item_fingerprint("https://example.com/a?utm_source=x")
            item = {
                "id": fp,
                "column": "kaggle",
                "title": "Test",
                "url": "https://example.com/a",
                "published_at": now.isoformat(),
                "curated_at": now.isoformat(),
                "score": 85,
                "sections": [{"label": "赛题机制与核心难点", "text": "ok"}],
            }
            self.assertEqual(st.add_items([item], now), 1)
            self.assertEqual(st.add_items([item], now), 0)
            st.save()

            st2 = FeedState(state_dir=state_dir)
            fp2 = item_fingerprint("https://example.com/a/")
            self.assertEqual(fp, fp2)
            self.assertTrue(st2.is_seen(fp2))
            self.assertEqual(st2.add_items([{**item, "id": fp2}], now), 0)

    def test_privacy_guard_blocks_forbidden_patterns(self) -> None:
        for secret in [
            "172.28.4.16",
            "sk-1234567890",
            "gho_abcdef",
            "cli_a123",
            "ou_xyz",
            "/home/zengzhitao/secret",
            "/mnt/disk1/proj",
            "Ouroboros",
            "para-rsi",
            "gpu16-orca",
        ]:
            self.assertTrue(scan_text(f"leak {secret} here"), f"Should catch {secret}")

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "feed.xml"
            p.write_text("<rss>internal host 172.28.4.16</rss>", encoding="utf-8")
            with self.assertRaises(PrivacyViolationError):
                assert_public_safe(Path(td))

    def test_pipeline_generates_hosted_articles_and_issue_page(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            docs_dir = Path(td) / "docs"
            state_dir = Path(td) / "state"
            now = datetime(2026, 12, 31, 0, 0, tzinfo=timezone.utc)

            def fail_fetcher():
                raise RuntimeError("network timeout")

            def empty_fetcher():
                return FetchResult(entries=[], errors=["one feed 429"], sources_ok=1, sources_failed=1)

            def ok_kaggle():
                return FetchResult(
                    entries=[
                        RawEntry(
                            source_name="Kaggle 讨论 · novartis-breastcancer",
                            title="[Novartis] Yet another data leak competition? (72赞/46评)",
                            url="https://www.kaggle.com/competitions/novartis-breastcancer/discussion/773131",
                            summary="发起人：blindape | 热度：72 赞 / 46 回复",
                            published=now,
                        )
                    ],
                    sources_ok=1,
                )

            summary = run_pipeline(
                docs_dir=docs_dir,
                state_dir=state_dir,
                llm=_FakeLLM(),
                fetchers={"kaggle": ok_kaggle, "rsi": fail_fetcher, "sidehustle": empty_fetcher},
                now=now,
            )
            self.assertEqual(summary["total_new"], 1)
            slug = summary["columns"]["kaggle"]["titles"][0]["slug"]
            art_file = docs_dir / "articles" / f"{slug}.html"
            issue_file = docs_dir / "issues" / "2026-12-31.html"
            self.assertTrue(art_file.exists())
            self.assertTrue(issue_file.exists())

            index_html = (docs_dir / "index.html").read_text(encoding="utf-8")
            self.assertIn(f'href="articles/{slug}.html"', index_html)
            self.assertIn("社区讨论、规则变化、数据坑点与人物观点（不堆具体方案代码）。", index_html)
            self.assertIn("阅读深度拆解 →", index_html)

            art_html = art_file.read_text(encoding="utf-8")
            self.assertIn("讨论背景与发起人", art_html)
            self.assertIn("各方观点与高赞评论拆解", art_html)
            self.assertIn("赛场风向与避坑判断", art_html)
            self.assertIn("Ryan Holbrook", art_html)
            self.assertIn("查看原始来源 ↗", art_html)
            self.assertIn("← 返回首页", art_html)

            rss_root = ET.parse(docs_dir / "feed-kaggle.xml").getroot()
            self.assertIn(f"/articles/{slug}.html", rss_root.findtext(".//item/link") or "")
            self.assertIn("[数据与避坑]", rss_root.findtext(".//item/title") or "")
            assert_public_safe(docs_dir)

            # Second run adds 0 duplicates
            summary2 = run_pipeline(
                docs_dir=docs_dir,
                state_dir=state_dir,
                llm=_FakeLLM(),
                fetchers={"kaggle": ok_kaggle, "rsi": empty_fetcher, "sidehustle": empty_fetcher},
                now=now,
            )
            self.assertEqual(summary2["added_after_dedup"], 0)
            self.assertEqual(summary2["archive_total"], 1)

            # Targeted incremental run for sidehustle preserves existing kaggle item
            called: list[str] = []

            def sh_only():
                called.append("sidehustle")
                return FetchResult(entries=[], sources_ok=1)

            def should_not_call():
                called.append("other")
                raise AssertionError("Skipped column should not be fetched")

            summary3 = run_pipeline(
                docs_dir=docs_dir,
                state_dir=state_dir,
                llm=_FakeLLM(),
                fetchers={"kaggle": should_not_call, "rsi": should_not_call, "sidehustle": sh_only},
                columns=["sidehustle"],
                now=now,
            )
            self.assertEqual(called, ["sidehustle"])
            self.assertEqual(summary3["archive_total"], 1)
            self.assertTrue(art_file.exists())

    def test_write_all_outputs_empty_state(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            docs_dir = Path(td)
            now = datetime(2026, 12, 31, 0, 0, tzinfo=timezone.utc)
            write_all_outputs(docs_dir, [], issue_label="#001", issue_date="2026-12-31", now=now)
            for fname in (
                "index.html",
                "feed.xml",
                "feed-kaggle.xml",
                "feed-rsi.xml",
                "feed-sidehustle.xml",
                "subscriptions.opml",
                ".nojekyll",
                "issues/2026-12-31.html",
            ):
                self.assertTrue((docs_dir / fname).exists(), fname)
            ET.parse(docs_dir / "feed.xml")
            ET.parse(docs_dir / "subscriptions.opml")
            assert_public_safe(docs_dir)

    def test_json_extraction_and_repair(self) -> None:
        # Fenced JSON with <think> block, trailing commas, and literal newline/tab inside string
        raw = (
            "<think>brief thought</think>\n"
            "Here is the output:\n"
            "```json\n"
            '{\n'
            '  "item": {\n'
            '    "score": 88,\n'
            '    "tag": "自进化机制",\n'
            '    "title_zh": "带换行的\n标题\t测试",\n'
            '    "sections": [{"label": "背景", "text": "第一行\n第二行",},],\n'
            '  },\n'
            '}\n'
            "```\n"
        )
        parsed = _extract_json_block(raw)
        self.assertEqual(parsed["item"]["score"], 88)
        self.assertEqual(parsed["item"]["title_zh"], "带换行的\n标题\t测试")
        self.assertEqual(parsed["item"]["sections"][0]["text"], "第一行\n第二行")

        # Unfenced prose-wrapped JSON with trailing comma
        raw2 = 'Result: {"picks": [{"candidate_index": 2, "score": 90,}],}'
        self.assertEqual(_extract_json_block(raw2)["picks"][0]["candidate_index"], 2)

        # Empty response still raises ValueError
        with self.assertRaises(ValueError):
            _extract_json_block("   ")

    def test_parallel_curation_preserves_deterministic_order(self) -> None:
        now = datetime(2026, 12, 31, 0, 0, tzinfo=timezone.utc)
        entries = [
            RawEntry(
                source_name="arXiv",
                title=f"Paper {i}",
                url=f"https://arxiv.org/abs/2612.0000{i}",
                summary=f"Summary {i}",
                published=now,
            )
            for i in range(4)
        ]

        llm = PhanthyLLMClient(models=["mock-model"])
        lock = threading.Lock()
        active = 0
        max_active = 0

        def fake_chat_json(system_prompt: str, user_prompt: str, **kwargs):
            nonlocal active, max_active
            if "快速筛选" in user_prompt:
                return (
                    {
                        "picks": [
                            {"candidate_index": 0, "score": 85, "tag": "自进化机制"},
                            {"candidate_index": 1, "score": 85, "tag": "Agent Harness"},
                            {"candidate_index": 2, "score": 85, "tag": "裁判与验证"},
                            {"candidate_index": 3, "score": 85, "tag": "多工具路由"},
                        ]
                    },
                    "mock-screen",
                )
            with lock:
                active += 1
                max_active = max(max_active, active)
            try:
                # Reverse completion order so item 3 finishes first and item 0 finishes last.
                delay_map = {"[0]": 0.12, "[1]": 0.08, "[2]": 0.04, "[3]": 0.01}
                for marker, d in delay_map.items():
                    if f"\n{marker} 来源:" in user_prompt:
                        time.sleep(d)
                        idx = int(marker[1])
                        return (
                            {
                                "item": {
                                    "score": 85,
                                    "tag": "自进化机制",
                                    "title_zh": f"标题 {idx}",
                                    "tldr": f"结论 {idx}",
                                    "sections": [{"label": "背景", "text": f"正文 {idx} 详细机制与实验数据。"}],
                                    "takeaways": [f"要点 {idx}"],
                                }
                            },
                            f"mock-distill-{idx}",
                        )
                raise AssertionError("Unexpected prompt")
            finally:
                with lock:
                    active -= 1

        with (
            mock.patch.object(llm, "chat_json", side_effect=fake_chat_json),
            mock.patch("feedgen.curator.enrich_entry_for_distill", side_effect=lambda _col, e: f"deep:{e.title}"),
        ):
            cards, model_used = curate_column(
                "rsi",
                entries,
                llm,
                issue_label="#002",
                issue_date="2026-12-31",
                now=now,
                max_items=4,
            )

        self.assertEqual(len(cards), 4)
        self.assertGreaterEqual(max_active, 2)
        # model_used reflects the last item in screening order (index 3), not completion timing.
        self.assertEqual(model_used, "mock-distill-3")
        expected_ids = sorted(
            [item_fingerprint(e.url, e.title) for e in entries],
            reverse=True,
        )
        self.assertEqual([c["id"] for c in cards], expected_ids)

    def test_setup_logging_no_duplicate_handler_when_stdout_is_log(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            log_path = Path(td) / "run.log"
            with log_path.open("a", encoding="utf-8") as fh:
                with mock.patch.object(sys, "stdout", fh):
                    _setup_logging(log_path)
                    logging.getLogger("test_dup").info("single-line-check")
                    fh.flush()
            lines = [ln for ln in log_path.read_text(encoding="utf-8").splitlines() if "single-line-check" in ln]
            self.assertEqual(len(lines), 1)
            self.assertEqual(len(logging.getLogger().handlers), 1)

    def test_repo_scripts_and_systemd_have_no_leaked_ids_or_keys(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        for rel in ("scripts/run_daily.sh", "scripts/disable_timer.sh", "systemd/zhitao-daily-feeds.service"):
            content = (repo_root / rel).read_text(encoding="utf-8")
            self.assertEqual(scan_text(content, rel), [])
        assert_public_safe(repo_root / "docs")


if __name__ == "__main__":
    unittest.main()
