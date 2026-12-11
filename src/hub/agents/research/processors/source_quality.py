from urllib.parse import urlparse

# Curated starting list. It is a heuristic, not a factual guarantee of credibility.
# The planner sees it as examples, and the ranking boosts these domains; pages outside
# the list are still accepted when they are relevant.
TRUSTED_DOMAINS = {
    # Wire services and international outlets
    "reuters.com": 1.0, "apnews.com": 1.0, "bbc.com": 0.95, "bbc.co.uk": 0.95,
    "theguardian.com": 0.9, "nytimes.com": 0.9, "arstechnica.com": 0.9,
    "technologyreview.com": 0.9, "nature.com": 1.0, "science.org": 1.0,
    "bloomberg.com": 0.9, "ft.com": 0.9, "wsj.com": 0.9, "cnbc.com": 0.85,
    "techcrunch.com": 0.8, "theverge.com": 0.8, "wired.com": 0.8,
    # Vietnamese outlets (general + technology)
    "vnexpress.net": 0.9, "tuoitre.vn": 0.85, "thanhnien.vn": 0.85,
    "nhandan.vn": 0.85, "vietnamnet.vn": 0.8, "vtv.vn": 0.8,
    "dantri.com.vn": 0.75, "znews.vn": 0.75, "thesaigontimes.vn": 0.75,
    "vietnamplus.vn": 0.8, "cafef.vn": 0.7, "genk.vn": 0.7, "ictnews.vn": 0.7,
    "baochinhphu.vn": 0.9, "chinhphu.vn": 0.9, "sbv.gov.vn": 0.95, "gso.gov.vn": 0.95,
    # Vendors (primary source for their own announcements and docs)
    "openai.com": 0.85, "deepmind.google": 0.85, "ai.google": 0.85, "blog.google": 0.85,
    "nvidia.com": 0.85, "microsoft.com": 0.85, "anthropic.com": 0.85, "apple.com": 0.85,
    "developers.google.com": 0.9, "cloud.google.com": 0.85, "learn.microsoft.com": 0.9,
    "aws.amazon.com": 0.85, "docs.aws.amazon.com": 0.9,
    # Reference, documentation and technical communities
    "wikipedia.org": 0.8, "britannica.com": 0.85, "arxiv.org": 0.85,
    "developer.mozilla.org": 0.95, "docs.python.org": 0.95, "python.org": 0.9,
    "pypi.org": 0.85, "npmjs.com": 0.8, "readthedocs.io": 0.8, "github.com": 0.75,
    "stackoverflow.com": 0.75, "stackexchange.com": 0.7, "kernel.org": 0.9,
    "w3.org": 0.95, "ietf.org": 0.95, "rfc-editor.org": 0.95,
    "who.int": 0.95, "worldbank.org": 0.9, "imf.org": 0.9, "oecd.org": 0.9,
}

APPROVED_DOMAINS = tuple(sorted(TRUSTED_DOMAINS))

# Aggregators republish other outlets and hide the original publisher.
# They are allowed (sometimes the only copy), but never treated as a quality
# source and never counted as a "hotness" vote on their own.
AGGREGATOR_DOMAINS = {
    "msn.com", "yahoo.com", "news.google.com", "bing.com", "flipboard.com",
    "news.yahoo.com", "au.news.yahoo.com", "baomoi.com",
}

# Content farms, user-generated mirrors and SEO spam: kept as a last resort only.
LOW_QUALITY_DOMAINS = {
    "pinterest.com", "quora.com", "scribd.com", "slideshare.net", "coursehero.com",
    "studocu.com", "tiktok.com", "facebook.com", "instagram.com", "x.com", "twitter.com",
}


def host_of(url: str) -> str:
    return (urlparse(url).hostname or "").lower().removeprefix("www.")


def _matches(host: str, domains) -> bool:
    return any(host == domain or host.endswith("." + domain) for domain in domains)


def is_aggregator(url: str) -> bool:
    return _matches(host_of(url), AGGREGATOR_DOMAINS)


def is_approved(url: str) -> bool:
    return _matches(host_of(url), TRUSTED_DOMAINS)


def source_score(url: str) -> float:
    host = host_of(url)
    if is_aggregator(url):
        return 0.25
    if _matches(host, LOW_QUALITY_DOMAINS):
        return 0.2
    if host in TRUSTED_DOMAINS:
        return TRUSTED_DOMAINS[host]
    for domain, score in TRUSTED_DOMAINS.items():
        if host.endswith("." + domain):
            return score
    if host.endswith((".gov", ".gov.vn", ".gov.uk", ".gouv.fr", ".europa.eu", ".int")):
        return 0.85
    if host.endswith((".edu", ".edu.vn", ".ac.uk", ".ac.jp")):
        return 0.75
    if host.startswith(("docs.", "developer.", "developers.", "learn.", "api.")):
        return 0.75                       # first-party documentation sites
    return 0.4


def official_boost(url: str, terms: list[str]) -> float:
    """A host that carries the subject's own name (fastapi.tiangolo.com for "FastAPI") is likely the primary source."""
    host = host_of(url)
    if not host or is_aggregator(url):
        return 0.0
    labels = set(host.replace("-", ".").split("."))
    return 0.15 if any(len(term) >= 4 and term in labels for term in terms) else 0.0
