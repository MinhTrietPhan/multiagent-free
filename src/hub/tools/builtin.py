"""Safe built-in tools shared by agents."""
from pathlib import Path
from ..privacy import is_private_path
from ..project_files import iter_project_files
import os
from .registry import ToolSpec, get_tool_registry

BINARY_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".mp4", ".mp3", ".wav", ".zip", ".7z", ".pdf", ".pt",
                   ".pth", ".onnx", ".sqlite", ".db"}


def _literal_hits(root: Path, phrase: str, limit: int) -> list[str]:
    """Lines that contain the whole phrase (an error message, a string literal, an exact identifier)."""
    hits = []
    max_file_bytes = int(os.getenv("HUB_SEARCH_MAX_FILE_BYTES", "1000000"))
    max_scan_files = int(os.getenv("HUB_SEARCH_MAX_FILES", "12000"))
    for path in iter_project_files(root, max_files=max_scan_files):
        try:
            # Matching lines are sent to the LLM: never search secret/private files.
            if is_private_path(path.relative_to(root).as_posix(), root):
                continue
            if path.suffix.lower() in BINARY_SUFFIXES or path.stat().st_size > max_file_bytes:
                continue
            for number, line in enumerate(path.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                if phrase in line.lower():
                    hits.append(f"{path.relative_to(root).as_posix()}:L{number}: {line.strip()[:300]}")
                    if len(hits) >= limit:
                        return hits
        except (OSError, UnicodeError):
            continue
    return hits


def search_project(project_root: str, query: str, max_results: int = 20) -> str:
    """Exact matches of the whole phrase first, then the code ranked by meaning (see hub.code_search)."""
    from ..code_search import render_hits, search
    root = Path(project_root).resolve()
    phrase = query.lower().strip().strip("\"'`")
    if not phrase:
        return "Query rỗng."
    literal = _literal_hits(root, phrase, max(3, max_results // 2)) if len(phrase) >= 3 else []
    hits = search(root, query, limit=max(3, min(12, max_results // 2)))
    seen = {line.split(": ", 1)[0] for line in literal}
    ranked = [h for h in hits if not any(s.startswith(f"{h.rel}:L") and h.start <= int(s.rsplit("L", 1)[1]) <= h.end
                                         for s in seen)]
    parts = []
    if literal:
        parts += ["Khớp nguyên văn:", *literal]
    if ranked:
        parts += ["", "Liên quan theo nghĩa:" if literal else "Liên quan nhất:", render_hits(ranked)]
    return "\n".join(parts).strip() if parts else "Không tìm thấy kết quả."


def _read_file_tool(**kwargs):
    from ..agents.qa.tools import read_file_content
    return read_file_content(**kwargs)


def _read_function_tool(project_root: str, rel_path: str, function_name: str):
    from ..agents.qa.tools import read_function
    return read_function(project_root, rel_path, function_name)


def register_builtin_tools():
    registry = get_tool_registry()
    specs = [
        ToolSpec("read_file", "Đọc file nằm trong project root, có kiểm tra path traversal.", _read_file_tool),
        ToolSpec("read_function", "Trích xuất function/class từ file trong project root.", _read_function_tool),
        ToolSpec("search_project", "Tìm trong code dự án: khớp nguyên văn trước, rồi các đoạn code liên quan theo nghĩa (hiểu cả tiếng Việt).", search_project),
    ]
    for spec in specs:
        try:
            registry.register(spec)
        except ValueError:
            pass
    return registry
