"""How the user wants the sources, read by code from the user's own words.

"lấy nguồn chính thức" → only the makers' own pages count, and the answer says when it had to use another one.
"tổng hợp từ 10 website khác nhau" → ten different sites, one page each, and the answer says how many there really were.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlparse

from ...schedules import fold

MOST_SITES = 15
_OFFICIAL = re.compile(r"\b(?:nguon|trang|web(?:site)?|tai lieu|gia|thong tin|link|kenh|bao gia)(?: \w+){0,3}? (?:chinh thuc|chinh chu|chinh hang)\b|\bofficial (?:source|site|page|doc|pric)\w*|\btrang chu cua hang\b|\btu (?:chinh )?hang\b")
_SITES = re.compile(r"\b(?P<n>\d{1,2}|hai|ba|bon|nam|sau|bay|tam|chin|muoi) (?:(?:trang )?web(?:site)?s?|trang(?: bao| mang| web)?|nguon|bao|to bao|site|sources?|websites)\b")
_NUMBERS = {"hai": 2, "ba": 3, "bon": 4, "nam": 5, "sau": 6, "bay": 7, "tam": 8, "chin": 9, "muoi": 10}
_SHARED = {"co", "com", "org", "net", "gov", "edu", "ac", "or", "ne", "go"}


@dataclass(frozen=True)
class Wishes:
    official: bool = False
    sites: int = 0                       # different websites wanted; 0 = not said


def read(asked: str) -> Wishes:
    said = " ".join(fold(asked).split())
    found = _SITES.search(said)
    count = (_NUMBERS.get(found["n"]) or int(found["n"])) if found else 0
    return Wishes(bool(_OFFICIAL.search(said)), min(MOST_SITES, count) if count >= 2 else 0)


def site(url_or_host: str) -> str:
    """The website a page belongs to: vi.wikipedia.org and en.wikipedia.org are one."""
    host = (urlparse(url_or_host).hostname if "//" in url_or_host else url_or_host) or ""
    parts = host.lower().removeprefix("www.").split(".")
    keep = 3 if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in _SHARED else 2
    return ".".join(parts[-keep:])


def is_official(url_or_host: str, domains: list[str]) -> bool:
    host = ((urlparse(url_or_host).hostname if "//" in url_or_host else url_or_host) or "").lower().removeprefix("www.")
    return any(host == d or host.endswith("." + d) or site(host) == site(d) and d.count(".") == 1 for d in domains)
