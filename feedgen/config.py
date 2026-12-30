"""Configuration constants for the public curated daily-feeds pipeline."""

from __future__ import annotations

import os
from pathlib import Path
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parent.parent
DOCS_DIR = REPO_ROOT / "docs"

SITE_URL = "https://zhitao-zeng.github.io/daily-feeds"
SITE_TITLE = "每日精选 RSS · Zhitao"
SITE_DESCRIPTION = "零噪音、高信噪比的个人三栏每日精选：Kaggle 观察、RSI 实战专栏、AI 副业与实战访谈。"

TZ = ZoneInfo("Asia/Shanghai")

DEFAULT_PROXY = "http://127.0.0.1:17891"
FEEDS_PROXY = os.environ.get("FEEDS_PROXY", DEFAULT_PROXY).strip()

LLM_BASE_URL = os.environ.get("FEEDS_LLM_BASE_URL", "http://127.0.0.1:8789/v1").rstrip("/")
LLM_API_KEY_PATH = Path(
    os.environ.get("FEEDS_LLM_API_KEY_PATH", str(Path.home() / ".config/phanthy-local-api/api-key"))
)
LLM_MODELS = [
    m.strip()
    for m in os.environ.get(
        "FEEDS_LLM_MODELS",
        "phanthy.com/deepseek-v4,phai-a1,deepseek-v4.1-flash-1214,glm-5.3-flash",
    ).split(",")
    if m.strip()
]
LLM_TIMEOUT_SEC = int(os.environ.get("FEEDS_LLM_TIMEOUT_SEC", "55"))

KAGGLE_TOKEN_PATH = Path(
    os.environ.get("FEEDS_KAGGLE_TOKEN_PATH", str(Path.home() / ".kaggle/access_token"))
)

STATE_DIR = Path(
    os.environ.get("FEEDS_STATE_DIR", str(Path.home() / ".local/state/zhitao-daily-feeds"))
)
SEEN_PATH = STATE_DIR / "seen.json"
ITEMS_PATH = STATE_DIR / "items.json"
META_PATH = STATE_DIR / "meta.json"
LOG_PATH = STATE_DIR / "run.log"

MIN_QUALITY_SCORE = 80
MAX_NEW_PER_COLUMN = 5
MAX_ARCHIVE_DAYS = 60
MAX_FEED_ITEMS_PER_COLUMN = 30
MAX_MASTER_FEED_ITEMS = 60

COLUMNS = [
    {
        "key": "kaggle",
        "title": "Kaggle 观察",
        "full_title": "《Kaggle 观察》",
        "filename": "feed-kaggle.xml",
        "description": "跟踪公开竞赛动态、高赞方案、前沿榜首与值得自动化研究跟进的信号。",
        "accent": "#2563eb",
    },
    {
        "key": "rsi",
        "title": "RSI 实战专栏",
        "full_title": "《RSI 实战专栏》",
        "filename": "feed-rsi.xml",
        "description": "聚焦递归自进化（RSI）、Agent Harness、自主研究与验证器机制。",
        "accent": "#7c3aed",
    },
    {
        "key": "sidehustle",
        "title": "AI 副业与实战访谈",
        "full_title": "《AI 副业与实战访谈》",
        "filename": "feed-sidehustle.xml",
        "description": "拒绝花边暴富短讯与工具清单，聚焦反噱头的 AI 商业常识、真伪需求辨析、创业者访谈与实战复盘。",
        "accent": "#059669",
    },
]

COLUMN_BY_KEY = {c["key"]: c for c in COLUMNS}

# Strict privacy guard patterns forbidden anywhere in public docs/ or generated cards.
FORBIDDEN_PATTERNS = [
    "172.28.",
    "sk-",
    "gho_",
    "cli_a",
    "ou_",
    "/home/zengzhitao",
    "/mnt/disk",
    "ouroboros",
    "para-rsi",
    "gpu16",
    "gpu70",
    "24020",
]

# Additional case-sensitive / token-like regex patterns.
FORBIDDEN_REGEXES = [
    r"\bghp_[A-Za-z0-9]{20,}\b",
    r"\bKGAT_[A-Za-z0-9]{16,}\b",
    r"\buserRankNullable\b",
    r"\b10\.100\.121\.\d+\b",
    r"\b120\.79\.122\.138\b",
]
