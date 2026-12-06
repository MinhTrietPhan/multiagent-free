"""Render the final research report.

Reader-first: the question and the clean stories come first. Technical
diagnostics (pages read, blocked sites, filtered items, queries) live in a
compact footer, and extra detail only appears with ``HUB_RESEARCH_DEBUG=true``.

The report is assembled from whole blocks and never cuts an article summary
mid-sentence to hit the character budget; surplus stories are dropped with a
short "… còn N tin" note instead.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone

from ..processors.synthesize import SummaryItem
from ..state import ResearchState

DEFAULT_REPORT_CHARS = 3500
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
    "network_error": "lỗi mạng",
    "rate_limited": "429",
    "temporary_http_error": "HTTP lỗi",
    "not_found": "404",
    "thin_content": "nội dung mỏng",
}


def _report_chars() -> int:
    try:
        return max(800, min(6000, int(os.getenv("HUB_RESEARCH_REPORT_CHARS",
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
    if getattr(state, "llm_calls", 0):
        stats += f" · {state.llm_calls} lần gọi LLM"
    if state.stop_reason:
        stats += f" · dừng: {_clip_words(state.stop_reason, 110)}"
    footer.append(stats)
    return footer


def format_report(state: ResearchState, items: list[SummaryItem],
                  dropped: list[dict] | None = None) -> str:
    budget = _report_chars()
    target = state.min_items if state.intent == "digest" else None
    sources = sorted({item.domain for item in items if item.domain})
    count = (f"{len(items)}/{target} tin" if target and len(items) < target
             else f"{len(items)} tin")

    header = [f"## 🔎 {state.query}", ""]
    if items:
        context = f"*{count} · {len(sources)} nguồn*"
        if state.search_rounds:
            context = f"*{count} · {len(sources)} nguồn · {state.search_rounds} vòng*"
        if getattr(state, "deep", False):
            context = context[:-1] + " · deep*"
        header += [context, ""]
    answer = (getattr(state, "answer", "") or "").strip()
    if answer:
        # Deep mode: the direct, cited answer comes first; the items below are its sources.
        header += ["### Trả lời", _clip_words(answer, max(400, budget // 3)), "", "### Nguồn chính", ""]

    if not items:
        header += [
            "Chưa tìm được tin phù hợp để tóm tắt. Nguồn tìm thấy có thể bị chặn, "
            "quá ngắn hoặc trùng nhau.",
            "",
            "Thử câu hỏi cụ thể hơn, ví dụ: **“AI ở Việt Nam tuần này”** hoặc "
            "**“OpenAI ra mắt gì mới”**.",
            "",
        ]

    blocks = [_item_block(index, state, item)
              for index, item in enumerate(items, 1)]
    footer_lines = _footer(state, dropped or [])
    debug_lines = _debug_block(state)

    def render(selected: list[list[str]], omitted: int) -> str:
        body: list[str] = []
        for block in selected:
            body += block + [""]
        if omitted:
            body += [f"*… còn {omitted} tin chưa hiển thị.*", ""]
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
