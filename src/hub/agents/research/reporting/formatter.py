"""Render the final research report.

Two forms. The chat gets ``format_compact``: the answer and one line of sites. Everything about where it came from
(``format_sources``: each page, what it said, link, statistics) waits behind ``/sources`` and its button.
``format_report`` is the two in one text, for other agents and for ``HUB_RESEARCH_DEBUG=true``.

Reader-first: the question, then the cited answer (questions and claims) or the overview and
the clean stories (news). Sources are numbered so every [n] in the answer leads to a link.
Technical diagnostics (pages read, blocked sites, filtered items, reading rounds) live in a
compact footer, and extra detail only appears with ``HUB_RESEARCH_DEBUG=true``.

The report is assembled from whole blocks and never cuts an article summary
mid-sentence to hit the character budget; surplus stories are dropped with a
short "… còn N tin" note instead.
"""
from __future__ import annotations

import os
import re
from datetime import datetime, timezone

from ..processors.synthesize import SummaryItem
from ..state import ResearchState

DEFAULT_REPORT_CHARS = 7000
_DROP_LABELS = {
    "duplicate": "trùng lặp",
    "clickbait": "giật tít",
    "off-topic": "ngoài chủ đề",
    "thin": "quá ngắn",
    "unknown-url": "URL lạ",
    "filtered": "đã lọc",
}
_FAILURE_LABELS = {
    "access_denied": "401/403",
    "access_challenge": "CAPTCHA",
    "login_required": "cần đăng nhập",
    "network_error": "lỗi mạng",
    "rate_limited": "429",
    "temporary_http_error": "HTTP lỗi",
    "not_found": "404",
    "thin_content": "nội dung mỏng",
}


def _report_chars() -> int:
    try:
        return max(800, min(20000, int(os.getenv("HUB_RESEARCH_REPORT_CHARS",
                                               str(DEFAULT_REPORT_CHARS)))))
    except ValueError:
        return DEFAULT_REPORT_CHARS


def _debug() -> bool:
    return os.getenv("HUB_RESEARCH_DEBUG", "false").strip().lower() in {
        "1", "true", "yes", "on",
    }


def _when(published_at: str | None) -> str:
    if not published_at:
        return ""
    lowered = published_at.lower().strip()
    if lowered in {"yesterday", "hôm qua"}:
        return "hôm qua"
    try:
        value = datetime.fromisoformat(published_at.replace("Z", "+00:00"))
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        hours = max(0.0, (datetime.now(timezone.utc) - value).total_seconds() / 3600)
        if hours < 1:
            return "vừa xong"
        if hours < 24:
            return f"{int(hours)} giờ trước"
        if hours < 24 * 7:
            return f"{int(hours // 24)} ngày trước"
        return value.strftime("%d/%m/%Y")
    except (ValueError, TypeError, OverflowError):
        return published_at[:24]


def _drop_summary(dropped: list[dict]) -> str:
    counts: dict[str, int] = {}
    for entry in dropped:
        reason = str(entry.get("reason") or "filtered")
        label = _DROP_LABELS.get(reason, reason[:24])
        counts[label] = counts.get(label, 0) + 1
    if not counts:
        return ""
    return " · ".join(f"{count} {label}" for label, count in counts.items())


def _failure_summary(failures: list[dict]) -> str:
    parts: list[str] = []
    seen: set[str] = set()
    for failure in failures:
        domain = str(failure.get("domain") or "").strip()
        if not domain or domain in seen:
            continue
        seen.add(domain)
        label = _FAILURE_LABELS.get(str(failure.get("category") or ""), "lỗi")
        parts.append(f"{domain} ({label})")
        if len(parts) >= 3:
            break
    if len(seen) > 3:
        parts.append(f"+{len(seen) - 3}")
    return ", ".join(parts)


def _clip_words(text: str, limit: int) -> str:
    """Shorten a log line at a word boundary (never in the middle of a word)."""
    if len(text) <= limit:
        return text
    cut = text.rfind(" ", 0, max(1, limit - 1))
    return text[: cut if cut > 20 else limit - 1].rstrip(" ,;:·") + " …"


def _meta_line(state: ResearchState, item: SummaryItem) -> str:
    parts: list[str] = []
    if item.domain:
        parts.append(item.domain)
    when = _when(item.published_at)
    if when:
        parts.append(when)
    if item.independent >= 2:
        parts.append(f"{item.independent} nguồn đưa tin")
    elif state.intent == "verify":
        parts.append("chưa đủ nguồn độc lập")
    else:
        parts.append("chưa có nguồn thứ hai")
    return " · ".join(parts)


def _item_block(index: int, state: ResearchState, item: SummaryItem) -> list[str]:
    block = [f"**{index}. {item.headline}**"]
    if item.summary:
        block.append(item.summary)
    meta = _meta_line(state, item)
    if meta:
        block.append(f"*{meta}*")
    block.append(item.url)
    return block


def _source_block(index: int, state: ResearchState, item: SummaryItem) -> list[str]:
    """Compact source entry under an answer: number, title, site, date, what it contributed."""
    meta = " · ".join(part for part in (item.domain, _when(item.published_at)) if part)
    block = [f"**[{index}] {item.headline}**" + (f" — *{meta}*" if meta else "")]
    if item.summary:
        block.append(item.summary)
    block.append(item.url)
    return block


def _debug_block(state: ResearchState) -> list[str]:
    if not _debug():
        return []
    lines = ["", "**Chẩn đoán**"]
    if state.queries_tried:
        queries = ", ".join(f"“{query[:70]}”" for query in state.queries_tried[:4])
        lines.append(f"- Truy vấn: {queries}")
    if state.plan:
        lines.append(f"- Intent: `{state.plan.intent}` · nguồn ưu tiên: "
                     f"{', '.join(state.plan.domains) or 'không'}")
    if state.blocked_domains:
        lines.append(f"- Bỏ qua domain bị chặn: {', '.join(sorted(state.blocked_domains))}")
    for action in [a for a in state.actions if a.startswith(("READ", "FOLLOW"))][:6]:
        lines.append(f"- {action[:180]}")
    for warning in state.warnings[:6]:
        lines.append(f"- {warning[:180]}")
    return lines


def _footer(state: ResearchState, dropped: list[dict]) -> list[str]:
    footer: list[str] = []
    filtered = _drop_summary(dropped)
    if filtered:
        footer.append(f"Đã lọc: {filtered}")
    failures = _failure_summary(state.fetch_failures)
    if failures:
        footer.append(f"Không đọc được: {failures}")
    stats = f"Đã đọc {state.fetched_count}/{state.max_pages} trang"
    if state.search_rounds:
        stats += f" · {state.search_rounds} vòng"
    followed = sum(1 for article in state.articles if getattr(article, "via", ""))
    if followed:
        stats += f" · mở {followed} link nguồn"
    if getattr(state, "notes", None):
        stats += f" · {len(state.notes)} ghi chú"
    if getattr(state, "llm_calls", 0):
        stats += f" · {state.llm_calls} lần gọi LLM"
    if state.stop_reason:
        stats += f" · dừng: {_clip_words(state.stop_reason, 110)}"
    footer.append(stats)
    return footer


_CITED = re.compile(r"\[(\d{1,2})\]")
LINE_SITES = 4                       # sites named under the answer; the others are behind the button


def _link(label: str, url: str, linked: bool) -> str:
    return f"[{label}]({url.replace('(', '%28').replace(')', '%29').replace(' ', '%20')})" if linked else label


def _nothing(question_like: bool) -> str:
    if question_like:
        return ("Chưa tìm được trang nào trả lời câu này: trang tìm thấy bị chặn, quá ngắn hoặc lạc đề.\n\n"
                "Thử nêu cụ thể hơn (tên sản phẩm, phiên bản, năm) hoặc dùng `/research deep …` để tìm rộng hơn.")
    return ("Chưa tìm được tin phù hợp: nguồn bị chặn, quá ngắn hoặc trùng nhau.\n\n"
            "Thử cụ thể hơn, ví dụ: “AI ở Việt Nam tuần này”.")


def format_compact(state: ResearchState, items: list[SummaryItem], linked: bool = False) -> str:
    """What the user asked for and nothing else. ``linked``: site names are links (chat apps), else plain names."""
    question_like = state.intent in {"answer", "verify"}
    answer = (getattr(state, "answer", "") or "").strip()
    if not items:
        return _nothing(question_like)
    if question_like and answer:
        cited = [int(n) for n in dict.fromkeys(_CITED.findall(answer)) if 0 < int(n) <= len(items)]
        if not cited:                        # nothing in the answer comes from these pages: do not dress it up with them
            return answer
        shown = cited[:max(LINE_SITES, state.wishes.sites)]
        names = [_link(f"{n} {items[n - 1].domain or 'link'}", items[n - 1].url, linked) for n in shown]
        rest = len(items) - len(shown)
        return f"{answer}\n\nNguồn: " + " · ".join(names) + (f" · +{rest}" if rest else "")
    lines = [f"**{(state.question or state.query).strip()}**", ""]
    if question_like:
        lines = ["Chưa viết được câu trả lời (Gemini lỗi hoặc hết lượt). Các trang liên quan nhất:", ""]
        items = items[:3]
    elif answer and getattr(state, "deep", False):
        lines += [answer, ""]
    for index, item in enumerate(items, 1):
        meta = " · ".join(part for part in (_link(item.domain or "link", item.url, linked), _when(item.published_at)) if part)
        lines += [f"**{index}. {item.headline}**", *([item.summary] if item.summary else []), meta, ""]
    return "\n".join(lines).strip()


def format_sources(state: ResearchState, items: list[SummaryItem], dropped: list[dict] | None = None) -> str:
    """Behind "Xem thêm nguồn": every page with its link, then how the search went."""
    lines = [f"**📚 Nguồn: {(state.question or state.query).strip()}**", ""]
    budget = _report_chars()
    for index, item in enumerate(items, 1):
        block = [*_source_block(index, state, item), ""]
        if len("\n".join(lines + block)) > budget:
            lines += [f"… còn {len(items) - index + 1} nguồn.", ""]
            break
        lines += block
    missing = (getattr(state, "missing", "") or "").strip()
    if missing and not getattr(state, "reader_done", False):
        lines.append(f"Chưa tìm được: {_clip_words(missing, 200)}")
    lines += [_clip_words(w, 200) for w in state.warnings if w.startswith("Bước")]
    return "\n".join(lines + _footer(state, dropped or [])).strip()


def format_report(state: ResearchState, items: list[SummaryItem],
                  dropped: list[dict] | None = None) -> str:
    budget = _report_chars()
    question_like = state.intent in {"answer", "verify"}
    target = state.min_items if state.intent == "digest" else None
    sources = sorted({item.domain for item in items if item.domain})
    unit = "nguồn" if question_like else "tin"
    count = (f"{len(items)}/{target} {unit}" if target and len(items) < target
             else f"{len(items)} {unit}")

    title = (getattr(state, "question", "") or state.query).strip()
    header = [f"## 🔎 {title}", ""]
    if items:
        context = f"*{count} · {len(sources)} trang web*" if question_like else f"*{count} · {len(sources)} nguồn*"
        if state.search_rounds:
            context = context[:-1] + f" · {state.search_rounds} vòng*"
        if getattr(state, "deep", False):
            context = context[:-1] + " · deep*"
        header += [context, ""]
    answer = (getattr(state, "answer", "") or "").strip()
    if answer:
        share = 0.75 if question_like else 0.35
        heading = "### Trả lời" if question_like else "### Tổng quan"
        listing = "### Nguồn" if question_like else "### Tin chính"
        header += [heading, _clip_words(answer, max(400, int(budget * share))), "", listing, ""]
    missing = (getattr(state, "missing", "") or "").strip()

    if not items:
        if question_like:
            header += [
                "Chưa tìm được trang nào đủ liên quan để trả lời. Nguồn tìm thấy có thể bị chặn, "
                "quá ngắn hoặc lạc đề.",
                "",
                "Thử nêu cụ thể hơn (tên sản phẩm, phiên bản, năm) hoặc dùng **/research deep …** "
                "để tìm rộng hơn.",
                "",
            ]
        else:
            header += [
                "Chưa tìm được tin phù hợp để tóm tắt. Nguồn tìm thấy có thể bị chặn, "
                "quá ngắn hoặc trùng nhau.",
                "",
                "Thử câu hỏi cụ thể hơn, ví dụ: **“AI ở Việt Nam tuần này”** hoặc "
                "**“OpenAI ra mắt gì mới”**.",
                "",
            ]

    render_item = _source_block if (question_like and answer) else _item_block
    blocks = [render_item(index, state, item) for index, item in enumerate(items, 1)]
    footer_lines = _footer(state, dropped or [])
    if missing and not getattr(state, "reader_done", False) and question_like:
        footer_lines.insert(0, f"Còn thiếu: {_clip_words(missing, 160)}")
    debug_lines = _debug_block(state)

    def render(selected: list[list[str]], omitted: int) -> str:
        body: list[str] = []
        for block in selected:
            body += block + [""]
        if omitted:
            body += [f"*… còn {omitted} {unit} chưa hiển thị.*", ""]
        tail: list[str] = []
        if footer_lines:
            tail += ["---"] + [f"`{line}`" for line in footer_lines]
        tail += debug_lines
        return "\n".join(header + body + tail).strip()

    selected = list(blocks)
    while selected:
        text = render(selected, len(blocks) - len(selected))
        if len(text) <= budget:
            return text
        selected.pop()

    # No story fits: keep the diagnostic footer, but never cut a sentence.
    text = render([], len(blocks))
    if len(text) <= budget:
        return text
    footer_lines[:] = footer_lines[-1:]
    text = render([], 0 if not blocks else len(blocks))
    if len(text) <= budget:
        return text
    return _clip_words(text, budget - 1)
