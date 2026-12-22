"""Deterministic exploration for the code agent (no LLM call in this module).

* ``build_index``      — import graph + top-level symbols of every Python file, cached by
  (mtime, size) under ``<HUB_DATA_DIR>/code-agent/index/``.
* ``related_files``    — files that define names the request mentions, files that import the
  target (registries/factories first) and project modules the target imports. This replaces the
  old "which files should I read?" LLM rounds.
* ``slice_python``     — shows a long file by its structure: imports, every signature, and the
  full bodies of the definitions that matter for the request (instead of head + tail, which
  hid the middle of the file — usually the function to change).
* ``unregistered``     — after a patch: a new class/function nobody references while its siblings
  are registered somewhere (factory, __init__, config) -> probably a missing registration step.
* ``save_recipe`` / ``find_recipes`` — "skills" learned from successful runs, written by Python
  into ``<project>/.hub/skills/<slug>/SKILL.md`` and used to preload files next time.
"""
from __future__ import annotations

import ast
import hashlib
import json
import re
import unicodedata
import warnings
from collections import Counter
from pathlib import Path
from ...faults import swallowed

from ...memory.store import data_dir
from ...privacy import is_private_path
from ...project_files import iter_project_files

MAX_INDEX_FILES = 800
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")
_REGISTRY_HINT = re.compile(
    r"""\{\s*["'][\w.-]+["']\s*:\s*[A-Za-z_]\w*|==\s*["'][\w.-]+["']\s*:|choices\s*=|\bregist(?:er|ry)\b|"""
    r"""factory|get_model|build_model|create_model|\bMODELS\b|\bREGISTRY\b|__all__""", re.IGNORECASE)
_SKIP_TERMS = {"self", "none", "true", "false", "return", "import", "from", "class", "def", "file", "code",
               "python", "thêm", "sửa", "trong", "vào", "cho", "của", "một", "các", "những", "with", "that"}


def _parse(text: str):
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            return ast.parse(text)
    except (SyntaxError, ValueError):
        return None


def top_symbols(text: str | None) -> list[str]:
    tree = _parse(text or "")
    if tree is None:
        return []
    return [n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]


def is_test_path(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1]
    return rel.startswith(("tests/", "test/")) or "/tests/" in rel or name.startswith("test_") or name.endswith("_test.py")


# --------------------------------------------------------------------------- index
def _module_names(rel: str) -> list[str]:
    parts = rel[:-3].split("/")
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return [".".join(parts[i:]) for i in range(len(parts)) if parts[i:]]


def _imports(tree, rel: str) -> list[str]:
    package = rel.split("/")[:-1]
    out: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package[: max(0, len(package) - (node.level - 1))]
                module = ".".join(base + ([node.module] if node.module else []))
            else:
                module = node.module or ""
            if module:
                out.append(module)
                out += [f"{module}.{alias.name}" for alias in node.names if alias.name != "*"]
    return list(dict.fromkeys(out))


def _cache_path(root: Path) -> Path:
    key = hashlib.sha1(str(root).casefold().encode("utf-8")).hexdigest()[:16]
    path = data_dir() / "code-agent" / "index" / f"{key}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def build_index(root: Path) -> dict[str, dict]:
    """{rel: {"imports": [...], "symbols": [...]}} for every non-private Python file (cached)."""
    root = Path(root).resolve()
    cache_file = _cache_path(root)
    try:
        cached = json.loads(cache_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cached = {}
    index: dict[str, dict] = {}
    changed = False
    for count, path in enumerate(iter_project_files(root, max_files=4000)):
        if count > 4000 or len(index) >= MAX_INDEX_FILES:
            break
        if path.suffix != ".py":
            continue
        rel = path.relative_to(root).as_posix()
        if is_private_path(rel, root):
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        stamp = [stat.st_mtime_ns, stat.st_size]
        entry = cached.get(rel)
        if entry and entry.get("stamp") == stamp:
            index[rel] = entry
            continue
        if stat.st_size > 400_000:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        tree = _parse(text)
        entry = {"stamp": stamp, "imports": _imports(tree, rel) if tree else [],
                 "symbols": top_symbols(text) if tree else []}
        index[rel] = entry
        changed = True
    if changed or set(index) != set(cached):
        try:
            cache_file.write_text(json.dumps(index), encoding="utf-8")
        except OSError:
            pass
    return index


def module_map(index: dict[str, dict]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    # Shorter paths win ties so "calc" maps to src/calc.py rather than a nested namesake.
    for rel in sorted(index, key=lambda r: (r.count("/"), r)):
        for name in _module_names(rel):
            mapping.setdefault(name, rel)
    return mapping


def imports_of(index: dict, rel: str, mmap: dict[str, str]) -> list[str]:
    found: list[str] = []
    for name in index.get(rel, {}).get("imports", []):
        parts = name.split(".")
        for end in range(len(parts), 0, -1):
            target = mmap.get(".".join(parts[:end]))
            if target:
                if target != rel and target not in found:
                    found.append(target)
                break
    return found


def importers_of(index: dict, rel: str, mmap: dict[str, str]) -> list[str]:
    return [other for other in index if other != rel and rel in imports_of(index, other, mmap)]


def request_identifiers(request: str) -> list[str]:
    return [w for w in dict.fromkeys(_IDENT.findall(request or "")) if w.casefold() not in _SKIP_TERMS]


def _read(root: Path, rel: str) -> str:
    try:
        return (Path(root) / rel).read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def related_files(root: Path, request: str, explicit: list[str], seeds: list[str] = (),
                  limit: int = 4) -> list[tuple[str, str]]:
    """[(rel, why)] most useful files to read next to the explicit ones, best first."""
    root = Path(root).resolve()
    index = build_index(root)
    if not index:
        return []
    mmap = module_map(index)
    idents = request_identifiers(request)
    folded = {w.casefold() for w in idents}
    scores: Counter[str] = Counter()
    reasons: dict[str, str] = {}

    def bump(rel: str, points: int, why: str):
        if rel in index:
            scores[rel] += points
            reasons.setdefault(rel, why)

    for rel, info in index.items():
        hits = [s for s in info.get("symbols", []) if s.casefold() in folded]
        if hits:
            bump(rel, 3, f"định nghĩa {', '.join(hits[:3])}")
    if not scores and not explicit:
        # A request in plain words ("sửa chỗ gửi email xác nhận"): no identifier to match, rank by meaning instead.
        from ...code_search import search
        try:
            hits = search(root, request, limit=6)
        except Exception:
            swallowed()
            hits = []
        for hit in hits[:3]:
            if not is_test_path(hit.rel):
                bump(hit.rel, 2, f"nội dung liên quan{': ' + hit.symbol if hit.symbol else ''}")
    anchors = list(dict.fromkeys([*explicit, *[r for r in scores], *seeds]))
    for weight, anchor in [(1.0, a) for a in anchors[:6]]:
        if anchor not in index:
            continue
        for importer in importers_of(index, anchor, mmap):
            registry = bool(_REGISTRY_HINT.search(_read(root, importer)))
            bump(importer, int(2 * weight) + (3 if registry else 0),
                 f"{'nơi đăng ký/factory dùng' if registry else 'import'} {anchor}")
        for dependency in imports_of(index, anchor, mmap):
            bump(dependency, 1, f"được {anchor} import")
    for rel in explicit:
        scores.pop(rel, None)
    ranked = sorted(scores.items(), key=lambda item: (-item[1], is_test_path(item[0]), item[0]))
    return [(rel, reasons.get(rel, "")) for rel, score in ranked if score > 0][:limit]


# --------------------------------------------------------------------------- slicing
def focus_terms(request: str, extra: list[str] = ()) -> list[str]:
    words = [w.casefold() for w in [*request_identifiers(request), *extra] if len(w) >= 4]
    return list(dict.fromkeys(words))[:12]


def _header_end(node) -> int:
    """0-based index of the last header line (signature) of a def/class."""
    body = getattr(node, "body", None) or []
    if body:
        first = body[0]
        start = min([first.lineno] + [d.lineno for d in getattr(first, "decorator_list", [])])
        return max(node.lineno - 1, start - 2)
    return (node.end_lineno or node.lineno) - 1


def _start(node) -> int:
    return min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])]) - 1


def _score(name: str, body: str, terms: list[str]) -> int:
    lowered = name.casefold()
    score = 3 if any(t == lowered or t in lowered or lowered in t for t in terms if len(lowered) >= 3) else 0
    if terms:
        text = body.casefold()
        score += min(2, sum(1 for t in terms if t in text))
    return score


def _render(lines: list[str], keep: list[bool]) -> str:
    out: list[str] = []
    i = 0
    while i < len(lines):
        if keep[i]:
            out.append(lines[i])
            i += 1
            continue
        j = i
        while j < len(lines) and not keep[j]:
            j += 1
        indent = lines[i][: len(lines[i]) - len(lines[i].lstrip())] if lines[i].strip() else ""
        out.append(f"{indent}[... bỏ qua dòng {i + 1}-{j} ...]")
        i = j
    return "\n".join(out)


MARKER_COST = 34


class _Keeper:
    """Which lines are shown; tracks the rendered size incrementally (markers included)."""

    def __init__(self, lines: list[str], budget: int):
        self.lines, self.budget = lines, budget
        self.keep = [False] * len(lines)
        self.size = MARKER_COST if lines else 0

    def _starts(self, lo: int, hi: int) -> int:
        keep = self.keep
        return sum(1 for i in range(max(0, lo), min(len(keep), hi + 1))
                   if not keep[i] and (i == 0 or keep[i - 1]))

    def add(self, start: int, end: int) -> bool:
        start, end = max(0, start), min(len(self.lines) - 1, end)
        fresh = [i for i in range(start, end + 1) if not self.keep[i]]
        if not fresh:
            return True
        before = self._starts(start, end + 1)
        for i in fresh:
            self.keep[i] = True
        after = self._starts(start, end + 1)
        size = self.size + sum(len(self.lines[i]) + 1 for i in fresh) + MARKER_COST * (after - before)
        if size > self.budget:
            for i in fresh:
                self.keep[i] = False
            return False
        self.size = size
        return True


def slice_python(text: str, allowed: int, terms: list[str], focus_lines: set[int] = frozenset()) -> str | None:
    """Structure-aware excerpt of a Python file within `allowed` chars (None if it does not parse)."""
    tree = _parse(text)
    if tree is None:
        return None
    lines = text.split("\n")
    bodies: list[tuple[int, int, int, int]] = []    # (score, order, start, end) 0-based inclusive
    headers: list[tuple[int, int]] = []
    preamble: list[tuple[int, int]] = []

    def add_def(node, order):
        start, head_end, end = _start(node), _header_end(node), (node.end_lineno or node.lineno) - 1
        if end - head_end <= 2:          # a marker would cost more than the body itself
            headers.append((start, end))
            return
        headers.append((start, head_end))
        body = "\n".join(lines[head_end + 1:end + 1])
        score = _score(node.name, body, terms)
        if any(start + 1 <= n <= end + 1 for n in focus_lines):
            score += 6
        bodies.append((score, order, head_end + 1, end))

    order = 0
    for node in tree.body:
        order += 1
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            add_def(node, order)
        elif isinstance(node, ast.ClassDef):
            headers.append((_start(node), _header_end(node)))
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    order += 1
                    add_def(child, order)
                else:   # class attributes / dataclass fields: short, and they define the class
                    c_start, c_end = _start(child), (child.end_lineno or child.lineno) - 1
                    preamble.append((c_start, min(c_end, c_start + 12)))
        else:
            s, e = _start(node), (node.end_lineno or node.lineno) - 1
            if isinstance(node, ast.If) and "__main__" in ast.unparse(node.test):
                e = s       # keep only the guard line
            preamble.append((s, min(e, s + 15)))

    keeper = _Keeper(lines, allowed - 80)
    ranked = sorted(bodies, key=lambda b: (-b[0], b[1]))
    for number in sorted(focus_lines):           # repair: lines named in a traceback first
        keeper.add(number - 9, number + 7)
    for start, end in sorted(preamble):
        keeper.add(start, end)
    # Definitions the request names come before the other signatures: they are what will be edited.
    for score, _order, start, end in ranked:
        if score >= 3:
            for h_start, h_end in headers:
                if h_end == start - 1:
                    keeper.add(h_start, h_end)
            keeper.add(start, end)
    for start, end in sorted(headers):
        keeper.add(start, end)
    for *_rank, start, end in ranked:
        keeper.add(start, end)
    if not any(keeper.keep):
        return None
    return _render(lines, keeper.keep)


def slice_text(text: str, allowed: int, terms: list[str], focus_lines: set[int] = frozenset()) -> str:
    """Non-Python fallback: error lines, lines around search terms, the head, then the tail."""
    lines = text.split("\n")
    keeper = _Keeper(lines, allowed - 80)
    for number in sorted(focus_lines):
        keeper.add(number - 9, number + 7)
    keeper.add(0, 19)
    for i, line in enumerate(lines):
        low = line.casefold()
        if any(t in low for t in terms):
            keeper.add(i - 5, i + 5)
    i = len(lines) - 1
    while i > 0 and keeper.add(i, i):
        i -= 1
    return _render(lines, keeper.keep)


# --------------------------------------------------------------------------- after a patch
def unregistered(root: Path, changes: list[dict]) -> list[str]:
    """Notes about new definitions nobody uses while their siblings are registered elsewhere."""
    root = Path(root).resolve()
    texts: dict[str, str] = {}
    for count, path in enumerate(iter_project_files(root, max_files=1500)):
        if count > 1500 or len(texts) >= 600:
            break
        if path.suffix != ".py":
            continue
        rel = path.relative_to(root).as_posix()
        if is_test_path(rel) or is_private_path(rel, root):
            continue
        texts[rel] = _read(root, rel)
    notes: list[str] = []
    index = None
    for change in changes:
        rel = change.get("path", "")
        if not rel.endswith(".py") or is_test_path(rel):
            continue
        others = {r: t for r, t in texts.items() if r != rel}
        added = [s for s in change.get("added_symbols") or [] if not s.startswith("_")]
        siblings = [s for s in change.get("siblings") or [] if not s.startswith("_")][:40]
        if change.get("action") == "create":
            # A new module: compare with sibling modules of the same package.
            folder = rel.rsplit("/", 1)[0] if "/" in rel else ""
            index = index or build_index(root)
            mmap = module_map(index)
            sib_files = [r for r in index if r != rel and (r.rsplit("/", 1)[0] if "/" in r else "") == folder
                         and not r.endswith("__init__.py") and not is_test_path(r)]
            own = {r for r in index if rel in imports_of(index, r, mmap)} - {rel}
            if own:
                continue
            users = sorted({u for s in sib_files for u in importers_of(index, s, mmap)
                            if u not in sib_files and not is_test_path(u)})
            if users and added:
                notes.append(f"{rel} mới tạo chưa được import ở đâu, trong khi các module cùng thư mục được dùng ở "
                             f"{', '.join(users[:3])}.")
            continue
        for symbol in added:
            pattern = re.compile(rf"\b{re.escape(symbol)}\b")
            if any(pattern.search(t) for t in others.values()):
                continue
            sib_users = sorted({r for r, t in others.items()
                                if any(re.search(rf"\b{re.escape(s)}\b", t) for s in siblings)})
            if sib_users:
                notes.append(f"{symbol} ({rel}) chưa được dùng ở đâu, trong khi các định nghĩa cùng file đã được "
                             f"dùng/đăng ký ở {', '.join(sib_users[:3])}.")
    return notes[:4]


def files_in_notes(notes: list[str], root: Path) -> list[str]:
    found: list[str] = []
    for note in notes:
        for token in re.findall(r"[\w./-]+\.py", note):
            if (Path(root) / token).is_file() and token not in found:
                found.append(token)
    return found


_TRACE = re.compile(r"""(?:File\s+["']([^"']+\.py)["'],\s+line\s+(\d+))|(?:^|\s)([\w./\\-]+\.(?:py|html?|[cm]?jsx?|tsx?|vue|svelte|css|go|rs|cs|java|php|rb)):(\d+)""", re.MULTILINE)


def error_locations(root: Path, output: str) -> dict[str, set[int]]:
    """{rel: {line numbers}} for project files mentioned in a traceback / pytest / ruff / tsc / page check output."""
    root = Path(root).resolve()
    found: dict[str, set[int]] = {}
    for match in _TRACE.finditer(output or ""):
        raw, line = (match.group(1), match.group(2)) if match.group(1) else (match.group(3), match.group(4))
        path = Path(raw.replace("\\", "/"))
        try:
            rel = (path.resolve().relative_to(root) if path.is_absolute() else path).as_posix()
        except (ValueError, OSError):
            continue
        if (root / rel).is_file():
            found.setdefault(rel, set()).add(int(line))
    return found


# --------------------------------------------------------------------------- learned recipes
def _ascii(text: str) -> str:
    plain = "".join(ch for ch in unicodedata.normalize("NFD", text or "") if unicodedata.category(ch) != "Mn")
    return plain.replace("đ", "d").replace("Đ", "D").casefold()


_SLUG_SKIP = {_ascii(w) for w in _SKIP_TERMS} | {"them", "sua", "vao", "voi", "cua", "cho", "trong", "file", "giup",
                                                  "hay", "nay", "mot", "cac", "nhung", "duoc", "khi", "add", "the"}


def _slug(text: str) -> str:
    words = [w for w in re.findall(r"[a-z0-9]+", _ascii(text)) if len(w) >= 3 and w not in _SLUG_SKIP]
    return "-".join(words[:6]) or "recipe"


def recipes_dir(root: Path) -> Path:
    return Path(root) / ".hub" / "skills"


def save_recipe(root: Path, request: str, kind: str, files: list[str], checks: list[str],
                rounds: list[dict], registration: list[str]) -> Path | None:
    """Write what worked as a skill the next similar request can reuse (Python-written, 0 LLM calls)."""
    if not files:
        return None
    slug = "code-" + _slug(request)
    path = recipes_dir(root) / slug / "SKILL.md"
    one_line = " ".join(request.split())[:160].replace("\n", " ")
    body = [
        "---", f"name: {slug}", f"description: {one_line}", "kind: code-recipe",
        f"files: {', '.join(files[:8])}", "---", f"# Công thức đã làm thành công: {one_line}", "",
        f"- Loại yêu cầu: {kind or 'modify'}", f"- File đã tạo/sửa: {', '.join(files[:8])}",
    ]
    if registration:
        body.append(f"- Nơi cần đăng ký/cấu hình thêm: {', '.join(registration[:4])}")
    for entry in rounds[:4]:
        body.append(f"- Vòng {entry.get('round')}: {str(entry.get('summary', ''))[:200]} ({', '.join(entry.get('files', []))})")
    if checks:
        body.append(f"- Kiểm tra đã chạy: {'; '.join(checks[:3])}")
    body += ["", "Agent tự ghi file này sau một lần /code thành công; bạn có thể sửa hoặc xoá."]
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(body) + "\n", encoding="utf-8")
    except OSError:
        return None
    return path


def find_recipes(root: Path, request: str, limit: int = 2) -> list[dict]:
    """Recipes whose description shares at least two words with the request."""
    base = recipes_dir(root)
    if not base.is_dir():
        return []
    wanted = set(_slug(request).split("-"))
    found: list[tuple[int, dict]] = []
    for file in base.glob("*/SKILL.md"):
        try:
            text = file.read_text(encoding="utf-8")
        except OSError:
            continue
        if "kind: code-recipe" not in text:
            continue
        desc = re.search(r"(?m)^description:\s*(.+)$", text)
        files = re.search(r"(?m)^files:\s*(.+)$", text)
        words = set(_slug(desc.group(1) if desc else "").split("-"))
        score = len(wanted & words)
        if score >= 2:
            found.append((score, {"name": file.parent.name, "text": text[:700],
                                  "files": [f.strip() for f in (files.group(1) if files else "").split(",") if f.strip()]}))
    return [item for _, item in sorted(found, key=lambda x: -x[0])[:limit]]
