"""Where a library lives, asked of the place that knows: PyPI and npm (free, no key, 0 LLM requests).

"so sánh requests, httpx và aiohttp": a model guesses addresses (python-requests.org is gone) and free search engines refuse
this computer now and then. The registry has the documentation address its makers wrote down. Only package names are sent.
"""
from __future__ import annotations

import os
import re

from ....cancel import Pool
from ....faults import swallowed
from ....schedules import fold
from .sites import _get

MOST = 5
_LIBRARY = re.compile(r"\b(?:thu vien|library|libraries|package|packages|goi (?:pip|npm|python))\b")
_NODE = re.compile(r"\b(?:javascript|typescript|node(?:\.?js)?|npm|react|vue|js|ts)\b")
_COMMON = {"python", "javascript", "typescript", "node", "nodejs", "npm", "pip", "library", "libraries", "package", "packages", "http", "https", "client", "server", "async", "sync", "api",
           "web", "json", "sql", "github", "compare", "comparison", "table", "performance", "benchmark", "features", "react", "vue", "java", "code"}
_DOCS = ("documentation", "docs", "doc", "homepage", "home", "home page", "website")


def named(question: str, keywords: list[str]) -> list[str]:
    """The libraries the question itself names: words the planner took for keywords and the user really wrote."""
    said = " ".join(fold(question).split())
    if not _LIBRARY.search(said):
        return []
    words = set(re.findall(r"[a-z][a-z0-9_.-]*[a-z0-9]", said))
    return [k for k in dict.fromkeys(k.strip().casefold() for k in keywords) if re.fullmatch(r"[a-z][a-z0-9_.-]{1,40}", k) and k in words and k not in _COMMON][:MOST]


def _home(name: str, node: bool, get) -> str:
    """The documentation (or home) page of one package; "" when the registry has none."""
    try:
        if node:
            return str(get(f"https://registry.npmjs.org/{name}/latest").json().get("homepage") or "")
        info = get(f"https://pypi.org/pypi/{name}/json").json().get("info") or {}
    except Exception:                                    # not a package, no network: searched for like anything else
        swallowed()
        return ""
    links = {str(k).casefold(): str(v) for k, v in (info.get("project_urls") or {}).items() if v}
    return next((links[k] for k in _DOCS if k in links), "") or str(info.get("docs_url") or info.get("home_page") or "") or f"https://pypi.org/project/{name}/"


def homes(question: str, keywords: list[str], get=_get) -> list[str]:
    names = named(question, keywords)
    if not names or os.getenv("HUB_RESEARCH_PACKAGES", "true").strip().lower() in {"0", "false", "no", "off"}:
        return []
    node = bool(_NODE.search(fold(question))) and "python" not in fold(question)
    with Pool(max_workers=MOST) as pool:
        found = list(pool.map(lambda n: _home(n, node, get), names))
    return [u for u in dict.fromkeys(found) if re.match(r"https?://[\w.-]+\.\w{2,}", u)]
