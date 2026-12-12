"""Where is this name defined, and who uses it? For Python, JS/TS, Go, Rust, C#, Java… (0 requests).

* `refs` (a tool of the Code Agent loop): definitions first, then every use, grouped by file. Before renaming or
  changing a function the model sees all its callers instead of guessing from the files it happened to read.
* `top_symbols_any`: top-level definitions of a file in any of these languages, so the review after a patch can tell
  which names it removed.
* `stale_references_any`: a removed/renamed top-level name that other files still use (JS/TS imports, Go package
  members, Rust `use`, C#/Java class names). Python keeps its precise AST check in tools.stale_references.
"""
from __future__ import annotations

import re
from pathlib import Path

from ...project_files import iter_project_files
from .security import is_private_path

MAX_FILES = 3000
MAX_BYTES = 400_000
MAX_LINES = 60

JS_EXTS = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".vue", ".svelte")
CODE_EXTS = (".py", *JS_EXTS, ".go", ".rs", ".cs", ".java", ".kt", ".swift", ".rb", ".php", ".c", ".h", ".cpp", ".hpp",
             ".dart", ".lua", ".scala")

_DEF_PATTERNS = {
    "py": [r"^\s*(?:async\s+)?def\s+(\w+)", r"^\s*class\s+(\w+)", r"^([A-Za-z_]\w*)\s*(?::[^=]+)?=(?!=)"],
    "js": [r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*(\w+)",
           r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+(\w+)",
           r"^\s*(?:export\s+)?(?:const|let|var)\s+(\w+)\s*[=:]",
           r"^\s*(?:export\s+)?(?:interface|type|enum)\s+(\w+)"],
    "go": [r"^func\s+(?:\([^)]*\)\s*)?(\w+)", r"^type\s+(\w+)", r"^(?:var|const)\s+(\w+)"],
    "rs": [r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?fn\s+(\w+)",
           r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum|trait|type|mod|const|static)\s+(\w+)"],
    "cs": [r"^\s*(?:(?:public|private|protected|internal|static|abstract|sealed|partial|readonly)\s+)*"
           r"(?:class|interface|enum|record|struct)\s+(\w+)",
           r"^\s*(?:(?:public|private|protected|internal|static|virtual|override|async|abstract)\s+)+"
           r"[\w<>\[\],.? ]+\s+(\w+)\s*\("],
}
_DEF_PATTERNS["java"] = _DEF_PATTERNS["kt"] = _DEF_PATTERNS["cs"]
_COMPILED = {lang: [re.compile(p) for p in pats] for lang, pats in _DEF_PATTERNS.items()}
_COMMENT = re.compile(r"^\s*(?:#|//|/\*|\*|--)")


def language(rel: str) -> str:
    rel = rel.lower()
    if rel.endswith(".py"):
        return "py"
    if rel.endswith(JS_EXTS):
        return "js"
    for ext, lang in ((".go", "go"), (".rs", "rs"), (".cs", "cs"), (".java", "java"), (".kt", "kt")):
        if rel.endswith(ext):
            return lang
    return ""


def top_symbols_any(rel: str, text: str | None) -> list[str]:
    """Top-level definitions (no indentation for Python/Go; exported or top-level for the others)."""
    lang = language(rel)
    if not lang or not text:
        return []
    if lang == "py":
        from .explore import top_symbols
        return top_symbols(text)
    names: list[str] = []
    for line in text.split("\n"):
        if lang in {"go", "js", "rs"} and line[:1].isspace():
            continue                      # nested: methods inside a class/impl are not top-level
        for rx in _COMPILED.get(lang, []):
            m = rx.match(line)
            if m and m.group(1) not in names and m.group(1) not in {"main", "init", "new", "default"}:
                names.append(m.group(1))
                break
    return names


def is_definition(rel: str, line: str, name: str) -> bool:
    lang = language(rel)
    for rx in _COMPILED.get(lang, []):
        m = rx.match(line)
        if m and m.group(1) == name:
            return True
    return False


def _files(root: Path, scope: str = ""):
    scope = scope.strip("/").replace("\\", "/")
    for path in iter_project_files(root, max_files=MAX_FILES):
        if path.suffix.lower() not in CODE_EXTS:
            continue
        rel = path.relative_to(root).as_posix()
        if scope and not (rel == scope or rel.startswith(scope + "/")):
            continue
        if is_private_path(rel, root):
            continue
        try:
            if path.stat().st_size > MAX_BYTES:
                continue
            yield rel, path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue


def find_refs(root: Path, name: str, scope: str = "") -> str:
    """Definitions, then uses, of `name` (a whole word; `obj.method` searches `method`)."""
    name = (name or "").strip().split(".")[-1].strip("()")
    if not re.fullmatch(r"[A-Za-z_$][\w$]*", name or ""):
        raise ValueError("refs cần MỘT tên hàm/class/biến, vd `pattern=update_score`")
    word = re.compile(rf"(?<![\w$]){re.escape(name)}(?![\w$])")
    defs, uses, files, extra = [], [], set(), 0
    for rel, text in _files(Path(root).resolve(), scope):
        if name not in text:
            continue
        for number, line in enumerate(text.split("\n"), 1):
            if not word.search(line) or _COMMENT.match(line):
                continue
            entry = f"{rel}:{number}: {line.strip()[:160]}"
            if is_definition(rel, line, name):
                defs.append(entry)
            elif len(uses) < MAX_LINES:
                uses.append(entry)
                files.add(rel)
            else:
                extra += 1
    if not defs and not uses:
        return f"(không thấy `{name}` trong code của dự án)"
    lines = [f"Định nghĩa `{name}`:", *(defs or ["(không thấy định nghĩa: có thể từ thư viện ngoài)"]),
             f"Nơi dùng ({len(uses) + extra} chỗ trong {len(files)}+ file):", *(uses or ["(không có)"])]
    if extra:
        lines.append(f"(+{extra} chỗ khác: thu hẹp bằng path)")
    return "\n".join(lines)


def _imports_module(user_rel: str, text: str, owner_rel: str) -> bool:
    """Does `user_rel` import the module `owner_rel` (JS/TS relative import, Rust `use`, same Go package)?"""
    owner = Path(owner_rel)
    lang = language(owner_rel)
    if lang == "js":
        stem = re.escape(owner.stem if owner.stem != "index" else owner.parent.name)
        return bool(re.search(rf"""(?:from|require\(|import\()\s*['"][^'"]*\b{stem}(?:\.\w+)?['"]""", text))
    if lang == "go":
        return Path(user_rel).parent == owner.parent or f'/{owner.parent.name}"' in text
    if lang == "rs":
        return f"{owner.stem}::" in text or "use crate::" in text or "use super::" in text
    return True          # C#/Java/Kotlin: classes are visible by namespace; the name itself is the evidence


def stale_references_any(root: Path, changes: list[dict], limit: int = 20) -> dict | None:
    """A failed check (like tools.stale_references) for removed names of non-Python files still used elsewhere."""
    root = Path(root).resolve()
    targets = []
    for change in changes:
        rel = change.get("path") or ""
        lang = language(rel)
        if not lang or lang == "py":
            continue
        for name in change.get("removed_symbols") or []:
            if len(name) >= 3:
                targets.append((rel, name, re.compile(rf"(?<![\w$]){re.escape(name)}(?![\w$])")))
    if not targets:
        return None
    hits: list[str] = []
    for rel, text in _files(root):
        for owner, name, rx in targets:
            if rel == owner or language(rel) != language(owner) and not (language(owner) == "js" and language(rel) == "js"):
                continue
            if name not in text or not _imports_module(rel, text, owner):
                continue
            for number, line in enumerate(text.split("\n"), 1):
                if rx.search(line) and not _COMMENT.match(line) and not is_definition(rel, line, name):
                    hits.append(f"{rel}:{number}: `{name}` đã bị xoá/đổi tên trong {owner} nhưng vẫn được dùng: "
                                f"{line.strip()[:120]}")
                    break
        if len(hits) >= limit:
            break
    if not hits:
        return None
    return {"cmd": "kiểm tra tên bị xoá/đổi tên", "ok": False, "skipped": False, "output": "\n".join(hits[:limit])}
