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
_KIND = re.compile(r"\b(?:framework|frameworks|orm|sdk|module|modules|npm|pip)\b")
_LANGUAGE = re.compile(r"\b(?:python|javascript|typescript|node(?:\.?js)?|npm|pip)\b")
_COMPARED = re.compile(r"\b(?:so sanh|khac nhau|khac gi|compare|comparison|difference|vs|versus|nen chon|nen dung)\b")
_FORMATS = {"excel", "pdf", "csv", "xml", "html", "css", "yaml", "word", "docx", "xlsx", "text", "image", "video", "audio", "email", "database", "speed", "memory", "rust", "go", "ruby", "php", "kotlin", "swift"}
_JOINS = {",", "/", "&", "vs", "vs.", "versus", "và", "va", "and", "với", "voi", "hay", "hoặc", "hoac", "or"}
_LAST = {"&", "và", "va", "and", "hay", "hoặc", "hoac", "or"}
_SYLLABLE = re.compile(r"(?:ngh|ng|nh|gh|gi|kh|ph|th|tr|ch|qu|[bcdghklmnprstvx])?[aeiouy]{1,3}(?:ng|nh|ch|[cmnpt])?")         # Vietnamese typed without accents
_DOCS = ("documentation", "docs", "doc", "homepage", "home", "home page", "website")


def named(question: str, keywords: list[str]) -> list[str]:
    """The libraries the question itself names: words the planner took for keywords and the user really wrote."""
    said = " ".join(fold(question).split())
    if not _LIBRARY.search(said):
        return []
    words = set(re.findall(r"[a-z][a-z0-9_.-]*[a-z0-9]", said))
    return [k for k in dict.fromkeys(k.strip().casefold() for k in keywords) if re.fullmatch(r"[a-z][a-z0-9_.-]{1,40}", k) and k in words and k not in _COMMON][:MOST]


def listed(question: str) -> list[str]:
    """"so sánh thư viện requests, httpx và aiohttp" → the three names, read without a model: its plan may fail or leave them out."""
    said = " ".join(fold(question).split())
    if not _COMPARED.search(said) or not (_LIBRARY.search(said) or _KIND.search(said) and _LANGUAGE.search(said)):
        return []
    words = [w.strip(".?!:;()\"'`") or w for w in re.findall(r"[^\s,/&]+|[,/&]", question.casefold())]

    def name(word: str) -> bool:
        return bool(re.fullmatch(r"[a-z][a-z0-9_.-]{1,40}", word)) and word not in _COMMON | _FORMATS | _JOINS and not _SYLLABLE.fullmatch(word)
    at = 0
    while at < len(words):
        found, last = [words[at]] if name(words[at]) else [], False
        at += 1
        while found and at < len(words) and words[at] in _JOINS:
            joint = words[at]
            after = at + 2 if joint == "," and at + 1 < len(words) and words[at + 1] in _LAST else at + 1      # ", và"
            if last and joint == "," and after == at + 1 or after >= len(words) or not name(words[after]):
                break                                      # "A, B và C, lập bảng": the list ended at C
            last = last or words[after - 1] in _LAST
            found.append(words[after])
            at = after + 1
        if len(found) >= 2:
            return list(dict.fromkeys(found))[:MOST]
    return []


_REPO = re.compile(r"https?://(?:www\.)?(?:github|gitlab)\.com/[\w.-]+/[\w.-]+?(?=\.git$|/?$)")
_ALSO: dict[str, str] = {}               # documentation page → the makers' repository, or their page at the registry


def instead(home: str) -> str:
    """The makers' other page, for documentation that refuses programs (readthedocs does, now and then); "" = none."""
    return _ALSO.get(home, "")


def _repository(links) -> str:
    return next((m.group(0) for link in links if (m := _REPO.match(str(link or "").removeprefix("git+")))), "")


def _home(name: str, node: bool, get, sure: bool = True) -> str:
    """The documentation (or home) page of one package; "" when the registry has none."""
    try:
        if node:
            info = get(f"https://registry.npmjs.org/{name}/latest").json()
            home, kept = str(info.get("homepage") or ""), info.get("repository")
            _ALSO[home] = _repository([kept.get("url") if isinstance(kept, dict) else kept])
            return home
        info = get(f"https://pypi.org/pypi/{name}/json").json().get("info") or {}
    except Exception:                                    # not a package, no network: searched for like anything else
        swallowed()
        return ""
    links = {str(k).casefold(): str(v) for k, v in (info.get("project_urls") or {}).items() if v}
    docs = next((v for k, v in links.items() if re.match(r"(?:docs?|documentation)\b(?!.*(?:change|release|news))", k)), "")         # aiohttp: "Docs: RTD"
    if not sure and not (docs or info.get("docs_url") or any(k in links for k in _DOCS)):
        return ""                                        # a word that happens to be a package too
    page = f"https://pypi.org/project/{name}/"
    home = docs or next((links[k] for k in _DOCS if k in links), "") or str(info.get("docs_url") or info.get("home_page") or "") or page
    _ALSO[home] = _repository(links.values()) or page
    return home


def homes(question: str, keywords: list[str], get=_get) -> list[str]:
    known = named(question, keywords)
    names = list(dict.fromkeys([*known, *listed(question)]))[:MOST]
    if not names or os.getenv("HUB_RESEARCH_PACKAGES", "true").strip().lower() in {"0", "false", "no", "off"}:
        return []
    node = bool(_NODE.search(fold(question))) and "python" not in fold(question)
    with Pool(max_workers=MOST) as pool:
        found = list(pool.map(lambda n: _home(n, node, get, n in known), names))
    return [u for u in dict.fromkeys(found) if re.match(r"https?://[\w.-]+\.\w{2,}", u)]
