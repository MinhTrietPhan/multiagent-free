"""Tool loop of the code agent: the model explores the project itself before it proposes edits.

Each model turn returns an `AgentStep` (see prompts.py): either edits (final for this pass) or a batch of
`tool_calls`. Python runs the calls here and appends the results to a scratchpad that goes back to the
model on the next turn. One turn = one Gemini request, so batching several calls per turn keeps the
free-tier cost low, and the Python-built context (gather) is still sent first: an easy task usually
needs no tool turn at all.

Every tool is read-only and deterministic:
* read / grep / glob / ls / outline go through `check_read` (no secrets, no .hubignore/private files,
  nothing outside the project root, nothing ignored).
* run_tests runs the project's tests: the allowlisted `python -m pytest -q -x`, or for other projects
  `go test`, `cargo test`, `npm test`, `dotnet test` (see checks.py).
* run smoke-runs a program / runs a check that `commands.classify_command` puts in the auto tier.
* research looks a question up on the web (Research Agent, lite mode): docs, API changes, an error
  message. Only the question leaves the machine; Python refuses one that carries redacted data.
Edits never happen here: they still go through validate -> approval -> execute.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

from ...privacy import has_placeholder, redact_text
from ...project_files import is_ignored_path, iter_project_files
from .checks import test_command
from .security import PathDenied, check_read, is_private_path, normalize_rel
from .tools import (MAX_FILE_BYTES, TEXT_EXTS, ToolBudget, _file_section, _is_test_file, has_pytest,
                    project_python, read_text_file, run_checks)

TOOLS = ("read", "grep", "glob", "ls", "outline", "refs", "run_tests", "run", "trace", "play", "browse", "research", "skill")
RUNS = {"run_tests", "run", "trace", "play", "browse"}          # tools that run the project's code: capped per pass
MAX_CALLS_PER_TURN = 6
MAX_TEST_RUNS = 3            # per propose pass (run_tests/run/trace/play): runs are slow
MAX_RESEARCH = 1             # per propose pass: a web look-up costs up to RESEARCH_COST requests
RESEARCH_COST = 2
RESEARCH_CAP = 5000
MAX_QUERY_CHARS = 200
READ_CAP = 40_000
GREP_MAX = 50
GLOB_MAX = 100
LS_MAX = 200
OUTLINE_MAX = 150
TEST_OUTPUT_CAP = 3_000
SCAN_FILES = 3_000
EXTRA_TEXT_EXTS = {".c", ".h", ".cpp", ".hpp", ".cs", ".go", ".rs", ".java", ".kt", ".rb", ".php", ".swift",
                   ".vue", ".svelte", ".scss", ".xml", ".lua", ".r", ".dart"}
_SEARCHABLE = TEXT_EXTS | EXTRA_TEXT_EXTS
_OUTLINE_RE = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:pub\s+)?"
    r"(?:function|class|def|interface|type|enum|struct|impl|fn|func)\s+[A-Za-z_$][\w$]*")


# --------------------------------------------------------------------------- helpers
def _searchable(path: Path) -> bool:
    return path.suffix.lower() in _SEARCHABLE or path.name in {"Dockerfile", "Makefile"}


def glob_regex(pattern: str) -> re.Pattern:
    """gitignore-like glob: `**/` = any directories (also none), `*` / `?` never cross `/`."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z", re.IGNORECASE)


def _project_files(root: Path):
    for path in iter_project_files(root, max_files=SCAN_FILES):
        rel = path.relative_to(root).as_posix()
        if not is_private_path(rel, root):
            yield path, rel


def _scope_filter(root: Path, scope: str):
    """`path` argument of grep/glob: a directory prefix or a glob. Empty = whole project."""
    scope = normalize_rel(scope).strip("/")
    if not scope or scope == ".":
        return lambda rel: True
    if any(ch in scope for ch in "*?["):
        rx = glob_regex(scope)
        return lambda rel: bool(rx.match(rel))
    return lambda rel: rel == scope or rel.startswith(scope + "/")


def call_signature(call: dict) -> tuple:
    if call.get("tool") == "research":
        return ("research", research_query(call).casefold(), "", 0, 0, "")
    return (call.get("tool"), normalize_rel(call.get("path") or ""), call.get("pattern") or "",
            int(call.get("start") or 0), int(call.get("end") or 0), " ".join(str(call.get("command") or "").split()))


def describe_call(call: dict) -> str:
    tool, path, pattern = call.get("tool", "?"), normalize_rel(call.get("path") or ""), call.get("pattern") or ""
    if tool == "read":
        start, end = int(call.get("start") or 0), int(call.get("end") or 0)
        return f"read {path}" + (f":{start or 1}-{end or 'hết'}" if start or end else "")
    if tool == "skill":
        return f"skill {path or 'SKILL.md'}" + (f" `{pattern[:60]}`" if pattern else "")
    if tool in {"grep", "glob", "refs"}:
        return f"{tool} `{pattern[:60]}`" + (f" trong {path}" if path else "")
    if tool == "run_tests":
        return "run_tests" + (f" {path}" if path else "")
    if tool == "run":
        return f"run `{' '.join(str(call.get('path') or '').split())[:80]}`"
    if tool == "play":
        return f"play {path or 'game'} `{pattern[:60]}`"
    if tool == "browse":
        target = str(call.get("path") or "").strip()[:80] or "index.html"
        return f"browse {target}" + (f" bấm `{pattern[:60]}`" if pattern else "")
    if tool == "trace":
        command = " ".join(str(call.get("command") or "").split())[:60]
        return f"trace {path}:{call.get('start') or 0} `{pattern[:60]}`" + (f" khi chạy `{command}`" if command else "")
    if tool == "research":
        return f"research `{research_query(call)[:80]}`"
    return f"{tool} {path or '.'}"


# --------------------------------------------------------------------------- tools
def tool_read(root: Path, path: str, start: int = 0, end: int = 0, focus: list[str] | tuple = ()) -> tuple[str, str | None]:
    rel = normalize_rel(path)
    target = check_read(root, rel)
    if not target.is_file():
        raise PathDenied(f"không phải file: {rel}")
    if start or end:
        text, _nl, _digest = read_text_file(target)
        lines = text.split("\n")
        first = max(1, start or 1)
        last = min(len(lines), end or len(lines))
        if first > len(lines):
            return f"(file chỉ có {len(lines)} dòng)", None
        body, size, shown_last = [], 0, first - 1
        for number in range(first, last + 1):
            line = lines[number - 1]
            if size + len(line) + 1 > READ_CAP:
                break
            body.append(line)
            size += len(line) + 1
            shown_last = number
        more = f' next_start="{shown_last + 1}"' if shown_last < len(lines) else ""
        return (f'<file path="{rel}" lines="{first}-{shown_last}" total="{len(lines)}"{more}>\n'
                + "\n".join(body) + "\n</file>"), rel
    section = _file_section(root, rel, READ_CAP, focus)
    if section is None:
        read_text_file(target)                       # raises the precise reason (binary, too large...)
        raise ValueError("không đọc được file")
    return section, rel


def tool_grep(root: Path, pattern: str, scope: str = "") -> str:
    pattern = (pattern or "").strip()[:200]
    if not pattern:
        raise ValueError("grep cần pattern")
    try:
        rx = re.compile(pattern, re.IGNORECASE)
    except re.error:
        rx = re.compile(re.escape(pattern), re.IGNORECASE)
    keep = _scope_filter(root, scope)
    hits, extra = [], 0
    for path, rel in _project_files(root):
        if not keep(rel) or not _searchable(path):
            continue
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for number, line in enumerate(text.split("\n"), 1):
            if rx.search(line):
                if len(hits) < GREP_MAX:
                    snippet = line.strip()
                    hits.append(f"{rel}:{number}: {snippet[:200]}")
                else:
                    extra += 1
    if not hits:
        return "(không có kết quả)"
    tail = f"\n(+{extra} kết quả khác: thu hẹp pattern hoặc path)" if extra else ""
    return "\n".join(hits) + tail


def tool_glob(root: Path, pattern: str, scope: str = "") -> str:
    pattern = normalize_rel(pattern or "").strip("/") or "**"
    rx = glob_regex(pattern)
    by_name = "/" not in pattern
    keep = _scope_filter(root, scope)
    found, extra = [], 0
    for path, rel in _project_files(root):
        if not keep(rel) or not rx.match(path.name if by_name else rel):
            continue
        if len(found) < GLOB_MAX:
            found.append(rel)
        else:
            extra += 1
    if not found:
        return "(không có file khớp)"
    return "\n".join(sorted(found)) + (f"\n(+{extra} file khác)" if extra else "")


def tool_ls(root: Path, path: str = "") -> str:
    rel = normalize_rel(path).strip("/")
    target = root if rel in {"", "."} else check_read(root, rel)
    if not target.is_dir():
        raise PathDenied(f"không phải thư mục: {rel}")
    entries = []
    for child in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.casefold())):
        child_rel = child.relative_to(root).as_posix()
        if is_ignored_path(child_rel, root) or is_private_path(child_rel, root):
            continue
        entries.append(child.name + ("/" if child.is_dir() else ""))
        if len(entries) >= LS_MAX:
            entries.append("...")
            break
    return "\n".join(entries) or "(thư mục rỗng)"


def tool_outline(root: Path, path: str) -> str:
    rel = normalize_rel(path)
    text, _nl, _digest = read_text_file(check_read(root, rel))
    lines: list[str] = []
    if rel.endswith(".py"):
        try:
            tree = ast.parse(text)
        except SyntaxError as exc:
            raise ValueError(f"lỗi cú pháp dòng {exc.lineno}") from None
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                lines.append(f"L{node.lineno}-{node.end_lineno} def {node.name}({ast.unparse(node.args)})")
            elif isinstance(node, ast.ClassDef):
                lines.append(f"L{node.lineno}-{node.end_lineno} class {node.name}")
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        lines.append(f"  L{item.lineno}-{item.end_lineno} def {item.name}({ast.unparse(item.args)})")
            elif isinstance(node, (ast.Assign, ast.AnnAssign)) and node.col_offset == 0:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                names = [t.id for t in targets if isinstance(t, ast.Name)]
                if names and names[0].isupper():
                    lines.append(f"L{node.lineno} {', '.join(names)} = …")
    else:
        for number, line in enumerate(text.split("\n"), 1):
            if _OUTLINE_RE.match(line) or (rel.endswith(".md") and line.startswith("#")):
                lines.append(f"L{number} {line.strip()[:160]}")
    if len(lines) > OUTLINE_MAX:
        lines = [*lines[:OUTLINE_MAX], f"... (+{len(lines) - OUTLINE_MAX} mục)"]
    total = text.count("\n") + 1
    return f"{rel} ({total} dòng)\n" + ("\n".join(lines) or "(không thấy định nghĩa nào)")


def tool_run_tests(root: Path, path: str, settings, budget: ToolBudget) -> str:
    if not settings.auto_run_tests:
        raise ValueError("auto_run_tests=false: người dùng tắt chạy test")
    rel = normalize_rel(path).strip("/")
    targets: list[str] = []
    argv: list[str] | None = None
    if rel:
        check_read(root, rel)
        if not _is_test_file(rel) or not (root / rel).is_file():
            raise ValueError(f"run_tests chỉ nhận một file test pytest có sẵn: {rel} "
                             "(dự án khác: để path rỗng, hoặc dùng run với lệnh test cụ thể)")
        targets = [rel]
    elif not has_pytest(root):
        argv = test_command(root)        # go test / cargo test / npm test / dotnet test
        if argv is None:
            raise ValueError("không nhận ra bộ test của project (pytest, go test, cargo test, npm test, dotnet test)")
    if argv is None:
        py = project_python(root, settings.python_path)
        argv = [py, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", *targets]
    result = run_checks(root, [argv], settings.command_timeout, budget, settings.python_path)[0]
    status = "bỏ qua" if result.get("skipped") else ("OK" if result["ok"] else "LỖI")
    output = result.get("output", "")[-TEST_OUTPUT_CAP:]
    return f"[{status}] {result['cmd']}\n{output}".strip()


def tool_run(root: Path, command: str, settings) -> str:
    """Smoke-run a program that already exists (auto tier only: never installs, never asks)."""
    from .commands import AUTO, classify_command, run_command

    if not settings.auto_run_tests:
        raise ValueError("auto_run_tests=false: người dùng tắt chạy lệnh")
    cmd = classify_command(command, root)
    if cmd.tier != AUTO:
        raise ValueError(f"run chỉ chạy thử chương trình/test có sẵn ({cmd.reason or 'cần hỏi người dùng'}); "
                         "lệnh cài đặt hãy ghi vào commands")
    result = run_command(cmd, root, settings.command_timeout, settings.python_path)
    status = "bỏ qua" if result.get("skipped") else ("OK" if result["ok"] else "LỖI")
    note = f" ({result['note']})" if result.get("note") else ""
    return f"[{status}{note}] {cmd.text}\n{result.get('output', '')[-TEST_OUTPUT_CAP:]}".strip()


def tool_play(root: Path, entry: str, keys: str, seconds: int, settings) -> str:
    """Play the pygame game with scripted keys and report the loop's variables (0 requests)."""
    from . import game_probe

    if not settings.auto_run_tests:
        raise ValueError("auto_run_tests=false: người dùng tắt chạy chương trình")
    entry = normalize_rel(entry) if entry else game_probe.game_entry(root)
    if entry:
        check_read(root, entry)
    schedule = game_probe.parse_keys(keys) or game_probe.keys_for("", start=game_probe.start_key(root, entry))
    return game_probe.render(game_probe.play(root, entry, schedule, seconds or 6, settings.python_path))


def research_query(call: dict) -> str:
    return " ".join(str(call.get("pattern") or call.get("path") or "").split())


def check_research_query(query: str) -> str:
    """The question as it may leave the machine, or ValueError. Search engines are not behind the LLM
    gateway, so a question that would need redaction (keys, emails, private paths/terms) is refused."""
    if not query:
        raise ValueError("research cần câu hỏi trong pattern")
    if len(query) > MAX_QUERY_CHARS:
        raise ValueError(f"câu hỏi research dài quá {MAX_QUERY_CHARS} ký tự: hỏi ngắn, chung (tên thư viện + lỗi)")
    redacted, counts = redact_text(query)
    if counts or has_placeholder(query) or redacted != query:
        raise ValueError("câu hỏi chứa dữ liệu nhạy cảm (đã bị che); hỏi chung chung, không kèm key/đường dẫn/tên riêng")
    return query


def default_researcher(query: str) -> tuple[str, int]:
    from ..research.controller.pipeline import quick_research      # lazy: research deps are optional
    return quick_research(query, RESEARCH_CAP)


def _is_skill_file(root: Path, skills, path: str) -> bool:
    """The model asked for "references/x.md" of the skill with the tool for project files."""
    from ...skills import use
    if (root / path).exists():
        return False
    try:
        return bool(use.read(list(skills), path))
    except ValueError:
        return False


def run_tool(root: Path, call: dict, settings, budget: ToolBudget, focus: list[str] | tuple = (),
             skills: list[str] | tuple = ()) -> tuple[str, str | None]:
    """Run one call. Returns (result text for the model, file path when a file was read). Never raises."""
    root = Path(root).resolve()
    tool = call.get("tool")
    path = call.get("path") or ""
    try:
        if tool == "skill" or tool == "read" and skills and _is_skill_file(root, skills, path):
            from ...skills import use
            return use.read(list(skills), path, call.get("pattern") or "", READ_CAP), None
        if tool == "read":
            return tool_read(root, path, int(call.get("start") or 0), int(call.get("end") or 0), focus)
        if tool == "grep":
            return tool_grep(root, call.get("pattern") or "", path), None
        if tool == "glob":
            return tool_glob(root, call.get("pattern") or "", path), None
        if tool == "ls":
            return tool_ls(root, path), None
        if tool == "outline":
            return tool_outline(root, path), None
        if tool == "refs":
            from .symbols import find_refs
            return find_refs(root, call.get("pattern") or path, path if call.get("pattern") else ""), None
        if tool == "run_tests":
            return tool_run_tests(root, path, settings, budget), None
        if tool == "run":
            return tool_run(root, path, settings), None
        if tool == "trace":
            from .trace import tool_trace
            return tool_trace(root, path, int(call.get("start") or 0), call.get("pattern") or "",
                              str(call.get("command") or ""), settings), None
        if tool == "browse":
            from .webcheck import tool_browse
            return tool_browse(root, str(call.get("path") or ""), call.get("pattern") or "", settings), None
        if tool == "play":
            return tool_play(root, path, call.get("pattern") or "", int(call.get("end") or 0), settings), None
        if tool == "research":
            return "LỖI: research do vòng công cụ chạy riêng (cần ngân sách request)", None
        return f"LỖI: không có công cụ {tool!r}. Dùng một trong: {', '.join(TOOLS)}", None
    except PathDenied as exc:
        return f"BỊ CHẶN: {exc}", None
    except (ValueError, OSError) as exc:
        return f"LỖI: {exc}", None


# --------------------------------------------------------------------------- scratchpad
class Scratchpad:
    """Tool results of this pass. Rendered newest-first within a char budget; older results that do
    not fit are collapsed to their one-line header (the model can call the tool again)."""

    def __init__(self, cap: int):
        self.cap = max(4000, int(cap))
        self.entries: list[tuple[int, str, str]] = []

    def add(self, turn: int, header: str, body: str) -> None:
        self.entries.append((turn, header, body))

    def __bool__(self) -> bool:
        return bool(self.entries)

    def render(self) -> str:
        blocks, room = [], self.cap
        for turn, header, body in reversed(self.entries):
            full = f'<tool_result turn="{turn}" call="{header}">\n{body}\n</tool_result>'
            if len(full) <= room:
                blocks.append(full)
                room -= len(full)
            else:
                short = f'<tool_result turn="{turn}" call="{header}" collapsed="true"/>'
                blocks.append(short)
                room -= len(short)
        return "\n".join(reversed(blocks))


def normalize_calls(step, limit: int = MAX_CALLS_PER_TURN) -> list[dict]:
    """tool_calls of a model turn (plus the legacy need_files, as reads), de-duplicated and capped."""
    calls = [c.model_dump() if hasattr(c, "model_dump") else dict(c) for c in (getattr(step, "tool_calls", None) or [])]
    calls += [{"tool": "read", "path": p} for p in (getattr(step, "need_files", None) or []) if p]
    unique, seen = [], set()
    for call in calls:
        call["path"] = normalize_rel(call.get("path") or "")
        sig = call_signature(call)
        if sig not in seen:
            seen.add(sig)
            unique.append(call)
    return unique[:limit]
