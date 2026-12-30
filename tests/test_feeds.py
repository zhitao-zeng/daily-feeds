"""Unit tests for RSS/OPML validity, dedup idempotency, privacy guard, and fault tolerance."""

from __future__ import annotations

import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from feedgen.fetchers import FetchResult
from feedgen.pipeline import run_pipeline
from feedgen.privacy import PrivacyViolationError, assert_public_safe, scan_text
from feedgen.renderer import render_opml, render_rss_xml, write_all_outputs
from feedgen.rss_parser import RawEntry, parse_feed
from feedgen.state import FeedState, item_fingerprint


class _FakeLLM:
    def __init__(self, payload_by_marker: dict | None = None) -> None:
        self.payload_by_marker = payload_by_marker or {}

    def chat_json(self, system_prompt: str, user_prompt: str, **kwargs):
        if "Kaggle" in system_prompt:
            return (
                {
                    "items": [
                        {
                            "candidate_index": 0,
                            "score": 88,
                            "tag": "新赛速评",
                            "title_zh": "新公开基准赛启动：奖金 5 万美元",
                            "sections": [
                                {"label": "发生了什么", "text": "公开赛上线，奖金 50,000 USD，共 120 队。"},
                                {"label": "核心思路或坑点", "text": "指标清晰，数据公开。"},
                                {"label": "跟进建议", "text": "适合自动化代理快速基线验证。"},
                            ],
                        },
                        {
                            "candidate_index": 0,
                            "score": 60,
                            "tag": "社区风向",
                            "title_zh": "低分条目应被过滤",
                            "sections": [{"label": "发生了什么", "text": "不够格"}],
                        },
                    ]
                },
                "fake-model",
            )
        return ({"items": []}, "fake-model")


class TestDailyFeeds(unittest.TestCase):
    def test_rss_and_opml_xml_validity(self) -> None:
        now = datetime(2026, 12, 31, 0, 0, tzinfo=timezone.utc)
        sample_item = {
            "id": "abc123",
            "column": "rsi",
            "issue_label": "#001",
            "issue_date": "2026-12-31",
            "score": 91,
            "tag": "裁判与验证",
            "title": "包含 ]]> 与 & <特殊字符> 的测试标题",
            "url": "https://example.com/post?a=1&b=2",
            "source_name": "Example Blog",
            "author": "Alice",
            "published_at": now.isoformat(),
            "sections": [
                {"label": "一句话核心机制", "text": "用可验证奖励闭环迭代 Harness。"},
                {"label": "改了哪一环", "text": "裁判验证环。"},
                {"label": "工程借鉴价值", "text": "减少伪提升并提高回归稳定性。"},
            ],
        }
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
        desc = items[0].findtext("description") or ""
        self.assertIn("一句话核心机制", desc)
        self.assertIn("91/100", desc)

        opml_text = render_opml()
        opml_root = ET.fromstring(opml_text.encode("utf-8"))
        self.assertEqual(opml_root.tag, "opml")
        self.assertEqual(opml_root.attrib.get("version"), "2.0")
        rss_outlines = opml_root.findall(".//outline[@type='rss']")
        self.assertEqual(len(rss_outlines), 3)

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
                "score": 85,
                "sections": [{"label": "发生了什么", "text": "ok"}],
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

    def test_empty_day_and_single_source_failure_graceful(self) -> None:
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
                            source_name="Kaggle",
                            title="Demo Comp",
                            url="https://www.kaggle.com/competitions/demo-comp",
                            summary="50,000 USD",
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
            self.assertEqual(summary["columns"]["rsi"]["new_count"], 0)
            self.assertEqual(summary["columns"]["sidehustle"]["new_count"], 0)
            self.assertTrue((docs_dir / "feed-rsi.xml").exists())
            self.assertTrue((docs_dir / "feed-sidehustle.xml").exists())
            self.assertTrue((docs_dir / "subscriptions.opml").exists())
            self.assertTrue((docs_dir / "index.html").exists())
            assert_public_safe(docs_dir)

            # Second run with identical entry adds 0 duplicates
            summary2 = run_pipeline(
                docs_dir=docs_dir,
                state_dir=state_dir,
                llm=_FakeLLM(),
                fetchers={"kaggle": ok_kaggle, "rsi": empty_fetcher, "sidehustle": empty_fetcher},
                now=now,
            )
            self.assertEqual(summary2["added_after_dedup"], 0)
            self.assertEqual(summary2["archive_total"], 1)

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
            ):
                self.assertTrue((docs_dir / fname).exists(), fname)
            ET.parse(docs_dir / "feed.xml")
            ET.parse(docs_dir / "subscriptions.opml")
            assert_public_safe(docs_dir)


if __name__ == "__main__":
    unittest.main()
