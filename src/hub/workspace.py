"""Folders the agents may work in, without typing HUB_WORKSPACE_ROOTS by hand.

* A request that names a folder outside the workspaces gets ONE question ("Cho phép … ? y/n"); `y` remembers the
  folder for good (CLI, Telegram, VS Code and MCP share the list in ``<data dir>``).
* Folders opened in VS Code are remembered automatically (``remember_folders`` at server start).
* ``/allow`` lists, adds or removes remembered folders.

Too-broad folders are never accepted: a drive root, the home folder itself, the system and program folders.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from .agents.qa.project import _registry_path, add_workspace_root, registered_roots, workspace_roots

QUESTION_PREFIX = "🔐 Cho phép Agent Hub làm việc trong thư mục"
_YES = {"y", "yes", "có", "co", "ok", "đồng ý", "dong y", "cho phép", "cho phep", "1"}


def too_broad(path: Path) -> str:
    """A reason when the folder must never become a workspace, else ''."""
    resolved = Path(path).resolve()
    if resolved.parent == resolved:
        return "là gốc ổ đĩa"
    home = Path.home().resolve()
    if resolved == home or resolved in home.parents:
        return "là thư mục người dùng hoặc cao hơn"
    system = [os.getenv(name, "") for name in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData")]
    system += ["/bin", "/boot", "/dev", "/etc", "/lib", "/proc", "/sbin", "/sys", "/usr", "/var", "/System",
               "/Library", "/Applications"]
    for folder in filter(None, system):
        base = Path(folder)
        try:
            resolved.relative_to(base.resolve())
            return "là thư mục hệ thống"
        except (ValueError, OSError):
            continue
    if resolved.name.casefold() in {".ssh", ".aws", ".gnupg", ".kube", "appdata"}:
        return "là thư mục chứa dữ liệu riêng tư"
    return ""


def allowed(path: str | Path) -> bool:
    from .agents.code.security import in_workspace
    return in_workspace(Path(path))


def question(path: Path) -> str:
    return (f"{QUESTION_PREFIX} `{path}`?\n"
            "Agent sẽ được đọc và (khi bạn duyệt) sửa file trong thư mục này. Hub nhớ lựa chọn, lần sau không hỏi lại.\n"
            "y = cho phép · n = không")


def confirm(path: str | Path, ask=None) -> tuple[bool, str]:
    """(allowed, message). Already allowed -> (True, ''). Otherwise ask once (``ask`` = LangGraph interrupt)."""
    root = Path(path).resolve()
    if allowed(root):
        return True, ""
    reason = too_broad(root)
    if reason:
        return False, f"Không cho phép `{root}` làm workspace: thư mục này {reason}. Hãy chọn thư mục của một dự án cụ thể."
    if ask is None:
        return False, (f"`{root}` chưa được cho phép. Gõ `/allow {root}` để cho phép (hub sẽ nhớ), "
                       "hoặc nhắc tới thư mục này trong /code, /qa, /git, /run để được hỏi.")
    answer = str(ask(question(root))).strip().strip(".!").casefold()
    if answer in _YES:
        add_workspace_root(root)
        return True, f"Đã cho phép và ghi nhớ `{root}`."
    return False, f"Không làm việc trong `{root}` (bạn chưa cho phép)."


def remember_folders(paths) -> list[str]:
    """Remember folders opened in VS Code (skips missing and too-broad ones). Returns what was added."""
    added = []
    for raw in paths:
        try:
            path = Path(str(raw).strip().strip('"')).expanduser()
            if not str(raw).strip() or not path.is_dir() or too_broad(path):
                continue
            resolved = path.resolve()
        except OSError:
            continue
        if not any(r.casefold() == str(resolved).casefold() for r in registered_roots()):
            add_workspace_root(resolved)
            added.append(str(resolved))
    return added


def forget(path_or_number: str) -> str:
    import json
    roots = registered_roots()
    value = path_or_number.strip().strip('"')
    target = ""
    if value.isdigit() and 1 <= int(value) <= len(roots):
        target = roots[int(value) - 1]
    else:
        try:
            wanted = str(Path(value).expanduser().resolve()).casefold()
        except OSError:
            wanted = value.casefold()
        target = next((r for r in roots if r.casefold() == wanted), "")
    if not target:
        return f"`{value}` không có trong danh sách thư mục đã cho phép."
    remaining = [r for r in roots if r != target]
    _registry_path().write_text(json.dumps({"roots": remaining}, ensure_ascii=False, indent=2), encoding="utf-8")
    from .agents.qa import project
    project._SCANS.clear()
    return f"Đã bỏ `{target}` khỏi danh sách (file trong đó không bị đụng tới)."


def allow_command(arg: str = "") -> str:
    """/allow · /allow <thư mục> · /allow bỏ <số|thư mục>"""
    value = " ".join((arg or "").split()).strip()
    removing = re.match(r"^(?:bỏ|bo|xoá|xóa|xoa|remove|rm|del)\s+(.+)$", value, re.IGNORECASE)
    if removing:
        return forget(removing.group(1))
    if value:
        path = Path(value.strip('"')).expanduser()
        if not path.is_dir():
            return f"Không thấy thư mục `{value}`."
        root = path.resolve()
        if allowed(root):
            return f"`{root}` đã được phép rồi."
        reason = too_broad(root)
        if reason:
            return f"Không cho phép `{root}`: thư mục này {reason}."
        add_workspace_root(root)
        return f"Đã cho phép và ghi nhớ `{root}`."
    remembered = registered_roots()
    configured = [str(p) for p in workspace_roots() if str(p) not in remembered]
    lines = ["**Thư mục agent được làm việc**"]
    if configured:
        lines += ["", "Khai báo sẵn (HUB_WORKSPACE_ROOTS, hoặc folder hiện tại):", *[f"- {p}" for p in configured]]
    lines += ["", "Đã cho phép (hub tự nhớ):"]
    lines += [f"{i}. {p}" for i, p in enumerate(remembered, 1)] or ["(chưa có)"]
    lines += ["", "Thêm: nhắc tới thư mục trong yêu cầu (hub hỏi một lần), hoặc `/allow <thư mục>` · "
                  "Bỏ: `/allow bỏ <số>`"]
    return "\n".join(lines)
