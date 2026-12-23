"""An agent's Markdown as Telegram can show it: HTML with a few tags, in messages of limited length. Pure functions."""
from __future__ import annotations

import html
import re

TELEGRAM_MAX_LENGTH = 3900
_FENCE = "```"
_TAG = re.compile(r"<(/?)([a-z]+)[^>]*>")


def clean_agent_output(text: str) -> str:
    """Remove leaked internal file-request control payloads, not ordinary JSON answers."""
    value = str(text or "").strip()
    if re.fullmatch(r'\{\s*"need_file"\s*:\s*"[^"\n]+"\s*\}', value):
        return "Agent Hub cần đọc thêm file nhưng không hoàn tất được yêu cầu đọc file. Hãy thử hỏi lại hoặc chỉ rõ đường dẫn file."
    value = re.sub(r'(?m)^\s*\{\s*"need_file"\s*:\s*"[^"\n]+"\s*\}\s*$', '', value)
    return value.strip() or "Agent Hub không trả về nội dung."


def _open_fence(text: str) -> tuple[int, str] | None:
    """Where a code block starts that ``text`` does not close, and its first line ("```python")."""
    found, at = None, 0
    for line in text.split("\n"):
        if line.strip().startswith(_FENCE):
            found = None if found else (at, _FENCE + re.match(r"[\w+#-]{0,20}", line.strip()[3:]).group(0))
        at += len(line) + 1
    return found


def _cut(value: str, limit: int) -> int:
    cut = value.rfind("\n", 0, limit)
    if cut < limit // 2:
        cut = value.rfind(" ", 0, limit)
    return limit if cut < limit // 2 else cut


def split_telegram_text(text: str, limit: int = TELEGRAM_MAX_LENGTH) -> list[str]:
    """Split long responses into Telegram-safe messages without dropping text. A code block that does not fit goes on as
    a code block in the next message."""
    value = str(text or "").strip()
    if not value:
        return ["Agent Hub không trả về nội dung."]
    chunks: list[str] = []
    while len(value) > limit:
        cut = _cut(value, limit)
        fence = _open_fence(value[:cut])
        if fence and fence[0] > limit // 2:                       # the block starts late: it moves to the next message whole
            cut, fence = fence[0], None
        elif fence:
            cut = _cut(value, limit - len(_FENCE) - 1)
            fence = _open_fence(value[:cut])
        if fence:
            chunks.append(f"{value[:cut].rstrip()}\n{_FENCE}")
            value = f"{fence[1]}\n{value[cut:].lstrip(chr(10))}"
        else:
            chunks.append(value[:cut].rstrip())
            value = value[cut:].lstrip()
    if value:
        chunks.append(value)
    return chunks


def _nested(text: str) -> bool:
    """Every tag that is opened in here is closed in here, in order (Telegram refuses the whole message otherwise)."""
    opened: list[str] = []
    for closing, name in _TAG.findall(text):
        if not closing:
            opened.append(name)
        elif not opened or opened.pop() != name:
            return False
    return not opened


def _wrap(pattern: str, tag: str, text: str) -> str:
    return re.sub(pattern, lambda m: f"<{tag}>{m.group(1)}</{tag}>" if _nested(m.group(1)) else m.group(0), text)


def _inline_markdown_to_html(text: str) -> str:
    """Convert a safe subset of Markdown to Telegram HTML."""
    kept: list[str] = []

    def keep(piece: str) -> str:                                 # code and addresses: nothing in them is formatting
        kept.append(piece)
        return f"\x00{len(kept) - 1}\x00"
    out = html.escape(text.replace("\x00", ""), quote=False)
    out = re.sub(r"``(.+?)``(?!`)|`([^`]+)`", lambda m: keep(f"<code>{(m.group(1) or m.group(2)).strip()}</code>"), out)
    out = re.sub(r'\[([^\[\]]{1,200})\]\((https?://[^\s)"]+)\)', lambda m: keep(f'<a href="{m.group(2)}">') + m.group(1) + keep("</a>"), out)
    out = re.sub(r"https?://[^\s<>\x00]+", lambda m: keep(m.group(0)), out)
    out = _wrap(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", "b", out)
    out = _wrap(r"(?<![\w*])\*(?=[^\s*])([^*\n]+?)(?<=\S)\*(?![\w*])", "i", out)
    out = _wrap(r"(?<!\w)_(?=[^\s_])((?:[^_\n]|(?<=\w)_(?=\w))+?)(?<=\S)_(?!\w)", "i", out)
    out = _wrap(r"~~(?=\S)(.+?)(?<=\S)~~", "s", out)
    for _ in range(2):                                           # code inside the text of a link
        out = re.sub(r"\x00(\d+)\x00", lambda m: kept[int(m.group(1))], out)
    return out if _nested(out) else html.escape(text, quote=False)


def _table(lines: list[str]) -> list[str]:
    rows = [[c.strip() for c in line.strip().strip("|").split("|")] for line in lines]
    rows = [cells for cells in rows if not all(re.fullmatch(r":?-{3,}:?", c or "-") for c in cells)]
    shown = [_inline_markdown_to_html(" · ".join(c for c in cells if c)) for cells in rows]
    return ["• " + (f"<b>{row}</b>" if index == 0 else row) for index, row in enumerate(shown)]


def _line(raw: str) -> str:
    stripped = raw.strip()
    if heading := re.match(r"^#{1,6}\s+(.*)$", stripped):
        return f"<b>{_inline_markdown_to_html(heading.group(1).strip('*'))}</b>"
    if re.fullmatch(r"-{3,}|\*{3,}|_{3,}", stripped):
        return "──────"
    depth = min((len(raw) - len(raw.lstrip())) // 2, 4)
    if bullet := re.match(r"^[-*•+]\s+(?:\[([ xX])\]\s+)?(.*)$", stripped):
        mark = ("◦" if depth else "•") if bullet.group(1) is None else ("☐" if bullet.group(1) == " " else "☑")
        return "   " * depth + f"{mark} {_inline_markdown_to_html(bullet.group(2))}"
    if numbered := re.match(r"^(\d+)[.)]\s+(.*)$", stripped):
        return "   " * depth + f"{numbered.group(1)}. {_inline_markdown_to_html(numbered.group(2))}"
    return _inline_markdown_to_html(raw)


def render_telegram_html(text: str) -> str:
    """Render headings, lists, tables, quotes and fenced code as Telegram-supported HTML."""
    lines = clean_agent_output(text).replace("\r\n", "\n").split("\n")
    rendered: list[str] = []
    i = 0

    def run(marker: str) -> list[str]:                           # the lines from here on that start with it
        nonlocal i
        start = i
        while i < len(lines) and lines[i].strip().startswith(marker):
            i += 1
        return lines[start:i]
    while i < len(lines):
        stripped = lines[i].strip()
        if stripped.startswith(_FENCE):
            language = re.match(r"[\w+#-]*", stripped[3:]).group(0)
            code: list[str] = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith(_FENCE):
                code.append(lines[i])
                i += 1
            i += 1
            opening = f'<code class="language-{language}">' if language else "<code>"
            rendered.append(f"<pre>{opening}" + html.escape("\n".join(code), quote=False) + "</code></pre>")
        elif stripped.startswith("|"):
            rendered += _table(run("|"))
        elif stripped.startswith(">"):
            rendered.append("<blockquote>" + "\n".join(_line(re.sub(r"^\s*>\s?", "", line)) for line in run(">")) + "</blockquote>")
        else:
            rendered.append(_line(lines[i]) if stripped else "")
            i += 1
    return "\n".join(rendered).strip()
