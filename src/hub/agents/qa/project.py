"""Resolve the project QA should inspect without guessing across the whole disk."""
from __future__ import annotations

import json
import os
import re
import time
import unicodedata
from pathlib import Path

from langgraph.types import interrupt
from ...project_files import is_ignored_path


_IGNORE_DIRS = {
    ".git", ".hg", ".svn", ".venv", "venv", "env", "node_modules",
    "__pycache__", "site-packages", "dist", "build", ".idea", ".vscode",
    ".mypy_cache", ".pytest_cache", ".next", "target",
}
_PROJECT_MARKERS = {
    "pyproject.toml", "setup.py", "setup.cfg", "package.json", "Cargo.toml",
    "go.mod", "pom.xml", "build.gradle", "requirements.txt", "composer.json",
    "Gemfile", "mix.exs", "*.sln",
}
_MAX_PROJECTS = 300
_SCAN_TTL = 30.0          # seconds a workspace scan is reused (it now runs for every question)
_SCANS: dict[tuple, tuple[float, list[Path]]] = {}


def _is_project_dir(path: Path) -> bool:
    try:
        if any(path.glob("PROJECT_CONTEXT*.md")):
            return True
        for marker in _PROJECT_MARKERS:
            if marker.startswith("*"):
                if any(path.glob(marker)):
                    return True
            elif (path / marker).is_file():
                return True
        return (path / ".git").exists()
    except OSError:
        return False


_REGISTRY = "workspaces.json"


def _registry_path() -> Path:
    from ...memory.store import data_dir
    return data_dir() / _REGISTRY


def registered_roots() -> list[str]:
    """Folders added at run time (new projects created by the Code Agent), kept in <HUB_DATA_DIR>."""
    try:
        data = json.loads(_registry_path().read_text(encoding="utf-8"))
        return [str(item) for item in data.get("roots", []) if isinstance(item, str)]
    except (OSError, ValueError, AttributeError):
        return []


def add_workspace_root(path: str | Path) -> None:
    """Remember a new project folder so later requests, /undo, VS Code and MCP accept it as a workspace."""
    resolved = str(Path(path).resolve())
    roots = [r for r in registered_roots() if r.casefold() != resolved.casefold()]
    roots.append(resolved)
    target = _registry_path()
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps({"roots": roots[-200:]}, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)
    _SCANS.clear()


def workspace_roots() -> list[Path]:
    """Read explicitly configured workspace roots; default to cwd only."""
    raw = os.getenv("HUB_WORKSPACE_ROOTS", "").strip()
    if not raw:
        values = [str(Path.cwd())]
    else:
        # Semicolon is the documented separator and works for Windows paths.
        values = [item.strip().strip('"') for item in raw.split(";") if item.strip()]
        if len(values) == 1 and os.pathsep in values[0] and os.pathsep != ";":
            values = [item.strip() for item in values[0].split(os.pathsep) if item.strip()]

    values += registered_roots()          # projects the Code Agent created (with the user's approval)

    roots: list[Path] = []
    seen: set[str] = set()
    for value in values:
        path = Path(value).expanduser()
        try:
            resolved = path.resolve()
            key = str(resolved).casefold()
            if resolved.is_dir() and key not in seen:
                roots.append(resolved)
                seen.add(key)
        except OSError:
            continue
    return roots


def discover_projects(roots: list[Path] | None = None) -> list[Path]:
    """Find project directories only beneath configured roots (bounded depth/count)."""
    roots = roots if roots is not None else workspace_roots()
    found: dict[str, Path] = {}
    try:
        max_depth = max(1, int(os.getenv("HUB_PROJECT_SCAN_DEPTH", "4")))
    except ValueError:
        max_depth = 4

    key = (tuple(str(r) for r in roots), max_depth)
    cached = _SCANS.get(key)
    if cached and time.monotonic() - cached[0] < _SCAN_TTL and all(p.is_dir() for p in cached[1]):
        return list(cached[1])

    made = {r.casefold() for r in registered_roots()}       # built by the Code Agent: a lone index.html is a project too
    for root in roots:
        if _is_project_dir(root) or str(root).casefold() in made:
            found[str(root).casefold()] = root
        root_depth = len(root.parts)
        for current, dirs, _files in os.walk(root):
            current_path = Path(current)
            depth = len(current_path.parts) - root_depth
            dirs[:] = sorted(
                d for d in dirs
                if d not in _IGNORE_DIRS
                and not d.startswith(".")
                and not is_ignored_path((current_path / d).relative_to(root).as_posix(), root)
            )
            if depth >= max_depth:
                dirs[:] = []
            if current_path != root and _is_project_dir(current_path):
                found[str(current_path.resolve()).casefold()] = current_path.resolve()
                if len(found) >= _MAX_PROJECTS:
                    break
        if len(found) >= _MAX_PROJECTS:
            break

    result = sorted(found.values(), key=lambda p: str(p).casefold())
    _SCANS[key] = (time.monotonic(), result)
    return list(result)


def _extract_explicit_path(text: str) -> tuple[str, Path] | None:
    candidates: list[str] = []
    quoted = re.findall(r'["\']([^"\']+)["\']', text)
    candidates.extend(
        item for item in quoted
        if "/" in item or "\\" in item or item.startswith(("~", "."))
    )
    candidates.extend(re.findall(r"[A-Za-z]:[\\/][^\s\"'`<>|]+", text))
    candidates.extend(re.findall(r"(?<![\w:])/(?:[^\s\"'`<>|]+)", text))

    for raw in candidates:
        cleaned = raw.strip().rstrip(".,;:)")
        if not cleaned:
            continue
        path = Path(cleaned).expanduser()
        try:
            if path.is_dir():
                return raw, path.resolve()
        except OSError:
            continue
    return None


_DEICTIC = ("này", "kia", "đó", "hiện tại", "hiện giờ", "của tôi", "của mình", "tôi", "mình", "đang mở",
            "đang làm", "this", "current")
# Words that end a project name inside a sentence: "dự án agent hub cần thêm gì" -> "agent hub".
_HINT_STOP = re.compile(
    r"\s+(?:của tôi|của mình|này|kia|hiện tại|đó|trong|với|thì|là|đang|cần|có|nên|bị|được|để|gì|như|thế|"
    r"nào|sao|nè|ơi|à|hả|nhé|nha|và|ra|làm|giúp|cho|ở|tại|về|đi|tìm|xem|sửa|thêm|viết|chạy|tạo|giải thích|"
    r"phân tích|hàm|file|class|không|chưa|bằng|mà|hay|rồi|luôn|nhỉ|vậy|dùng|sử dụng|từ|theo)\b",
    re.IGNORECASE,
)
_CURRENT = re.compile(r"\b(?:dự\s+án|project|repo)\s+(?:này|hiện tại|của tôi|của mình|đang mở)\b|\bthis\s+(?:project|repo)\b",
                      re.IGNORECASE)
_CANCEL = {"0", "q", "quit", "cancel", "hủy", "huỷ", "thôi", "bỏ qua"}
_ANSWER_PREFIX = re.compile(r"^(?:dự\s+án|project|repo|thư\s+mục|folder)\s*[:\-]?\s*", re.IGNORECASE)
# Single-word folder names that are too common to count as "the user named this project".
_GENERIC_NAMES = {"python", "project", "projects", "source", "server", "client", "models", "scripts", "utils",
                  "tests", "notebooks", "frontend", "backend", "data", "demo", "docs", "train", "model", "agent"}
_MAX_ASK_ATTEMPTS = 3
_QUANTIFIERS = {"1", "một", "các", "những", "mấy", "vài", "nhiều", "mọi", "a", "an", "new", "mỗi"}
_NOT_A_NAME = {"mới", "khác", "nào", "gì", "không", "đầu", "riêng", "cá"}     # "dự án mới", "dự án nào"...


def _is_deictic(hint: str) -> bool:
    folded = hint.casefold()
    return any(folded == word or folded.startswith(word + " ") for word in _DEICTIC)


def _extract_project_hint(text: str) -> str | None:
    """'dự án agent hub cần thêm gì' -> 'agent hub'; 'dự án này ...' -> None (= the current project)."""
    match = re.search(
        r"\b(?:project|repo(?:sitory)?|dự\s+án)\s+(?:là\s+|tên\s+(?:là\s+)?)?[\"'`]?([\w .-]{2,80})",
        text,
        re.IGNORECASE,
    )
    if not match:
        return None
    before = text[:match.start()].split()
    if before and before[-1].casefold() in _QUANTIFIERS:          # "code 1 dự án", "các dự án": not a name
        return None
    hint = match.group(1).strip().strip(" .,:;!?\"'`")
    if not hint or _is_deictic(hint) or hint.split()[0].casefold() in _NOT_A_NAME:
        return None
    hint = _HINT_STOP.split(hint, maxsplit=1)[0].strip(" .,:;!?\"'`")
    hint = " ".join(hint.split()[:4])
    if hint.casefold() in {"root", "code", "project", "repo", "khác", "mới"}:
        return None
    return hint or None


def _fold(text: str) -> str:
    """Case- and accent-insensitive: 'Trò chơi con rắn' -> 'tro choi con ran' (matches tro-choi-con-ran)."""
    text = unicodedata.normalize("NFD", (text or "").replace("đ", "d").replace("Đ", "D"))
    return "".join(c for c in text if unicodedata.category(c) != "Mn").casefold()


def _squash(text: str) -> str:
    return re.sub(r"[\W_]+", "", _fold(text), flags=re.UNICODE)


def _name_tokens(name: str) -> list[str]:
    return [t.casefold() for t in re.findall(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+", name)]


def _token_match(text: str, pool: list[Path]) -> list[Path]:
    """The ONE project whose name shares the most words with `text` ('bearing á' -> Bearing_GAF_HybridDL).
    Only used where the user is naming a project (an answer to 'which project?', 'dự án <tên>')."""
    words = set(re.findall(r"\w+", _fold(text)))
    scores = {}
    for project in pool:
        hits = [t for t in set(_name_tokens(project.name)) if len(t) >= 3 and t not in _GENERIC_NAMES and t in words]
        if hits:
            scores[project] = sum(len(t) for t in hits)
    if not scores:
        return []
    best = max(scores.values())
    top = [p for p, score in scores.items() if score == best]
    return top if len(top) == 1 else []


def _looks_like_a_name(hint: str) -> bool:
    """A hint that matched no project still counts as a name unless it is one short/generic word."""
    words = hint.split()
    return len(words) > 1 or (len(hint) > 4 and hint.casefold() not in _GENERIC_NAMES)


def _match_projects(hint: str, projects: list[Path]) -> list[Path]:
    normalized = _squash(hint)          # '_' counts as a separator too: 'bearing gaf' ~ Bearing_GAF_HybridDL
    if not normalized:
        return []
    exact = [p for p in projects if _squash(p.name) == normalized]
    if exact:
        return exact
    return [p for p in projects if normalized in _squash(p.name) or _squash(p.name) in normalized]


def _name_pattern(name: str) -> re.Pattern | None:
    """'agent-hub' / 'AgentHub' / 'Bearing_GAF_HybridDL' -> regex that also matches 'agent hub', 'agenthub'."""
    tokens = _name_tokens(name)
    if not tokens:
        return None
    if len(tokens) == 1 and (len(tokens[0]) < 5 or tokens[0] in _GENERIC_NAMES):
        return None
    if sum(map(len, tokens)) < 4:
        return None
    return re.compile(r"(?<!\w)" + r"[\s_.\-]*".join(map(re.escape, tokens)) + r"(?!\w)")


def mentioned_projects(text: str, projects: list[Path]) -> list[Path]:
    """Projects whose folder name appears in the message ('agent hub nè' -> agent-hub)."""
    folded = _fold(text)
    patterns = {}
    for project in projects:
        pattern = _name_pattern(project.name)
        if pattern and pattern.search(folded):
            patterns[project] = pattern
    # 'hub-core' inside 'agent-hub-core': keep the longest name only.
    return [p for p, pattern in patterns.items()
            if not any(q != p and len(q.name) > len(p.name) and pattern.search(q.name.casefold()) for q in patterns)]


def _answer_to_path(answer: str, candidates: list[Path]) -> Path | None:
    """Understand '2', 'agent hub', 'dự án .', 'D:\\code\\x' as an answer to a project question."""
    value = answer.strip().strip("\"'`")
    stripped = _ANSWER_PREFIX.sub("", value).strip().strip("\"'`")
    value = stripped or value
    if not value:
        return None
    if value.isdigit() and candidates and 1 <= int(value) <= len(candidates):
        return candidates[int(value) - 1]
    path = Path(value).expanduser()
    try:
        if path.is_dir():
            return path.resolve()
    except OSError:
        pass
    pool = candidates or discover_projects()
    matches = mentioned_projects(value, pool) or _match_projects(value, pool) or _token_match(value, pool)
    return matches[0] if len(matches) == 1 else None


def _ask(prompt: str, candidates: list[Path]) -> Path:
    """Ask until the answer names a project (a few attempts); '0' cancels."""
    answer, first = "", prompt
    for _ in range(_MAX_ASK_ATTEMPTS):
        answer = str(interrupt(prompt)).strip()
        if answer.strip("\"'`").casefold() in _CANCEL:
            raise InterruptedError("Người dùng đã huỷ chọn dự án.")
        chosen = _answer_to_path(answer, candidates)
        if chosen is not None:
            return chosen
        prompt = f"Không hiểu `{answer}` là dự án nào.\n\n{first}"     # keep the list (and its buttons)
    raise FileNotFoundError(f"Không tìm thấy thư mục dự án: {answer}")


def _project_list(projects: list[Path], limit: int = 10) -> list[str]:
    lines = [f"{i}. {path.name} — {path}" for i, path in enumerate(projects[:limit], 1)]
    if len(projects) > limit:
        lines.append(f"… và {len(projects) - limit} dự án khác (nhập tên hoặc đường dẫn)")
    return lines


def _ask_for_path(reason: str = "", *, allow_interrupt: bool = True) -> Path:
    if not allow_interrupt:
        raise FileNotFoundError(
            reason or "Chưa xác định được project root; cần chọn dự án trước khi chạy song song."
        )
    projects = discover_projects()
    lines = [reason, ""] if reason else []
    if projects:
        lines.append("Các dự án trong workspace:")
        lines += _project_list(projects)
        lines.append("Nhập số, tên dự án, đường dẫn thư mục hoặc `.` (thư mục hiện tại); 0 để huỷ:")
    else:
        lines.append("Không tìm thấy dự án nào trong HUB_WORKSPACE_ROOTS. Nhập đường dẫn thư mục dự án (0 để huỷ):")
    return _ask("\n".join(lines), projects[:10])


def _choose_project(candidates: list[Path], *, allow_interrupt: bool = True) -> Path:
    if not allow_interrupt:
        raise FileNotFoundError("Có nhiều dự án phù hợp; hãy chọn project root trước khi yêu cầu phối hợp agent.")
    lines = ["Tìm thấy nhiều dự án phù hợp. Chọn dự án cần làm việc:"]
    lines += _project_list(candidates, limit=len(candidates))
    lines.append("Nhập số, tên dự án hoặc đường dẫn khác; 0 để huỷ.")
    return _ask("\n".join(lines), candidates)


def _cwd_project(projects: list[Path]) -> Path | None:
    try:
        cwd = Path.cwd().resolve()
    except OSError:
        return None
    return next((p for p in projects if p == cwd), None)


_WORKED = re.compile(r"^(Project|📁 Dự án mới(?: tại)?): (.+?)\s*$", re.MULTILINE)


def _just_created(state: dict, question: str, bound: Path) -> Path | None:
    """The project the Code Agent made earlier in this conversation: "xuất quá số thì phải báo" goes on with it, not with
    the folder of the session. None once the work went back to the session's project."""
    answers = [m for m in state.get("messages") or [] if getattr(m, "type", "") == "ai"]
    for message in reversed(answers[-12:]):
        found = _WORKED.search(str(message.content)) if getattr(message, "name", "") == "code" else None
        if not found:
            continue
        root = Path(found.group(2))
        if root == bound or not root.is_dir():
            return None
        if found.group(1) == "Project":
            continue                              # one turn in another folder: who made it stands further back
        named = re.findall(r"[\w./-]+\.\w{1,5}\b", question or "")
        if any((bound / n).is_file() and not (root / n).is_file() for n in named):
            return None                           # a file only the session's project has
        return root.resolve()
    return None


def resolve_project(state: dict, question: str, *, allow_interrupt: bool = True) -> tuple[Path, str]:
    """Pick the project and say why: 'path', 'name', 'mention', 'active', 'current', 'only' or 'chosen'.

    Order: explicit path > 'dự án <tên>' > a project name mentioned anywhere > the project already in
    use > 'dự án này' = the folder the hub runs in > the only project > ask (with a numbered list).
    """
    from ...projects import bound_root
    bound = bound_root()
    explicit = _extract_explicit_path(question)
    if explicit:
        if bound and (explicit[1] == bound or bound in explicit[1].parents):
            return bound, "active"              # a folder inside the session's project
        return explicit[1], "path"

    hint = _extract_project_hint(question)
    if bound:                                   # the session belongs to a project: a name alone never moves the work
        projects = [p for p in discover_projects() if p != bound and bound not in p.parents]
        others = mentioned_projects(hint, projects) if hint else []
        if others and allow_interrupt:
            return _choose_project([bound, *others[:5]]), "chosen"
        return (_just_created(state, question, bound) or bound), "active"
    if hint:
        projects = discover_projects()
        matches = mentioned_projects(hint, projects) or _match_projects(hint, projects) or _token_match(hint, projects)
        if len(matches) == 1:
            return matches[0], "name"
        if len(matches) > 1:
            return _choose_project(matches, allow_interrupt=allow_interrupt), "chosen"
        if not _looks_like_a_name(hint):          # "dự án web", "dự án app": a kind of project, not a name
            hint = None
    if hint:
        return _ask_for_path(
            f"Không tìm thấy dự án `{hint}` trong các workspace đã cấu hình.",
            allow_interrupt=allow_interrupt,
        ), "chosen"

    projects = discover_projects()
    active = state.get("active_project_root")
    active_path = Path(active).expanduser() if active else None
    if active_path is not None and not active_path.is_dir():
        active_path = None

    mentioned = mentioned_projects(question, projects)
    if active_path is not None and any(p == active_path.resolve() for p in mentioned):
        return active_path.resolve(), "active"
    if len(mentioned) == 1:
        return mentioned[0], "mention"
    if len(mentioned) > 1:
        return _choose_project(mentioned, allow_interrupt=allow_interrupt), "chosen"

    if active_path is not None:
        return active_path.resolve(), "active"

    if _CURRENT.search(question or ""):
        here = _cwd_project(projects)
        if here is not None:
            return here, "current"
    if len(projects) == 1:
        return projects[0], "only"
    if len(projects) > 1:
        return _choose_project(projects, allow_interrupt=allow_interrupt), "chosen"
    return _ask_for_path(allow_interrupt=allow_interrupt), "chosen"


def resolve_project_root(state: dict, question: str, *, allow_interrupt: bool = True) -> Path:
    """Resolve explicit path/name first, then remembered project, then unique workspace match."""
    return resolve_project(state, question, allow_interrupt=allow_interrupt)[0]
