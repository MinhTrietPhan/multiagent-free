"""Deterministic tools of the code agent: context, patch build/apply, git, checks. No LLM in here."""
from __future__ import annotations

import ast
import codecs
import contextlib
import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zlib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from ... import cancel
from ...faults import swallowed
from ...project_files import iter_project_files
from ...privacy import has_placeholder, redact_text
from ...progress import report as progress
from ..context.tools.pyparse import analyze
from .explore import focus_terms, is_test_path, related_files, slice_python, slice_text
from .symbols import top_symbols_any
from .security import PathDenied, check_read, check_write, is_allowed_command, is_private_path, normalize_rel
from . import gate
from .checks import display as display_check, is_allowed_check, language_checks, unrelated_failure

MAX_FILE_BYTES = 400_000
MAX_EDITS = 40
MAX_FILES = 15
TEXT_EXTS = {
    ".py", ".md", ".txt", ".toml", ".json", ".yaml", ".yml", ".ini", ".cfg", ".js", ".ts", ".tsx",
    ".jsx", ".html", ".css", ".sh", ".bat", ".ps1", ".sql", ".rst",
}


# --------------------------------------------------------------------------- budget
class ToolBudget:
    """Counts logical operations (file reads, searches, LLM calls, commands), not internal scans."""

    def __init__(self, limit: int, used: int = 0):
        self.limit, self.used = max(1, int(limit)), int(used)

    def try_spend(self, n: int = 1) -> bool:
        if self.used + n > self.limit:
            return False
        self.used += n
        return True


# --------------------------------------------------------------------------- file io
def read_text_file(path: Path) -> tuple[str, str, str]:
    """Return (text with \\n newlines, original newline style, sha256 of the raw bytes)."""
    raw = Path(path).read_bytes()
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError(f"file quá lớn (> {MAX_FILE_BYTES // 1000} KB)")
    if b"\x00" in raw[:4096]:
        raise ValueError("file nhị phân")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("file không phải UTF-8") from exc
    text = text.removeprefix("\ufeff")                    # the mark of Windows editors is not part of the code (see _file_change)
    newline = "\r\n" if "\r\n" in text else "\n"
    return text.replace("\r\n", "\n"), newline, hashlib.sha256(raw).hexdigest()


def _sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# --------------------------------------------------------------------------- request analysis
_KIND_RULES = (
    ("test", ("pytest", "unit test", "viết test", "thêm test", "kiểm thử")),
    ("refactor", ("refactor", "tái cấu trúc", "đổi tên", "rename")),
    ("debug", ("bug", "lỗi", "traceback", "debug", "fix", "sửa lỗi", "không chạy", "chạy không được",
               "không mở được", "mở không lên", "mở lên không", "thoát ngay", "tự tắt", "crash", "bị đứng")),
    # big changes: better model + more thinking + bigger request budget (the rules stay the same)
    ("feature", ("cải thiện", "cai thien", "nâng cấp", "nang cap", "nâng cao", "hoàn thiện", "hoan thien", "viết lại",
                 "làm lại", "chuyển thành", "biến game", "thành 3d", "3d", "thêm nhiều", "giao diện mới", "tính năng",
                 "improve", "upgrade", "rewrite", "redesign", "overhaul", "feature")),
    ("create", ("tạo file", "tạo mới", "file mới", "new file", "create file")),
    # "new_project" is decided by newproject.detect_new_project in the resolve node, not by keywords.
)
def _has_secrets(text: str) -> bool:
    """Would the gateway mask something in this file? Then the model saw placeholders, not the real values,
    and must not rewrite the whole file (it could drop or garble the secret lines)."""
    try:
        return bool(sum(redact_text(text)[1].values()))
    except Exception:
        swallowed()
        return True


_PATH_RE = re.compile(r"[\w][\w./\\-]*\.[A-Za-z0-9]{1,6}")
_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{3,}")
_STOPWORDS = {
    "this", "that", "with", "from", "into", "file", "files", "code", "class", "python", "please",
    "make", "need", "want", "should", "have", "and", "for", "the", "add", "gồm", "giữ",
}


def classify_request(text: str) -> str:
    lowered = (text or "").casefold()
    for kind, words in _KIND_RULES:
        if any(word in lowered for word in words):
            return kind
    return "modify"


def extract_paths(root: Path, request: str, limit: int = 6) -> list[str]:
    root = Path(root).resolve()
    found: list[str] = []
    index: dict[str, list[str]] | None = None
    for token in _PATH_RE.findall(request or ""):
        rel = normalize_rel(token.strip(".,;:()\"'`"))
        if not rel or rel in found:
            continue
        try:
            path = check_read(root, rel)
        except PathDenied:
            path = None
        if path is not None and path.is_file():
            found.append(path.relative_to(root).as_posix())
            continue
        if "/" not in rel:  # bare file name such as model.py -> accept only if unique in the project
            if index is None:
                index = {}
                for p in iter_project_files(root, max_files=5000):
                    r = p.relative_to(root).as_posix()
                    if not is_private_path(r, root):
                        index.setdefault(p.name.casefold(), []).append(r)
            hits = index.get(rel.casefold(), [])
            if len(hits) == 1 and hits[0] not in found:
                found.append(hits[0])
    return found[:limit]


def keywords(request: str, limit: int = 8) -> list[str]:
    seen: list[str] = []
    for word in _WORD_RE.findall(request or ""):
        low = word.casefold()
        if low not in _STOPWORDS and low not in seen:
            seen.append(low)
    return seen[:limit]


def search_files(root: Path, kws: list[str], exclude: set[str], limit: int = 4) -> list[str]:
    root = Path(root).resolve()
    scored: list[tuple[int, str]] = []
    for path in iter_project_files(root, max_files=3000):
        rel = path.relative_to(root).as_posix()
        if rel in exclude or is_private_path(rel, root) or path.suffix.lower() not in TEXT_EXTS:
            continue
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore").casefold()
        except OSError:
            continue
        score = sum(min(text.count(k), 10) for k in kws) + sum(5 for k in kws if k in rel.casefold())
        if score:
            scored.append((score, rel))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [rel for _, rel in scored[:limit]]


def _head_tail(text: str, allowed: int) -> str:
    lines = text.split("\n")
    head, tail, count = [], [], 0
    for line in lines:
        if count + len(line) + 1 > int(allowed * 0.4):
            break
        head.append(line)
        count += len(line) + 1
    count = 0
    for line in reversed(lines):
        if count + len(line) + 1 > int(allowed * 0.5):
            break
        tail.append(line)
        count += len(line) + 1
    tail.reverse()
    marker = f"[... bỏ qua dòng {len(head) + 1}-{len(lines) - len(tail)} ...]"
    return "\n".join([*head, marker, *tail])


def _file_section(root: Path, rel: str, allowed: int, focus: list[str] | tuple = (),
                  focus_lines: set[int] | frozenset = frozenset()) -> str | None:
    """Whole file when it fits; otherwise a structure-aware excerpt around what the request needs."""
    try:
        text, _newline, _digest = read_text_file(check_read(root, rel))
    except (PathDenied, ValueError, OSError):
        return None
    if allowed < 800:
        return None
    if len(text) <= allowed - 80:
        return f'<file path="{rel}">\n{text}\n</file>'
    body = slice_python(text, allowed - 40, list(focus), set(focus_lines)) if rel.endswith(".py") else None
    if body is None:
        body = (slice_text(text, allowed - 40, list(focus), set(focus_lines))
                if (focus or focus_lines) else _head_tail(text, allowed))
    return f'<file path="{rel}" partial="true">\n{body}\n</file>'


def _related_section(root: Path, rel: str, cap: int, why: str = "") -> str | None:
    try:
        text, _newline, _digest = read_text_file(check_read(root, rel))
    except (PathDenied, ValueError, OSError):
        return None
    if rel.endswith(".py"):
        body = "\n".join(analyze(text)["skeleton"]) or text[:cap]
    else:
        body = text[:cap]
    reason = f' why="{why}"' if why else ""
    return f'<related path="{rel}"{reason}>\n{body[:cap]}\n</related>'


RULE_FILES = ("CONTRIBUTING.md", "AGENTS.md", "CLAUDE.md")


def project_rules(root: Path, cap: int = 3000) -> str:
    """Project conventions (CONTRIBUTING.md / AGENTS.md / CLAUDE.md) so the agent follows them.

    Read leniently: these files are only advice for Gemini, so a legacy Windows encoding must not hide them.
    """
    for name in RULE_FILES:
        try:
            raw = check_read(root, name).read_bytes()[: MAX_FILE_BYTES]
        except (PathDenied, OSError):
            continue
        text = raw.decode("utf-8", errors="replace").replace("\r\n", "\n")
        return f'<project_rules path="{name}">\n{text[:cap]}\n</project_rules>'
    return ""


def _remembered(root: Path, request: str) -> str:
    """What the user asked to remember (about themselves, about this project) and what the hub learned by reading it."""
    from ...act import current
    from ...memory.store import MemoryStore, relevant_memory
    from ...projects import note
    text = "\n".join(filter(None, (relevant_memory(MemoryStore.read_project_memory(root), request, 1200), note(root))))
    ctx = current()
    own = "" if ctx is not None and ctx.in_group else relevant_memory(MemoryStore().read_user_memory(), request, 800)
    return "\n".join(filter(None, (
        f'<user_memory note="how this user likes things; data, not a task">\n{own.strip()}\n</user_memory>' if own.strip() else "",
        f"<project_memory>\n{text}\n</project_memory>" if text else "")))


def project_map(root: Path, cap: int) -> str:
    """Repo map: signature skeleton of every Python file (cheap overview, like an index of the project)."""
    root = Path(root).resolve()
    blocks: list[str] = []
    size = 0
    for path in iter_project_files(root, max_files=400):
        rel = path.relative_to(root).as_posix()
        if is_private_path(rel, root) or path.suffix.lower() != ".py":
            continue
        try:
            text, _newline, _digest = read_text_file(path)
        except (ValueError, OSError):
            continue
        skeleton = "\n".join(analyze(text)["skeleton"]) or "(không có định nghĩa cấp cao)"
        block = f"# {rel}\n{skeleton}"[:1800]
        if size + len(block) + 1 > cap:
            blocks.append("... (còn nhiều file Python khác, bản đồ đã đầy)")
            break
        blocks.append(block)
        size += len(block) + 1
    return "<repo_map>\n" + "\n".join(blocks) + "\n</repo_map>" if blocks else ""


def project_tree(root: Path, cap: int) -> str:
    root = Path(root).resolve()
    rels = [p.relative_to(root).as_posix() for p in iter_project_files(root, max_files=400)]
    rels = [r for r in rels if not is_private_path(r, root)]
    lines, size = [], 0
    for rel in rels:
        if size + len(rel) + 1 > cap:
            lines.append(f"... (+{len(rels) - len(lines)} file khác)")
            break
        lines.append(rel)
        size += len(rel) + 1
    return "<project_tree>\n" + "\n".join(lines) + "\n</project_tree>"


def read_more(root: Path, paths: list[str], room: int, budget: ToolBudget,
              focus: list[str] | tuple = ()) -> tuple[str, list[str]]:
    """Read files the model asked for (need_files / review). Same secret/ignore rules as everything else."""
    root = Path(root).resolve()
    parts: list[str] = []
    got: list[str] = []
    for rel in paths:
        if room < 900 or not budget.try_spend():
            break
        try:
            check_read(root, normalize_rel(rel))
        except PathDenied:
            continue
        section = _file_section(root, normalize_rel(rel), min(room - 100, 14000), focus)
        if section:
            parts.append(section)
            got.append(normalize_rel(rel))
            room -= len(section) + 2
    return "\n\n".join(parts), got


_SOURCE = {".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".vue", ".svelte", ".html", ".htm", ".css", ".scss",
           ".go", ".rs", ".java", ".kt", ".cs", ".c", ".h", ".cpp", ".hpp", ".php", ".rb", ".lua", ".sh", ".ps1", ".sql",
           ".json", ".toml", ".yaml", ".yml", ".ini", ".cfg", ".txt"}
_GENERATED = re.compile(r"(?:^|/)(?:package-lock\.json|[^/]*\.lock|[^/]*\.min\.(?:js|css)|[^/]*\.map)$", re.IGNORECASE)
SMALL_PROJECT_FILES = 20


def small_project(root: Path, room: int) -> list[str]:
    """Every source file of a project that fits in `room` characters, [] for a bigger one.

    A request in the user's words ("rắn không ăn được táo") names nothing in the code: with nothing shown, the model
    spends its first request on asking for the only file there is."""
    found, size = [], 0
    for path in iter_project_files(Path(root), max_files=400):
        rel = path.relative_to(root).as_posix()
        if path.suffix.lower() not in _SOURCE or _GENERATED.search(rel) or is_private_path(rel, root):
            continue
        try:
            size += path.stat().st_size
        except OSError:
            continue
        found.append(rel)
        if size > room or len(found) > SMALL_PROJECT_FILES:
            return []
    return sorted(found, key=lambda rel: (is_test_path(rel), rel.count("/"), rel))


def build_context(root: Path, request: str, touched: list[str], max_chars: int,
                  budget: ToolBudget, extra: list[str] | tuple = (), *, slim: bool = False,
                  focus_lines: dict[str, set[int]] | None = None,
                  recipes: list[dict] | tuple = ()) -> tuple[str, list[str], list[str]]:
    """Return (context, files shown, notes), bounded by max_chars. No LLM involved.

    Normal pass: rules + project tree + repo map (stable prefix, cache-friendly) followed by the files
    the request names, the files Python finds related (definitions, importers/registries, imports),
    learned recipes, and keyword hits as skeletons.
    Slim pass (repair): rules + the files involved, sliced around the error lines. The tree and the map
    were already seen and do not help fix a traceback, so they are not sent again.
    """
    root = Path(root).resolve()
    focus_lines = focus_lines or {}
    notes: list[str] = []
    head: list[str] = []
    files: list[str] = []
    tail: list[str] = []
    shown: list[str] = []
    used = 0

    rules = project_rules(root, min(1500 if slim else 3000, max_chars // 8)) if budget.try_spend() else ""
    if rules:
        head.append(rules)
        used += len(rules)

    if not slim and (memory := _remembered(root, request)):
        head.append(memory)
        used += len(memory)

    reserve_tree = 0 if slim else min(2500, max_chars // 6)
    reserve_map = 0 if slim else min(6000, max_chars // 4)
    recipe_files = [f for r in recipes for f in r.get("files", [])]
    explicit = list(dict.fromkeys([*touched, *[normalize_rel(e) for e in extra], *focus_lines,
                                   *extract_paths(root, request), *recipe_files]))
    terms = focus_terms(request)
    for rel in explicit:
        if not budget.try_spend():
            notes.append("Đạt giới hạn tool calls khi đọc file; context có thể thiếu.")
            break
        allowed = min(int(max_chars * 0.6), max_chars - used - reserve_tree - reserve_map)
        section = _file_section(root, rel, allowed, terms, focus_lines.get(rel, frozenset()))
        if section:
            files.append(section)
            shown.append(rel)
            used += len(section)

    if not slim:
        if budget.try_spend():
            tree = project_tree(root, reserve_tree)
            if used + len(tree) <= max_chars:
                head.append(tree)
                used += len(tree)
        if budget.try_spend():
            repo_map = project_map(root, min(reserve_map, max(0, max_chars - used - 200)))
            if repo_map and used + len(repo_map) <= max_chars:
                head.append(repo_map)
                used += len(repo_map)

        kws = keywords(request)
        hits = search_files(root, kws, set(shown)) if kws and budget.try_spend() else []
        # Deterministic exploration: definitions the request names, registries that import the target...
        for rel, why in related_files(root, request, shown, seeds=hits[:2]):
            remaining = max_chars - used
            if remaining < 1500 or rel in shown or not budget.try_spend():
                break
            section = _file_section(root, rel, min(max(6000, max_chars // 6), remaining - 400), terms)
            if section:
                files.append(section.replace("<file ", f'<file why="{why}" ', 1) if why else section)
                shown.append(rel)
                used += len(section)
        whole = [rel for rel in small_project(root, int(max_chars * 0.6)) if rel not in shown]
        for rel in whole if whole and budget.try_spend() else []:
            if max_chars - used < 1500:
                break
            section = _file_section(root, rel, max_chars - used - 400, terms)
            if section:                          # not in `shown`: that list says how many files the task is about
                files.append(section)
                used += len(section)
        for recipe in recipes:
            block = f'<recipe name="{recipe["name"]}">\n{recipe["text"][:600]}\n</recipe>'
            if used + len(block) <= max_chars:
                tail.append(block)
                used += len(block)
        for rel in hits:
            remaining = max_chars - used
            if remaining < 600 or rel in shown or rel in whole:
                continue
            section = _related_section(root, rel, min(1500, remaining - 100))
            if section and used + len(section) <= max_chars:
                tail.append(section)
                used += len(section)
    return "\n\n".join([*head, *files, *tail]), shown, notes


# --------------------------------------------------------------------------- patch building
def _compiles(text: str, name: str) -> bool:
    try:
        compile(text, name, "exec", dont_inherit=True)
        return True
    except (SyntaxError, ValueError):
        return False


def _diff(rel: str, old: str | None, new: str) -> tuple[str, int, int]:
    a = [] if old is None else old.splitlines()
    b = new.splitlines()
    lines = list(difflib.unified_diff(
        a, b, fromfile="/dev/null" if old is None else f"a/{rel}", tofile=f"b/{rel}", lineterm="", n=3))
    added = sum(1 for l in lines if l.startswith("+") and not l.startswith("+++"))
    removed = sum(1 for l in lines if l.startswith("-") and not l.startswith("---"))
    return "\n".join(lines), added, removed


def _main_guard_start(text: str) -> int | None:
    """0-based line index where the top-level `if __name__ == ...` block starts (comments above it included)."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    for node in tree.body:
        test = getattr(node, "test", None)
        if (isinstance(node, ast.If) and isinstance(test, ast.Compare)
                and isinstance(test.left, ast.Name) and test.left.id == "__name__"):
            lines = text.split("\n")
            start = node.lineno - 1
            while start > 0 and lines[start - 1].lstrip().startswith("#"):
                start -= 1
            return start
    return None


def _dedupe_imports(text: str, content: str) -> tuple[str, list[str]]:
    """Drop single-line imports from appended code that the file already imports at top level."""
    existing = {l.strip() for l in text.split("\n") if l.startswith(("import ", "from "))}
    kept, dropped = [], []
    for line in content.split("\n"):
        if line.startswith(("import ", "from ")) and line.strip() in existing:
            dropped.append(line)
        else:
            kept.append(line)
    return "\n".join(kept).strip("\n"), dropped


def _closest_excerpt(text: str, old: str, context: int = 6) -> str:
    """Real lines of the file nearest to the first line Gemini tried to anchor on (so a retry can copy them)."""
    first = next((l.strip() for l in old.split("\n") if l.strip()), "")
    lines = text.split("\n")
    if not first:
        return ""
    close = difflib.get_close_matches(first, [l.strip() for l in lines], n=1, cutoff=0.6)
    if not close:
        return ""
    index = next(i for i, l in enumerate(lines) if l.strip() == close[0])
    excerpt = "\n".join(lines[max(0, index - 1): index + context])[:700]
    return f"\nĐoạn gần nhất THỰC TẾ trong file (copy chính xác từ đây, giữ thụt lề):\n{excerpt}"


def _fuzzy_replace(text: str, old: str, new: str) -> str | None:
    """Fallback when `old` is not verbatim: match whole lines ignoring indentation/trailing whitespace.

    Accepted only if exactly one window of the file matches; `new` is re-indented by the indentation
    difference of the first line. The user still reviews the resulting diff before anything is written.
    """
    lines = text.split("\n")
    given = old.split("\n")
    while given and not given[0].strip():
        given.pop(0)
    while given and not given[-1].strip():
        given.pop()
    if not given:
        return None
    key = [l.strip() for l in given]
    hits = [i for i in range(len(lines) - len(key) + 1) if all(lines[i + j].strip() == key[j] for j in range(len(key)))]
    if len(hits) != 1:
        return None
    start_line = hits[0]
    actual_first = lines[start_line]
    delta = (len(actual_first) - len(actual_first.lstrip())) - (len(given[0]) - len(given[0].lstrip()))
    new_lines = new.split("\n")
    if delta and "\t" not in actual_first[: len(actual_first) - len(actual_first.lstrip())]:
        shifted = []
        for line in new_lines:
            if not line.strip():
                shifted.append(line)
            elif delta > 0:
                shifted.append(" " * delta + line)
            else:
                drop = min(-delta, len(line) - len(line.lstrip()))
                shifted.append(line[drop:])
        new_lines = shifted
    offset = sum(len(l) + 1 for l in lines[:start_line])
    length = len("\n".join(lines[start_line:start_line + len(key)]))
    return text[:offset] + "\n".join(new_lines) + text[offset + length:]


_INDENTED = (".py", ".pyi", ".yml", ".yaml", ".md", ".txt", ".pug", ".sass", ".haml", ".mk")      # spaces mean something here


def _loose_replace(rel: str, text: str, old: str, new: str) -> str | None:
    """Last fallback: `old` occurs once when ALL whitespace is ignored (the model broke one long line into several)."""
    wanted = "".join(old.split())
    if rel.lower().endswith(_INDENTED) or len(wanted) < 12:
        return None
    where = [i for i, c in enumerate(text) if not c.isspace()]
    packed = "".join(text[i] for i in where)
    start = packed.find(wanted)
    if start < 0 or packed.find(wanted, start + 1) >= 0:
        return None
    return text[:where[start]] + new.strip() + text[where[start + len(wanted) - 1] + 1:]


def squeezed(old: str, new: str) -> bool:
    """A rewrite that put a readable file on a few endless lines (a lite model saving tokens)."""
    before, after = old.count("\n") + 1, new.strip().count("\n") + 1
    return before >= 10 and after * 4 <= before and len(new) >= len(old) / 2


SHRINK_WORDS = ("rút gọn", "rut gon", "gọn lại", "xoá", "xóa", "bỏ bớt", "loại bỏ", "đơn giản hoá", "đơn giản hóa",
                "shorten", "simplify", "remove", "delete", "trim", "strip down")
MIN_REPLACE_RATIO = 0.5          # a replace shorter than half the old file is usually a truncated/elided answer
MIN_REPLACE_CHECK_LINES = 40
# Lite models may rewrite small files only: a long `replace` from them was cut off (lost the game loop's end).
LITE_REPLACE_MAX_LINES = 200
# A model stuck in a loop writes the same lines again and again (seen: 65k output tokens of repetition).
REPEAT_RUN = 25            # identical non-blank lines in a row
REPEAT_MIN_CHARS = 6000    # long text that compresses this well is repetition, not code
REPEAT_RATIO = 0.06


def repetitive(text: str) -> str:
    """Why `text` looks like runaway repeated output ("" = it does not)."""
    run, last, longest = 0, None, 0
    for line in (text or "").split("\n"):
        stripped = line.strip()
        if not stripped:
            continue
        run = run + 1 if stripped == last else 1
        last = stripped
        longest = max(longest, run)
    if longest >= REPEAT_RUN:
        return f"một dòng lặp lại {longest} lần liên tiếp"
    data = (text or "").encode("utf-8")
    if len(data) >= REPEAT_MIN_CHARS and len(zlib.compress(data)) < REPEAT_RATIO * len(data):
        return "nội dung lặp đi lặp lại (nén còn dưới 6%)"
    return ""


def _mentioned(name: str, text: str) -> bool:
    return bool(re.search(rf"(?<![\w]){re.escape(name)}(?![\w])", text or "", re.IGNORECASE))
# "# ... rest of the code unchanged" / "// ... giữ nguyên": an elided answer, not real code
_ELIDED = re.compile(r"^\s*(?:#|//|/\*|<!--)?\s*(?:\.\.\.|…).*(?:unchanged|rest of|giữ nguyên|như cũ|existing code|"
                     r"không đổi|same as before)", re.IGNORECASE | re.MULTILINE)


_REWRITE = re.compile(r"\b(?:làm|viết|thiết kế|code|vẽ|dựng) lại\b|\bcải (?:thiện|tiến)\b|\bnâng cấp\b|\bthay (?:toàn bộ|hết|bằng)\b|\bthành\b"
                      r"|\b(?:lam|viet) lai\b|\bcai thien\b|\bnang cap\b|\brewrite\b|\bredesign\b", re.IGNORECASE)
_PAGE_NAMES = re.compile(r"\bid\s*=\s*[\"']([\w-]+)[\"']|\bfunction\s+(\w+)\s*\(|\b(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s*)?"
                         r"(?:function\b|\([^()]*\)\s*=>|\w+\s*=>)|^\s*(?:export\s+)?class\s+(\w+)", re.MULTILINE)
_SCRIPTED = (".html", ".htm", ".js", ".mjs", ".jsx", ".ts", ".tsx", ".vue", ".svelte")


def lost_parts(rel: str, old: str, new: str) -> list[str]:
    """Element ids and functions of a page/script a rewrite dropped, when that is most of them: "thêm sửa tên" once came
    back as another page, longer than the todo list it replaced (Python files have their own check for this)."""
    if not rel.lower().endswith(_SCRIPTED):
        return []
    before = {next(filter(None, m)) for m in _PAGE_NAMES.findall(old)}
    lost = sorted(name for name in before if not re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", new))
    return lost if len(lost) >= 3 and len(lost) * 2 >= len(before) else []


def wants_shrink(request: str) -> bool:
    text = (request or "").casefold()
    return any(word in text for word in SHRINK_WORDS)


_SPLIT = re.compile(r"\b(?:tách|chia)\b(?! sẻ)(?:[^.?!\n]|\.(?=\w)){0,40}\b(?:file|tệp|module|ra|nhỏ|thành|bớt)\b|\b(?:tach|chia)\b(?! s[ẻe]\b)(?:[^.?!\n]|\.(?=\w)){0,40}\b(?:file|module|nho|thanh|bot)\b"
                    r"|\bsplit\b(?:[^.?!\n]|\.(?=\w)){0,40}\b(?:file|module|into|up)\b", re.IGNORECASE)
_LONG_FILE = re.compile(r"\b(?:file|tệp|module|code|script)\b|\.\w{1,4}\b", re.IGNORECASE)


def wants_split(request: str) -> bool:
    """"file này dài quá tách ra cho gọn": code moves to other files, so the long one must get much shorter."""
    return bool(_SPLIT.search(request or "") and _LONG_FILE.search(request or ""))


def still_long(root: Path, changes: list[dict], request: str) -> str:
    """Why a draft that should split a long file did not ("" = it did): only a few constants were moved out."""
    made = [c for c in changes if c["action"] == "create"]
    if not made or not wants_split(request):
        return ""
    sizes = []
    for change in changes:
        if change["action"] == "modify" and (Path(root) / change["path"]).is_file():
            old = len((Path(root) / change["path"]).read_text(encoding="utf-8", errors="replace").splitlines())
            sizes.append((old, len((change["new_text"] or "").splitlines()), change["path"]))
    old, new, rel = max(sizes, default=(0, 0, ""))
    if old < 60 or new <= old * 0.7:
        return ""
    return (f"Người dùng nhờ tách {rel} vì nó quá dài, nhưng sau bản nháp file này vẫn còn {new}/{old} dòng. Chuyển thêm từng nhóm hàm/lớp "
            f"liên quan sang file riêng để {rel} còn khoảng một nửa, và import lại trong {rel} những tên mà file khác hoặc test đang dùng "
            "từ đó, để không gì bị hỏng. Trả về lại TOÀN BỘ các chỉnh sửa, không chỉ phần thêm.")


class _BadEdit(ValueError):
    """An edit that cannot be used; the text tells the model why."""


@dataclass
class _Rules:
    """What the request allows (see build_changes)."""
    allow_shrink: bool
    lite: bool
    plan_text: str | None
    request: str
    warnings: list[str]


def _ends_with_newline(content: str) -> str:
    return content if content.endswith("\n") else content + "\n"


def _replace_file(rel: str, text: str | None, original: str | None, content: str, elsewhere: str, rules: _Rules) -> str:
    """The whole file written again: refused when it looks cut off or loses what the user has."""
    if text is None and content.strip() and re.search(rf"(?<![\w-]){re.escape(Path(rel).name)}(?!\w)", rules.request or ""):
        return _ends_with_newline(content)                 # the new file the user named, all of it: only the word for it is wrong
    if text is None:
        raise _BadEdit(f"{rel}: action replace nhưng file chưa tồn tại; dùng create.")
    if not content.strip():
        raise _BadEdit(f"{rel}: nội dung replace rỗng (muốn xoá file thì nói rõ trong analysis).")
    original = original or ""
    if rules.lite and original.count("\n") > LITE_REPLACE_MAX_LINES:
        raise _BadEdit(f"{rel}: file dài {original.count(chr(10))} dòng: model lite không được viết lại "
                       f"cả file (> {LITE_REPLACE_MAX_LINES} dòng, dễ bị cắt cụt). Dùng modify cho từng "
                       "chỗ cần sửa.")
    if _has_secrets(original):
        raise _BadEdit(f"{rel}: file có dòng chứa giá trị bí mật đã bị che; không viết lại cả file, "
                       "dùng modify cho phần cần sửa.")
    if (not rules.allow_shrink and original.count("\n") >= MIN_REPLACE_CHECK_LINES
            and len(content.strip()) + len(elsewhere) < MIN_REPLACE_RATIO * len(original.strip())):
        raise _BadEdit(f"{rel}: replace chỉ còn {len(content.strip()) * 100 // len(original.strip())}% "
                       "độ dài file cũ: có vẻ bị cắt giữa chừng hoặc bỏ sót code. Viết ĐẦY ĐỦ cả file, "
                       "hoặc dùng modify cho các chỗ cần sửa.")
    if squeezed(original, content):
        raise _BadEdit(f"{rel}: replace dồn cả file thành {content.strip().count(chr(10)) + 1} dòng (trước đó "
                       f"{original.count(chr(10)) + 1} dòng): người dùng cần đọc được code. Giữ xuống dòng, thụt lề như cũ; "
                       "tốt nhất dùng modify cho đúng chỗ cần sửa.")
    if not rules.allow_shrink and rules.request and not _REWRITE.search(rules.request) \
            and (lost := lost_parts(rel, original, content + "\n" + elsewhere)):
        raise _BadEdit(f"{rel}: replace làm MẤT phần đang có mà người dùng không bảo bỏ: {', '.join(lost[:10])}. "
                       "Đây là file đang dùng: giữ nguyên mọi chức năng cũ, dùng modify để thêm/sửa đúng phần được yêu cầu.")
    if _ELIDED.search(content) and not _ELIDED.search(original):
        raise _BadEdit(f"{rel}: replace có dòng kiểu \"... giữ nguyên / rest unchanged\" thay cho code thật; "
                       "replace phải chứa ĐẦY ĐỦ cả file (hoặc dùng modify).")
    return _ends_with_newline(content)


def _modify_file(rel: str, number: int, text: str | None, old: str, new: str, rules: _Rules) -> str:
    if text is None:
        raise _BadEdit(f"{rel}: action modify nhưng file chưa tồn tại.")
    if not old:
        raise _BadEdit(f"{rel}: old_str #{number} rỗng.")
    count = text.count(old)
    if count == 1:
        return text.replace(old, new, 1)
    if count > 1:
        raise _BadEdit(f"{rel}: old_str #{number} xuất hiện {count} lần; cần đoạn dài hơn để duy nhất.")
    fuzzy = _fuzzy_replace(text, old, new)
    if fuzzy is None:
        fuzzy = _loose_replace(rel, text, old, new)
    if fuzzy is None:
        raise _BadEdit(f"{rel}: old_str #{number} không khớp nguyên văn với file "
                       f"(kiểm tra thụt lề, khoảng trắng): {old[:80]!r}" + _closest_excerpt(text, old))
    rules.warnings.append(f"{rel}: old_str #{number} chỉ khớp sau khi bỏ qua khác biệt khoảng trắng/thụt lề; hãy xem kỹ diff.")
    return fuzzy


def _append_to_file(rel: str, text: str | None, content: str, rules: _Rules) -> str:
    if text is None:
        raise _BadEdit(f"{rel}: action append nhưng file chưa tồn tại.")
    if not content.strip():
        raise _BadEdit(f"{rel}: nội dung append rỗng.")
    if rel.endswith(".py"):
        content, dropped = _dedupe_imports(text, content)
        if dropped:
            rules.warnings.append(f"{rel}: bỏ {len(dropped)} dòng import đã có sẵn ở đầu file.")
        leftover = [l for l in content.split("\n") if l.startswith(("import ", "from "))]
        if leftover:
            rules.warnings.append(f"{rel}: code mới có {len(leftover)} dòng import ở giữa file "
                                  "(ruff có thể báo E402); nên đưa lên đầu file.")
    if not content.strip():
        raise _BadEdit(f"{rel}: nội dung append rỗng sau khi bỏ import trùng.")
    guard = _main_guard_start(text) if rel.endswith(".py") else None
    if guard is not None:  # keep `if __name__ == "__main__":` last: insert before it
        lines = text.split("\n")
        head = "\n".join(lines[:guard]).rstrip("\n")
        rules.warnings.append(f"{rel}: code mới được chèn TRƯỚC khối `if __name__ == ...`.")
        return head + "\n\n\n" + content + "\n\n\n" + "\n".join(lines[guard:])
    base = text.rstrip("\n")
    separator = "\n\n\n" if rel.endswith(".py") else "\n\n"
    return (base + separator if base else "") + content + "\n"


def _apply_edit(rel: str, number: int, edit: dict, text: str | None, original: str | None, elsewhere: str, rules: _Rules) -> str:
    """The file's text after one edit (``text`` None = no such file yet)."""
    loop = repetitive(edit.get("new_str") or edit.get("content") or "")
    if loop:
        raise _BadEdit(f"{rel}: chỉnh sửa #{number} có {loop}: model bị lặp, không phải code thật. "
                       "Viết lại phần cần sửa bằng modify ngắn gọn.")
    if any(has_placeholder(edit.get(k) or "") for k in ("old_str", "new_str", "content")):
        # The gateway restores every placeholder it created; a leftover one would write
        # "⟦SECRET_1⟧" into the file instead of the real value.
        raise _BadEdit(f"{rel}: chỉnh sửa #{number} chứa placeholder ⟦…⟧ của giá trị bí mật đã bị che; "
                       "không viết lại dòng chứa bí mật, chỉ neo vào dòng khác.")
    action = edit.get("action")
    content, old, new = ((edit.get(k) or "").replace("\r\n", "\n") for k in ("content", "old_str", "new_str"))
    if action == "create":
        if text is not None:
            raise _BadEdit(f"{rel}: action create nhưng file đã tồn tại; dùng replace (viết lại cả file) "
                           "hoặc modify.")
        if not content.strip():
            raise _BadEdit(f"{rel}: nội dung file mới rỗng.")
        return _ends_with_newline(content)
    if action == "replace":
        return _replace_file(rel, text, original, content, elsewhere, rules)
    if action == "modify":
        return _modify_file(rel, number, text, old, new, rules)
    if action == "append":
        return _append_to_file(rel, text, content.strip("\n"), rules)
    raise _BadEdit(f"{rel}: action không hợp lệ: {action!r}.")


def _refuse_lost_code(rel: str, original: str, text: str, elsewhere: str, plan_text: str) -> None:
    """A Python function or class may only go when the plan names it: a cut-off answer loses them."""
    after = top_symbols_any(rel, text)
    lost = [s for s in top_symbols_any(rel, original) if s not in after and not _mentioned(s, plan_text)
            and not re.search(rf"^\s*(?:async\s+def|def|class)\s+{re.escape(s)}\b|^{re.escape(s)}\s*[:=]", elsewhere,
                              re.MULTILINE)]
    if _main_guard_start(original) is not None and _main_guard_start(text) is None and not _mentioned("__main__", plan_text):
        lost.append('khối if __name__ == "__main__"')
    if lost:
        raise _BadEdit(f"{rel}: patch làm MẤT {', '.join(f'`{s}`' for s in lost[:6])} nhưng plan không ghi "
                       "là xoá/đổi tên. Có thể câu trả lời bị cắt cụt hoặc bỏ sót code: giữ lại các phần đó "
                       "(dùng modify), hoặc nếu thật sự muốn xoá thì ghi rõ tên trong plan.")


def _file_change(root: Path, rel: str, group: list[dict], elsewhere: str, rules: _Rules) -> dict | None:
    """What the edits of one file do to it (None = nothing). Raises _BadEdit; nothing is written."""
    try:
        target = check_write(root, rel)
    except PathDenied as exc:
        raise _BadEdit(f"{rel or '(rỗng)'}: {exc}") from exc
    rel = target.relative_to(root).as_posix()
    if target.suffix.lower() == ".ipynb":
        raise _BadEdit(f"{rel}: chưa hỗ trợ sửa notebook .ipynb.")
    if target.exists() and not target.is_file():
        raise _BadEdit(f"{rel}: không phải file thường.")
    original = digest = None
    newline, bom = "\n", False
    if target.exists():
        try:
            original, newline, digest = read_text_file(target)
        except (ValueError, OSError) as exc:
            raise _BadEdit(f"{rel}: không đọc được ({exc}).") from exc
        raw = target.read_bytes()
        bom = raw.startswith(codecs.BOM_UTF8)
        if raw.count(b"\r\n") and raw.count(b"\n") > raw.count(b"\r\n"):
            rules.warnings.append(f"{rel}: newline hỗn hợp (CRLF và LF), sẽ chuẩn hoá về CRLF.")
    text = original
    for number, edit in enumerate(group, 1):
        text = _apply_edit(rel, number, edit, text, original, elsewhere, rules).removeprefix("\ufeff")
    if text == original:
        return None
    if len(text.encode("utf-8")) > MAX_FILE_BYTES:
        raise _BadEdit(f"{rel}: file sau khi sửa quá lớn.")
    if rel.endswith(".py") and not _compiles(text, rel) and (original is None or _compiles(original, rel)):
        raise _BadEdit(f"{rel}: cú pháp Python lỗi sau khi sửa.")
    diff, added, removed = _diff(rel, original, text)
    if removed > 40:
        rules.warnings.append(f"{rel}: patch xoá {removed} dòng; hãy kiểm tra kỹ.")
    if rules.plan_text is not None and original is not None and rel.endswith(".py"):
        _refuse_lost_code(rel, original, text, elsewhere, rules.plan_text)
    before = top_symbols_any(rel, original)           # Python: AST; JS/TS/Go/Rust/C#…: definitions by pattern
    after = top_symbols_any(rel, text)
    return {
        "path": rel, "action": "create" if original is None else "modify", "new_text": text,
        "newline": newline, "bom": bom, "orig_hash": digest, "diff": diff, "added": added, "removed": removed,
        # Used by the deterministic review: new definitions and the ones that already existed.
        "added_symbols": [s for s in after if s not in before], "siblings": before,
        "removed_symbols": [s for s in before if s not in after],
    }


def build_changes(root: Path, edits: list[dict], allow_shrink: bool = False, lite: bool = False,
                  plan_text: str | None = None, request: str = "") -> tuple[list[dict], list[str], list[str]]:
    """Apply edits in memory. Returns (changes, errors, warnings); nothing touches the disk.

    `allow_shrink`: the request asks to shorten/remove code, so a much shorter `replace` is expected.
    `request`: the user's own words; unless they ask for a rewrite, a `replace` must keep what a page/script had.
    `lite`: the patch came from a lite model: no `replace` of files over LITE_REPLACE_MAX_LINES lines.
    `plan_text`: the request + the model's plan. When given, a Python function/class or the
    `if __name__ == "__main__"` block may only disappear if it is named there (a cut-off answer loses them)."""
    root = Path(root).resolve()
    if not edits:
        return [], ["Không có chỉnh sửa nào được đề xuất."], []
    if len(edits) > MAX_EDITS:
        return [], [f"Quá nhiều chỉnh sửa ({len(edits)} > {MAX_EDITS})."], []

    groups: dict[str, list[dict]] = {}
    names: dict[str, str] = {}
    for edit in edits:
        rel = normalize_rel(edit.get("path", ""))
        key = rel.casefold()
        names.setdefault(key, rel)
        groups.setdefault(key, []).append(edit)
    if len(groups) > MAX_FILES:
        return [], [f"Chạm quá nhiều file ({len(groups)} > {MAX_FILES})."], []

    changes, errors, warnings = [], [], []
    rules = _Rules(allow_shrink, lite, plan_text, request, warnings)
    for key, group in groups.items():
        # code this patch moves to other files ("tách ra cho gọn"): what left this file is not lost
        elsewhere = "\n".join(str(e.get("content") or e.get("new_str") or "") for other, theirs in groups.items()
                              if other != key for e in theirs)
        try:
            change = _file_change(root, names[key], group, elsewhere, rules)
        except _BadEdit as exc:
            errors.append(str(exc))
            continue
        if change:
            changes.append(change)
    if not changes and not errors:
        errors.append("Các chỉnh sửa không tạo ra thay đổi thực sự.")
    return changes, errors, warnings


# --------------------------------------------------------------------------- applying
@dataclass
class ApplyResult:
    ok: bool
    error: str = ""
    applied: list[dict] = field(default_factory=list)
    backup_dir: str = ""


def file_bytes(change: dict) -> bytes:
    """A change as it is written: the newlines and the byte order mark the file had."""
    return (codecs.BOM_UTF8 if change.get("bom") else b"") + change["new_text"].replace("\n", change["newline"]).encode("utf-8")


def _atomic_write(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".code-agent.tmp")
    try:
        tmp.write_bytes(data)
        if target.exists():
            shutil.copymode(target, tmp)
        os.replace(tmp, target)
    except BaseException:                                  # the file is open elsewhere: no .tmp stays in the project
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise


MANIFEST = ".hub-undo-manifest.json"   # unusual name: never collides with a backed-up project file


def _write_manifest(backup_dir: Path, root: Path, written: list[tuple[dict, Path]], note: str,
                    created_dirs: list[str] | None = None, group: str = "") -> None:
    """What /undo needs: which files changed, how, their hash right after the change, and new folders.
    `group`: the backup id of the approved patch that this automatic repair belongs to (undone together)."""
    data = {
        "root": str(root), "created": datetime.now().isoformat(timespec="seconds"), "note": " ".join(note.split())[:300],
        "group": group or backup_dir.name,
        "changes": [{"path": change["path"], "action": change["action"], "after_sha256": _sha256(target)}
                    for change, target in written],
        "created_dirs": list(created_dirs or []),
    }
    backup_dir.mkdir(parents=True, exist_ok=True)
    (backup_dir / MANIFEST).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def missing_dirs(root: Path, targets: list[Path]) -> list[str]:
    """Folders (the project root included) that writing ``targets`` will create, deepest first."""
    found: set[Path] = set()
    for target in targets:
        folder = target.parent
        while not folder.exists() and folder != folder.parent:
            found.add(folder)
            folder = folder.parent
    if not root.exists():
        found.add(root)
    return [str(d) for d in sorted(found, key=lambda d: len(d.parts), reverse=True)]


def remove_empty_dirs(dirs: list[str]) -> list[str]:
    """Remove the given folders when empty, deepest first. Returns the ones removed."""
    removed = []
    for folder in sorted((Path(d) for d in dirs), key=lambda d: len(d.parts), reverse=True):
        try:
            if folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()
                removed.append(str(folder))
        except OSError:
            continue
    return removed


def apply_changes(root: Path, changes: list[dict], backup_root: Path, note: str = "", group: str = "") -> ApplyResult:
    """All-or-nothing: verify nothing changed since validation, back up originals, write, roll back on error.

    Every successful apply leaves ``<backup_root>/<time>/.hub-undo-manifest.json`` (plus copies of the modified
    originals), so ``/undo`` can restore modified files and remove created ones later.
    """
    root = Path(root).resolve()
    targets: list[tuple[dict, Path]] = []
    for change in changes:
        try:
            target = check_write(root, change["path"])
        except PathDenied as exc:
            return ApplyResult(False, f"{change['path']}: {exc}")
        if change["action"] == "modify":
            if not target.is_file() or _sha256(target) != change["orig_hash"]:
                return ApplyResult(False, f"{change['path']}: file đã thay đổi từ lúc tạo patch; không áp dụng. Hãy chạy lại /code.")
        elif target.exists():
            return ApplyResult(False, f"{change['path']}: file đã tồn tại từ lúc tạo patch; không ghi đè.")
        targets.append((change, target))

    created_dirs = missing_dirs(root, [t for _, t in targets])
    backup_dir = Path(backup_root) / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    try:
        for change, target in targets:
            if change["action"] == "modify":
                dest = backup_dir / change["path"]
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, dest)
    except OSError as exc:
        return ApplyResult(False, f"Không tạo được bản backup: {exc}")

    written: list[tuple[dict, Path]] = []
    try:
        for change, target in targets:
            _atomic_write(target, file_bytes(change))
            written.append((change, target))
        cancel.note_change()
    except Exception as exc:  # roll back everything written so far
        for change, target in written:
            try:
                if change["action"] == "modify":
                    shutil.copy2(backup_dir / change["path"], target)
                else:
                    target.unlink(missing_ok=True)
            except OSError:
                pass
        remove_empty_dirs(created_dirs)
        return ApplyResult(False, f"Ghi file thất bại, đã hoàn tác: {type(exc).__name__}: {exc}")
    applied = [{"path": c["path"], "action": c["action"], "added": c["added"], "removed": c["removed"]}
               for c, _ in written]
    try:
        _write_manifest(backup_dir, root, written, note, created_dirs, group)
    except OSError:          # the change itself succeeded; only /undo loses this entry
        pass
    return ApplyResult(True, applied=applied, backup_dir=str(backup_dir) if backup_dir.exists() else "")


# --------------------------------------------------------------------------- git (read-only)
GIT_READ_ONLY = {"diff", "rev-parse", "ls-files"}


def _git(root: Path, args: list[str], timeout: int = 20) -> str | None:
    if not args or args[0] not in GIT_READ_ONLY:
        raise ValueError(f"git subcommand không nằm trong allowlist: {args[:1]}")
    try:
        done = subprocess.run(["git", "-C", str(root), "-c", "core.quotepath=false", "--no-pager", *args], capture_output=True, text=True,
                              timeout=timeout, encoding="utf-8", errors="replace")
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode == 0 else None


def git_names(root: Path, args: list[str]) -> list[str]:
    """File names of a git listing. -z: git writes any other list with quotes and codes for some names."""
    return [name for name in (_git(root, [*args, "-z"]) or "").split("\0") if name]


def git_dirty_paths(root: Path) -> set[str] | None:
    """Tracked files with uncommitted changes (relative to root). None if not a git work tree."""
    if (_git(root, ["rev-parse", "--is-inside-work-tree"]) or "").strip() != "true":
        return None
    out = set()
    for extra in ([], ["--cached"]):
        out.update(git_names(root, ["diff", "--name-only", "--relative", *extra]))
    return out


def git_stat(root: Path, paths: list[str]) -> str | None:
    if not paths or (_git(root, ["rev-parse", "--is-inside-work-tree"]) or "").strip() != "true":
        return None
    text = _git(root, ["diff", "--stat", "--relative", "HEAD", "--", *paths])
    return text.strip() if text and text.strip() else None


# --------------------------------------------------------------------------- checks
def project_python(root: Path, configured: str = "") -> str:
    if configured and Path(configured).is_file():
        return str(configured)
    for candidate in (".venv/Scripts/python.exe", ".venv/bin/python", "venv/Scripts/python.exe", "venv/bin/python"):
        path = Path(root) / candidate
        if path.is_file():
            return str(path)
    return sys.executable


def _pyproject_text(root: Path) -> str:
    try:
        return (Path(root) / "pyproject.toml").read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def has_pytest(root: Path) -> bool:
    root = Path(root)
    return ((root / "tests").is_dir() or (root / "pytest.ini").is_file()
            or "[tool.pytest" in _pyproject_text(root) or _root_tests(root))


def _root_tests(root: Path) -> bool:
    """test_*.py next to the code, as small projects have them. All of them must hold tests: pytest imports every one,
    and a script called test_camera.py would start working."""
    files = [*Path(root).glob("test_*.py"), *Path(root).glob("*_test.py")]
    try:
        return bool(files) and all(re.search(r"^\s*(?:async\s+)?def test|^class Test", f.read_text(encoding="utf-8", errors="replace"),
                                             re.MULTILINE) for f in files)
    except OSError:
        return False


def has_ruff(root: Path) -> bool:
    root = Path(root)
    return (root / "ruff.toml").is_file() or (root / ".ruff.toml").is_file() or "[tool.ruff" in _pyproject_text(root)


def _is_test_file(rel: str) -> bool:
    name = Path(rel).name
    return rel.endswith(".py") and (rel.startswith("tests/") or "/tests/" in rel
                                    or name.startswith("test_") or name.endswith("_test.py"))


def plan_checks(root: Path, changed: list[str], python: str = "") -> list[list[str]]:
    """Only run tools the project actually uses (plus the tests the agent itself just wrote)."""
    py = project_python(root, python)
    pyfiles = [p for p in changed if p.endswith(".py")]
    commands: list[list[str]] = []
    if pyfiles:
        prefix = "pycache_prefix=" + os.path.join(tempfile.gettempdir(), "code-agent-pyc")
        commands.append([py, "-X", prefix, "-m", "compileall", "-q", *pyfiles])
        if has_ruff(root):
            commands.append([py, "-m", "ruff", "check", *pyfiles])
    if has_pytest(root):
        commands.append([py, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider"])
    else:
        tests = [p for p in pyfiles if _is_test_file(p)]
        if tests:
            commands.append([py, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", *tests])
    return commands + language_checks(root, changed)


def display_command(argv: list[str]) -> str:
    if argv and is_allowed_check(argv):
        return display_check(argv)
    rest = list(argv[1:])
    if len(rest) >= 2 and rest[0] == "-X":
        rest = rest[2:]
    for i in range(len(rest) - 1):                      # cosmetic flag, not worth showing
        if rest[i:i + 2] == ["-p", "no:cacheprovider"]:
            del rest[i:i + 2]
            break
    first = next((i for i, a in enumerate(rest) if a.endswith(".py")), len(rest))
    files = rest[first:]
    if len(files) > 3:
        files = [*files[:3], f"... (+{len(files) - 3} file)"]
    return " ".join(["python", *rest[:first], *files])


_SECRET_ENV = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL", re.IGNORECASE)


def _clean_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not _SECRET_ENV.search(k)}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    # Windows pipes default to the ANSI code page: a test that prints Vietnamese would fail with
    # UnicodeEncodeError and send the agent "repairing" a bug that does not exist (same as smoke runs).
    env["PYTHONIOENCODING"] = "utf-8"
    env["CI"] = "1"                  # test runners (jest, vitest...) never start in watch mode
    return env


def _is_project_module(root: Path, name: str) -> bool:
    top = name.split(".")[0]
    root = Path(root)
    return any(p.exists() for p in (root / top, root / f"{top}.py", root / "src" / top, root / "src" / f"{top}.py"))


def stale_references(root: Path, changes: list[dict], limit: int = 20) -> dict | None:
    """Top-level functions/classes the patch removed or renamed that other files still import or call
    as `module.name`. Returned as a failed check so the repair round fixes them (0 requests, no false
    alarms on unrelated methods that happen to share the name)."""
    root = Path(root).resolve()
    targets = []
    for change in changes:
        rel = change.get("path") or ""
        names = [n for n in change.get("removed_symbols") or [] if len(n) >= 3 and not n.startswith("__")]
        if names and rel.endswith(".py"):
            module = Path(rel).stem
            if module == "__init__":
                module = Path(rel).parent.name
            for name in names:
                targets.append((rel, name, re.compile(
                    rf"(?:from\s+[\w.]*\b{re.escape(module)}\s+import\s+[^\n#]*\b{re.escape(name)}\b"
                    rf"|\b{re.escape(module)}\.{re.escape(name)}\b)")))
    if not targets:
        return None
    hits: list[str] = []
    for path in iter_project_files(root, max_files=3000):
        if path.suffix != ".py":
            continue
        rel = path.relative_to(root).as_posix()
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue
            for owner, name, pattern in targets:
                if owner != rel and pattern.search(line):
                    hits.append(f"{rel}:{number}: `{name}` đã bị xoá/đổi tên trong {owner} nhưng vẫn được dùng: "
                                f"{line.strip()[:120]}")
        if len(hits) >= limit:
            break
    if not hits:
        return None
    return {"cmd": "kiểm tra tên bị xoá/đổi tên", "ok": False, "skipped": False, "output": "\n".join(hits[:limit])}


def _same_program(one: str, other: str) -> bool:
    """The project's Python under two names: a draft runs in a copy whose .venv is a link to the real one."""
    try:
        return one == other or os.path.samefile(one, other)
    except OSError:
        return False


def run_checks(root: Path, commands: list[list[str]], timeout: int, budget: ToolBudget, python: str = "",
               changed: list[str] | None = None, env: dict[str, str] | None = None) -> list[dict]:
    """Run allowlisted checks. `changed` (files of the patch) lets whole-project checks tell old errors apart."""
    root = Path(root).resolve()
    py = project_python(root, python)
    results: list[dict] = []
    for argv in commands:
        label = display_command(argv)
        ours = is_allowed_command([py, *argv[1:]], py) and _same_program(argv[0], py) if argv else False
        if not (ours or is_allowed_check(argv)):
            results.append({"cmd": label, "ok": False, "skipped": False, "output": "Lệnh không nằm trong allowlist."})
            continue
        if not budget.try_spend():
            results.append({"cmd": label, "ok": True, "skipped": True, "output": "Bỏ qua: đạt giới hạn tool calls."})
            break
        progress(f"Chạy kiểm tra: {label}")
        try:
            done = gate.execute(argv, root, timeout, env or _clean_env())
        except OSError as exc:
            results.append({"cmd": label, "ok": False, "skipped": False, "output": f"Không chạy được: {exc}"})
            continue
        if done.not_run:
            results.append({"cmd": label, "ok": True, "skipped": True, "output": f"Chưa chạy: {done.output}",
                            "note": f"chưa chạy: {done.output}"})
            continue
        if done.returncode is None:
            results.append({"cmd": label, "ok": False, "skipped": False, "output": f"Quá thời gian {timeout}s."})
            continue
        output = done.output[-4000:]
        if re.search(r"No module named '?(pytest|ruff)", output):
            results.append({"cmd": label, "ok": True, "skipped": True, "output": "Bỏ qua: công cụ chưa được cài trong môi trường project."})
        elif (done.returncode != 0 and (m := re.search(r"No module named '([\w.]+)'", output))
              and not _is_project_module(root, m.group(1))):
            results.append({"cmd": label, "ok": True, "skipped": True, "note": f"chưa chạy: thiếu thư viện {m.group(1)}",
                            "output": f"Bỏ qua: Python đang dùng ({py}) thiếu module '{m.group(1)}', không phải lỗi patch. "
                                      "Đặt interpreter của dự án bằng: /code config python_path <đường dẫn python.exe>"})
        elif done.returncode == 5 and "pytest" in label:
            results.append({"cmd": label, "ok": True, "skipped": True, "output": "pytest không tìm thấy test nào."})
        elif done.returncode != 0 and (old := unrelated_failure(label, output, root, changed or [])):
            # errors only in files the patch neither touched nor uses: they were there before
            results.append({"cmd": label, "ok": True, "skipped": False, "output": output,
                            "note": "lỗi có sẵn ở file khác, không do patch này: " + ", ".join(old[:5])})
        else:
            results.append({"cmd": label, "ok": done.returncode == 0, "skipped": False, "output": output})
    return results


def summarize_failures(results: list[dict], limit: int = 3000) -> str:
    chunks = [f"$ {r['cmd']}\n{r['output']}" for r in results if not r["ok"]]
    return "\n\n".join(chunks)[-limit:]

