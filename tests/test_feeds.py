"""Unit tests for hosted articles, issue pages, RSS/OPML validity, dedup, deep parsing, and privacy guard."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from feedgen.deep_fetch import _extract_ipynb_text
from feedgen.fetchers import FetchResult
from feedgen.pipeline import run_pipeline
from feedgen.privacy import PrivacyViolationError, assert_public_safe, scan_text
from feedgen.renderer import article_slug, article_url, render_opml, render_rss_xml, write_all_outputs
from feedgen.rss_parser import RawEntry, parse_feed
from feedgen.state import FeedState, item_fingerprint


class _FakeLLM:
    def chat_json(self, system_prompt: str, user_prompt: str, **kwargs):
        if "Kaggle" in system_prompt:
            return (
                {
                    "items": [
                        {
                            "candidate_index": 0,
                            "score": 88,
                            "tag": "高分方案",
                            "title_zh": "TF-IDF + Ridge 基线在公开集拿到 0.84",
                            "tldr": "作者用字符级 n-gram TF-IDF 配 Ridge 回归构建快速基线，CV 与公开榜一致。",
                            "sections": [
                                {"label": "赛题机制与核心难点", "text": "需要区分多模型文本风格并避免主题泄漏。"},
                                {"label": "公开方案真实做法与关键代码", "text": "- TfidfVectorizer(ngram_range=(2,5))\n- StratifiedKFold 5 折 Ridge"},
                                {"label": "路线对比与差异化切口", "text": "比大模型微调快 20 倍，适合作为首轮验证锚点。"},
                                {"label": "可借鉴思路与具体避坑点", "text": "先对齐分组折划分再堆叠特征。"},
                            ],
                            "takeaways": ["保留字符级 n-gram 捕获标点指纹", "用 5 折 StratifiedKFold 对齐 CV"],
                        },
                        {
                            "candidate_index": 0,
                            "score": 60,
                            "tag": "社区风向",
                            "title_zh": "低分条目应被过滤",
                            "sections": [{"label": "赛题机制与核心难点", "text": "不够格"}],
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

    def test_ipynb_extractor(self) -> None:
        nb = json.dumps(
            {
                "cells": [
                    {"cell_type": "markdown", "source": ["# My Solution\n", "Uses 5-fold StratifiedKFold CV = 0.861."]},
                    {
                        "cell_type": "code",
                        "source": [
                            "import lightgbm as lgb\n",
                            "x = 1 + 1\n",
                            "model = lgb.LGBMClassifier(lr=0.03)\n",
                            "print(f'CV score: {0.861}')\n",
                        ],
                    },
                ]
            }
        )
        out = _extract_ipynb_text(nb)
        self.assertIn("0.861", out)
        self.assertIn("lightgbm", out)
        self.assertIn("Notebook Markdown", out)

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
                            source_name="Kaggle Notebook · demo",
                            title="Demo Baseline",
                            url="https://www.kaggle.com/code/alice/demo-baseline",
                            summary="TF-IDF + Ridge",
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
            self.assertIn("阅读深度拆解 →", index_html)

            art_html = art_file.read_text(encoding="utf-8")
            self.assertIn("TfidfVectorizer", art_html)
            self.assertIn("查看原始来源 ↗", art_html)
            self.assertIn("← 返回首页", art_html)

            rss_root = ET.parse(docs_dir / "feed-kaggle.xml").getroot()
            self.assertIn(f"/articles/{slug}.html", rss_root.findtext(".//item/link") or "")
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


if __name__ == "__main__":
    unittest.main()
