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

# Official Kaggle discussion forums & supplemental open community feeds for Column 1.
KAGGLE_PRODUCT_ANNOUNCEMENTS_FORUM = "product-announcements"
KAGGLE_YOUTUBE_FEED = ("YT · Kaggle", "https://www.youtube.com/feeds/videos.xml?user=kaggledotcom")
HN_KAGGLE_URL = (
    "https://hn.algolia.com/api/v1/search_by_date?query=kaggle&numericFilters=points>20&hitsPerPage=15"
)
# Exclude low-signal team-merge / recruiting / starter boilerplate / notebook-code promo threads.
KAGGLE_DISCUSSION_NOISE_RE = (
    r"(looking\s+(?:for|to)\b.{0,40}\b(?:team|teammate|teammates|merge|partner|group)\b|"
    r"seeking\b.{0,30}\b(?:team|teammate|teammates|merge)\b|"
    r"team\s*(?:up|merge|full)|join\s+(?:my|our)\s+team|"
    r"how\s+to\s+get\s+started\s*\+\s*competition|"
    r"hello\s+kagglers,\s*meet\s+the\s+organizing\s+team|"
    r"got\s+my\s+first\s+kaggle|certificate\s+achieved|"
    r"need\s+(?:a\s+)?teammate|want\s+to\s+merge|open\s+to\s+merge)"
)

# Column 2: First-hand official RSI / Agent Harness / Self-Improvement / Verifier sources.
# Every feed below was live-verified HTTP 200 valid RSS/Atom XML via proxy (zero secondary mirrors).
# Skipped (404 when probed): metr.org/rss.xml (use /feed.xml), sakana.ai/blog/rss.xml (use /feed.xml),
# anthropic.com/rss.xml, anthropic.com/news/rss.xml, primeintellect.ai/{rss,blog/rss,feed}.xml.
RSI_RSS_FEEDS = [
    # Official GitHub release Atom feeds for RSI / coding-agent / RLVR harnesses
    ("SWE-agent Releases", "https://github.com/SWE-agent/SWE-agent/releases.atom"),
    ("mini-swe-agent Releases", "https://github.com/SWE-agent/mini-swe-agent/releases.atom"),
    ("verl Releases", "https://github.com/verl-project/verl/releases.atom"),
    ("OpenRLHF Releases", "https://github.com/OpenRLHF/OpenRLHF/releases.atom"),
    ("DSPy Releases", "https://github.com/stanfordnlp/dspy/releases.atom"),
    ("OpenHands Releases", "https://github.com/OpenHands/OpenHands/releases.atom"),
    # Official lab & research blogs
    ("METR Blog", "https://metr.org/feed.xml"),
    ("Sakana AI Blog", "https://sakana.ai/feed.xml"),
    ("Google DeepMind Blog", "https://deepmind.google/blog/rss.xml"),
    ("OpenAI News", "https://openai.com/news/rss.xml"),
    ("BAIR Blog", "https://bair.berkeley.edu/blog/feed.xml"),
    ("Hugging Face Blog", "https://huggingface.co/blog/feed.xml"),
    # First-hand researcher & practitioner engineering blogs
    ("Interconnects", "https://www.interconnects.ai/feed"),
    ("Lil'Log", "https://lilianweng.github.io/index.xml"),
    ("Simon Willison", "https://simonwillison.net/atom/everything/"),
    ("Hamel Husain", "https://hamel.dev/index.xml"),
    ("Eugene Yan", "https://eugeneyan.com/rss/"),
    ("Sebastian Raschka", "https://magazine.sebastianraschka.com/feed"),
    ("Latent Space", "https://www.latent.space/feed"),
    ("Chip Huyen", "https://huyenchip.com/feed.xml"),
]

# General lab/author feeds that need light RSI / agent / eval keyword pre-filtering.
RSI_PREFILTER_SOURCES = {
    "Google DeepMind Blog",
    "OpenAI News",
    "Hugging Face Blog",
    "Simon Willison",
}

RSI_BLOG_PREFILTER_RE = (
    r"(self-improv|self-evolv|recursive|harness|scaffold|agent|swe-bench|coding agent|"
    r"verif|reward|rlvr|grpo|post-train|eval|benchmark|tool[- ]use|tool[- ]rout|"
    r"reasoning|test-time|multi-agent|memory|autonomous|research agent|dspy|verl|"
    r"openrlhf|sandbox|monitor|control|red-team|alignment|reflection|refinement)"
)

ARXIV_RSI_FEED = ("arXiv cs.AI+cs.LG+cs.SE+cs.CL", "https://rss.arxiv.org/rss/cs.AI+cs.LG+cs.SE+cs.CL")
HF_DAILY_PAPERS_URL = "https://huggingface.co/api/daily_papers"

# Tight keyword filter for arXiv RSS & HF Daily Papers (must match 1 priority phrase or 2 strong keywords).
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
    "interactive agent",
    "reasoning agent",
    "harness",
    "rubric",
    "llm-as-a-judge",
    "reward model",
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
    ("YT · Axton Liu", "https://www.youtube.com/feeds/videos.xml?channel_id=UCBj9S8TBRlCU4QnhTEOdWZQ"),
]

# Verified podcasts, newsletters, news RSS, and blogs for Column 3.
SIDEHUSTLE_RSS_FEEDS = [
    ("Lenny's Newsletter", "https://www.lennysnewsletter.com/feed"),
    ("My First Million Podcast", "https://feeds.megaphone.fm/HS2300184645"),
    ("Startups For the Rest of Us", "https://feeds.castos.com/mqv6"),
    # Xiaoyuzhou official feed.xyzfm.space enforces an IP ACL; public rsshub.bestblogs.dev mirrors return full show notes + official episode links.
    ("硬地骇客", "https://rsshub.bestblogs.dev/xiaoyuzhou/podcast/640ee2438be5d40013fe4a87"),
    ("42章经", "https://rsshub.bestblogs.dev/xiaoyuzhou/podcast/648b0b641c48983391a63f98"),
    ("张小珺Jùn｜商业访谈录", "https://rsshub.bestblogs.dev/xiaoyuzhou/podcast/626b46ea9cbbf0451cf5a962"),
    ("宝玉博客 (baoyu.io)", "https://baoyu.io/feed.xml"),
    ("少数派 sspai", "https://sspai.com/feed"),
    ("阮一峰的网络日志", "https://www.ruanyifeng.com/blog/atom.xml"),
    (
        "Google News · AI商业常识与复盘",
        "https://news.google.com/rss/search?q="
        + quote('AI (商业常识 OR 伪需求 OR 踩坑 OR 变现失败 OR 复盘) (创业 OR 副业 OR 独立开发者)')
        + "&hl=zh-CN&gl=CN&ceid=CN:zh-Hans",
    ),
    (
        "Google News · AI创业者深度访谈",
        "https://news.google.com/rss/search?q="
        + quote('AI (一人公司 OR 独立开发者 OR 创作者) (访谈 OR 对谈 OR 复盘) (变现 OR 定价 OR 留存)')
        + "&hl=zh-CN&gl=CN&ceid=CN:zh-Hans",
    ),
    (
        "Google News · Indie AI Postmortems",
        "https://news.google.com/rss/search?q="
        + quote('("solo founder" OR "indie hacker") AI (postmortem OR lessons OR revenue OR distribution OR interview)')
        + "&hl=en-US&gl=US&ceid=US:en",
    ),
]

HN_SHOW_HN_URL = (
    "https://hn.algolia.com/api/v1/search_by_date?tags=show_hn&numericFilters=points>40&hitsPerPage=30"
)
