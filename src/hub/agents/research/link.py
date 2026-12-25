"""Summarize (or answer a question about) one web page the user pasted: 1 Gemini request.

Python fetches the page with the research fetcher (public HTTP(S) only: localhost, private IPs
and URLs with credentials are refused; tables kept, PDFs read; pages are cached 24h), keeps the lead sentence plus the
sentences that match the question (``HUB_LINK_CHARS``), and sends only that text and the domain,
never the full URL. Without an LLM (``HUB_RESEARCH_LLM=false`` or an error) the first sentences
are shown instead.

A question about an app ("cách dùng", "dùng để làm gì") that its page does not answer, or whose page cannot be read, goes
on to ``howto``: help centre, articles, then a tutorial video.
"""
from __future__ import annotations

import os
import re
from contextlib import nullcontext
from urllib.parse import urlparse

from ... import draft, video
from ...faults import swallowed
from ...model_router import get_llm
from ...progress import report
from . import howto, repo
from .collectors.fetch import PASTE_TIP, describe_failure, fetch_page, validate_public_url
from .collectors.sites import github_target, is_known_site, youtube_id
from .controller.pipeline import CachedFetcher
from .controller.planner import llm_enabled
from .processors.synthesize import _text, first_sentences, key_sentences
from .ranking.engine import query_terms

URL_RE = re.compile(r"https?://[^\s<>\"'`]+", re.IGNORECASE)
DEFAULT_LINK_CHARS = 12000
MIN_TEXT_CHARS = 200
_TRAILING = ".,;:!?)]}>…”’\""


def find_url(text: str) -> str | None:
    match = URL_RE.search(text or "")
    return match.group(0).rstrip(_TRAILING) if match else None


def _link_chars() -> int:
    try:
        return max(1500, min(40000, int(os.getenv("HUB_LINK_CHARS", str(DEFAULT_LINK_CHARS)))))
    except ValueError:
        return DEFAULT_LINK_CHARS


def _domain(url: str) -> str:
    return (urlparse(url).hostname or "").lower().removeprefix("www.")


def build_link_prompt(question: str, domain: str, published: str | None, body: str, steps: bool = False) -> str:
    asked = question or "Tóm tắt trang này."
    when = f", đăng ngày {published[:10]}" if published else ""
    return (
        f"Người dùng gửi một trang web ({domain}{when}) và hỏi: {asked}\n\n"
        "Dưới đây là các câu chính đã trích từ trang. Chỉ dùng thông tin này, không bịa, không thêm kiến thức ngoài.\n"
        "<page>\n" + body + "\n</page>\n\n"
        "Trả lời tiếng Việt:\n"
        "- Dòng đầu: tiêu đề ngắn của trang, in đậm.\n"
        "- Nếu người dùng hỏi điều cụ thể: CHỈ trả lời điều đó, 1-4 câu; nói rõ nếu trang không có thông tin.\n"
        "- Nếu chỉ nhờ đọc/tóm tắt: 3-5 gạch đầu dòng ngắn, mỗi dòng một ý chính; giữ số liệu, tên riêng, ngày tháng.\n"
        "- Không chép lại URL."
        + (f"\n- Người dùng muốn được chỉ cách làm. Trang có các bước cụ thể (bấm gì, ở đâu) thì viết thành các bước đánh số. "
           f"Trang chỉ giới thiệu, quảng cáo, không có các bước đó thì CHỈ trả lời đúng một từ: {howto.MISSING}" if steps else "")
    )


def summarize_link(text: str, *, fetcher=None, llm_factory=None, enabled: bool | None = None,
                   validator=validate_public_url, guide=None) -> str:
    url = find_url(text)
    if not url:
        return "Không thấy link http(s) nào trong tin nhắn."
    question = " ".join((text or "").replace(url, " ").split()).strip(" :-–.,;")
    try:
        validator(url)
    except ValueError as exc:
        if "không tìm thấy trang" in str(exc):
            return f"Không mở được link này: {exc}."
        return (f"Không mở link này: {exc}. Chỉ đọc được trang công khai; web app chạy trên máy bạn "
                "(localhost) thì dùng /browse.")
    if llm_enabled(enabled) and repo.wants_code(url, question):          # the code itself, not only the README
        try:
            return f"## 🔗 {'/'.join(github_target(url)[1:3])}\n\n{repo.analyse(url, question, (llm_factory or get_llm)('research'))}\n\n{url}"
        except Exception:                                                # GitHub's hourly limit, no quota: what the page says is left
            swallowed()
    fetch = fetcher or CachedFetcher(fetch_page, _cache_ttl())
    report(f"Tải trang {_domain(url)}…")
    guide = guide or howto.guide

    def look_up(page: str = "", links=None) -> str:
        """The steps from elsewhere ("" = not that kind of question, or nothing found)."""
        if not llm_enabled(enabled) or is_known_site(url) or not howto.can_help(url, question):
            return ""
        try:
            return guide(url, question, page, links, llm_factory=llm_factory)
        except Exception:
            swallowed()
            return ""
    watched = youtube_id(url) if llm_enabled(enabled) and video.enabled() else None
    try:
        result = fetch(url)
    except Exception as exc:
        if not watched:
            gone = getattr(exc, "category", "") in {"not_found", "network_error"}      # a wrong link: say so, do not guess an app
            found = "" if gone else look_up()
            return f"*Không đọc được trang {_domain(url)}, nên tôi tìm ở nơi khác.*\n\n{found}" if found else describe_failure(exc, url)
        if getattr(exc, "category", "") == "not_found":
            return "Không mở được video này: link sai, hoặc video đã bị xoá, để riêng tư."
        try:                                             # the page is not everything: Gemini reads the video itself
            return f"## 🎬 YouTube\n\n{video.watch_youtube(url, question, llm_factory=llm_factory)}\n\n{url}"
        except Exception:
            swallowed()
            return describe_failure(exc, url)
    links = list(result[3] or []) if isinstance(result, tuple) and len(result) > 3 else []
    body, final_url, published = (tuple(result) + (None,))[:3] if isinstance(result, tuple) else (result, url, None)
    body, final_url = body or "", final_url or url
    domain = _domain(final_url) or _domain(url)
    if len(body.strip()) < MIN_TEXT_CHARS and not is_known_site(url):
        if found := look_up("", links):
            return f"*Trang {domain} không có chữ đọc được, nên tôi tìm ở nơi khác.*\n\n{found}"
        return (f"Trang {domain} gần như không có nội dung chữ đọc được (có thể cần đăng nhập, "
                f"bị chặn hoặc chỉ hiển thị bằng JavaScript). {PASTE_TIP}")
    terms = query_terms(question) or query_terms(body[:400])
    excerpt = key_sentences(body, list(terms), _link_chars())
    header = [f"## 🔗 {domain}", ""]
    meta = (published or "")[:10]
    answer = ""
    if watched:
        try:
            answer = video.watch_youtube(url, question, body, llm_factory)
            header[0] = f"## 🎬 {(re.match(r'Video YouTube: (.+)', body) or [domain, domain])[1]}"
        except Exception as exc:                         # private, live, blocked, no quota: what the page says is left
            why = str(exc) if isinstance(exc, video.VideoError) else "Gemini không mở được video này"
            meta += (" · " if meta else "") + f"Chưa xem được video ({why.rstrip('.')}), chỉ dựa trên tiêu đề và mô tả"
    steps = howto.wants_steps(question) and not is_known_site(url)
    if not answer and llm_enabled(enabled):
        report("Tóm tắt trang…")
        try:
            with draft.showing() if not steps else nullcontext():          # its one-word answer is for the hub
                response = (llm_factory or get_llm)("research").invoke(
                    build_link_prompt(question, domain, published, excerpt, steps))
            answer = _text(getattr(response, "content", response)).strip()
            if steps and (howto.without_mark(answer)[0] or not howto.has_steps(answer)):
                if found := look_up(excerpt, links):
                    return f"*Trang {domain} không chỉ rõ các bước, nên tôi tìm thêm ở nơi khác.*\n\n{found}"
                if howto.without_mark(answer)[0]:
                    answer = f"Trang này chỉ giới thiệu, không có hướng dẫn, và tôi cũng chưa tìm được ở nơi khác.\n\n{first_sentences(body, count=4, max_chars=700)}"
        except Exception as exc:
            meta += (" · " if meta else "") + f"LLM lỗi ({type(exc).__name__}), dùng trích đoạn"
    if not answer:
        answer = first_sentences(body, count=4, max_chars=700)
    return "\n".join(header + ([f"*{meta}*", ""] if meta else []) + [answer, "", final_url])


def _cache_ttl() -> int:
    try:
        return max(0, int(os.getenv("HUB_RESEARCH_FETCH_CACHE_TTL", "86400")))
    except ValueError:
        return 86400
