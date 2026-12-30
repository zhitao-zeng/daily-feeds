"""Verified public feed sources for all three columns."""

from __future__ import annotations

from urllib.parse import quote

# Column 1: Baseline active Kaggle competitions (dynamically augmented with new Featured/Research cash-prize comps).
KAGGLE_BASE_COMPETITIONS = [
    "google-verifiable-quantum-circuit-compilation",
    "santa-2026",
    "name-that-llm",
    "physical-engineerings-last-exam",
    "novartis-breastcancer",
    "generalist-gaming-agent",
]

# Column 2: High-signal RSI / Agent Harness / Self-Improvement / Verifier RSS feeds.
RSI_RSS_FEEDS = [
    ("RSS-ZH Top Picks", "https://aprilvkuo.github.io/rss-zh/feeds/top-picks.xml"),
    ("Anthropic Engineering", "https://aprilvkuo.github.io/rss-zh/feeds/anthropic-engineering.xml"),
    ("METR Blog", "https://aprilvkuo.github.io/rss-zh/feeds/metr-blog.xml"),
    ("Sakana AI Blog", "https://aprilvkuo.github.io/rss-zh/feeds/sakana-ai-blog.xml"),
    ("SWE-agent Releases", "https://aprilvkuo.github.io/rss-zh/feeds/swe-agent-releases.xml"),
    ("mini-swe-agent Releases", "https://aprilvkuo.github.io/rss-zh/feeds/mini-swe-agent-releases.xml"),
    ("verl Releases", "https://aprilvkuo.github.io/rss-zh/feeds/verl-releases.xml"),
    ("OpenRLHF Releases", "https://aprilvkuo.github.io/rss-zh/feeds/openrlhf-releases.xml"),
    ("DSPy Releases", "https://aprilvkuo.github.io/rss-zh/feeds/dspy-releases.xml"),
    ("Egguo Papers", "https://daily.egguo.com/feed-papers.xml"),
]

ARXIV_RSI_FEED = ("arXiv cs.AI+cs.LG+cs.SE", "https://rss.arxiv.org/rss/cs.AI+cs.LG+cs.SE")

# Tight keyword filter for arXiv RSS (must match at least 1 strong phrase or 2 general keywords).
ARXIV_STRONG_KEYWORDS = [
    "self-improvement",
    "self-improving",
    "recursive self",
    "self-evolving",
    "self-evolution",
    "agent harness",
    "scaffold",
    "scaffolding",
    "autonomous research",
    "ai scientist",
    "verifier",
    "verification",
    "process reward",
    "self-play",
    "test-time compute",
    "test-time scaling",
    "tool routing",
    "multi-tool",
    "program synthesis",
    "evolutionary coding",
    "alphaevolve",
    "coding agent",
    "software engineering agent",
    "swe-bench",
    "grpo",
    "rlvr",
    "reinforcement learning with verifiable",
    "agentic rl",
    "meta-learning",
    "self-correction",
    "self-refinement",
    "memory-augmented agent",
    "harness",
]

ARXIV_EXCLUDE_KEYWORDS = [
    "survey of",
    "medical imaging",
    "clinical trial",
    "drug discovery",
    "autonomous driving",
    "traffic flow",
    "smart grid",
    "crop yield",
    "stock price",
    "blockchain",
    "6g",
    "federated learning",
]

# Column 3: Verified YouTube RSS channels (live-verified HTTP 200 channel IDs).
SIDEHUSTLE_YOUTUBE_FEEDS = [
    # English indie builder / side-hustle / founder interviews
    ("YT · Starter Story", "https://www.youtube.com/feeds/videos.xml?channel_id=UChhw6DlKKTQ9mYSpTfXUYqA"),
    ("YT · Greg Isenberg", "https://www.youtube.com/feeds/videos.xml?channel_id=UCPjNBjflYl0-HQtUvOx0Ibw"),
    ("YT · Matt Wolfe", "https://www.youtube.com/feeds/videos.xml?channel_id=UChpleBmo18P08aKCIgti38g"),
    ("YT · The Koerner Office", "https://www.youtube.com/feeds/videos.xml?channel_id=UCzjpCGEXR7BU-_SJSl59CGQ"),
    ("YT · Nick Saraev", "https://www.youtube.com/feeds/videos.xml?channel_id=UCbo-KbSjJDG6JWQ_MTZ_rNA"),
    ("YT · AI Jason", "https://www.youtube.com/feeds/videos.xml?channel_id=UCrXSVX9a1mj8l0CMLwKgMVw"),
    ("YT · Cole Medin", "https://www.youtube.com/feeds/videos.xml?channel_id=UCMwVTLZIRRUyyVrkjDpn4pA"),
    ("YT · Liam Ottley", "https://www.youtube.com/feeds/videos.xml?channel_id=UCui4jxDaMb53Gdh-AZUTPAg"),
    # Chinese AI founder interviews / indie dev / creator monetization
    ("YT · 十字路口Crossing", "https://www.youtube.com/feeds/videos.xml?channel_id=UCqoy3g7ZH24j2mLOq_nbKrQ"),
    ("YT · 硅谷101", "https://www.youtube.com/feeds/videos.xml?channel_id=UCKV2yWPB3wn0RTZh3cTD8YA"),
    ("YT · Tinyfool的胡说八道", "https://www.youtube.com/feeds/videos.xml?channel_id=UCdhngtoCb1xRmJQqkS5DpfA"),
    ("YT · 盈夏AI轻创业", "https://www.youtube.com/feeds/videos.xml?channel_id=UC9y_dhqHFtMYQx8jfZqZCvA"),
]

# Verified podcasts, newsletters, news RSS, and blogs for Column 3.
SIDEHUSTLE_RSS_FEEDS = [
    ("Lenny's Newsletter", "https://www.lennysnewsletter.com/feed"),
    ("My First Million Podcast", "https://feeds.megaphone.fm/HS2300184645"),
    ("少数派 sspai", "https://sspai.com/feed"),
    ("阮一峰的网络日志", "https://www.ruanyifeng.com/blog/atom.xml"),
    (
        "Google News · AI副业实操",
        "https://news.google.com/rss/search?q="
        + quote('"AI 副业" 实操 OR 复盘 OR 访谈')
        + "&hl=zh-CN&gl=CN&ceid=CN:zh-Hans",
    ),
    (
        "Google News · 小红书AI变现",
        "https://news.google.com/rss/search?q="
        + quote('"小红书" AI 变现 复盘')
        + "&hl=zh-CN&gl=CN&ceid=CN:zh-Hans",
    ),
    (
        "Google News · 抖音AI副业",
        "https://news.google.com/rss/search?q="
        + quote('"抖音" AI 副业 实操')
        + "&hl=zh-CN&gl=CN&ceid=CN:zh-Hans",
    ),
    (
        "Google News · 独立开发者出海",
        "https://news.google.com/rss/search?q="
        + quote('"独立开发者" AI 出海 复盘 OR 收入 OR 访谈')
        + "&hl=zh-CN&gl=CN&ceid=CN:zh-Hans",
    ),
    (
        "Google News · Indie AI Interviews",
        "https://news.google.com/rss/search?q="
        + quote('("solo founder" OR "indie hacker") AI revenue (interview OR playbook)')
        + "&hl=en-US&gl=US&ceid=US:en",
    ),
    (
        "Bing News · AI副业访谈",
        "https://www.bing.com/news/search?q=" + quote("AI 副业 复盘 访谈") + "&format=rss",
    ),
]

HN_SHOW_HN_URL = (
    "https://hn.algolia.com/api/v1/search_by_date?tags=show_hn&numericFilters=points>40&hitsPerPage=30"
)
