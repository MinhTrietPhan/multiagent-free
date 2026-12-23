"""/review: review the uncommitted changes of a project with one Gemini request.

Python collects ``git diff HEAD`` plus untracked files, drops secret/private/binary files, keeps the
most-changed files within ``HUB_REVIEW_MAX_CHARS`` and sends that diff with the ``code-review``
skill. The gateway still redacts anything secret-looking inside the diff before it leaves.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from . import draft
from .agents.code.security import PathDenied, check_read, in_workspace
from .agents.code.tools import _git
from .model_router import get_llm
from .privacy import is_private_path, is_secret_path
from .progress import report
from .project_files import is_ignored_path
from .skills import SkillRegistry

DEFAULT_MAX_CHARS = 20000
MAX_UNTRACKED_BYTES = 200_000

BUILTIN_CHECKLIST = """# Code review checklist
1. Correctness bugs and broken behaviour first, then security (input validation, paths, secrets), data loss and compatibility.
2. Error handling, resource cleanup, concurrency.
3. Are the changed behaviours covered by tests? Missing edge cases?
4. Report findings by severity with file and line; never invent findings."""


class ReviewError(RuntimeError):
    pass


def _max_chars() -> int:
    try:
        return max(2000, min(100_000, int(os.getenv("HUB_REVIEW_MAX_CHARS", str(DEFAULT_MAX_CHARS)))))
    except ValueError:
        return DEFAULT_MAX_CHARS


def resolve_root(arg: str, active: str | Path | None) -> Path:
    raw = (arg or "").strip().strip('"').strip("'")
    if raw:
        root = Path(raw).expanduser()
        if not root.is_dir():
            raise ReviewError(f"Không tìm thấy thư mục: {raw}")
    elif active and Path(active).is_dir():
        root = Path(active)
    else:
        raise ReviewError("Chưa có project đang chọn. Dùng /review <đường dẫn project>, "
                          "hoặc hỏi /qa hay /code một câu để chọn project trước.")
    root = root.resolve()
    if not in_workspace(root):
        from .workspace import confirm
        raise ReviewError(confirm(root)[1])
    return root


def _skill_text() -> str:
    roots = [Path.cwd() / "skills", Path.home() / ".agent-hub" / "skills", Path(__file__).resolve().parents[2] / "skills"]
    skill = next((s for s in SkillRegistry(roots).load_all() if s.name == "code-review"), None)
    return skill.content if skill else BUILTIN_CHECKLIST


def _skip_reason(root: Path, rel: str) -> str:
    if is_secret_path(rel):
        return "bí mật"
    if is_private_path(rel, root):
        return "riêng tư (.hubignore)"
    if is_ignored_path(rel, root):
        return "bị bỏ qua (.agentignore)"
    return ""


def _untracked_diff(root: Path, rel: str) -> tuple[str, str]:
    try:
        path = check_read(root, rel)
    except PathDenied as exc:
        return "", f"không đọc được ({exc})"
    try:
        data = path.read_bytes()
    except OSError as exc:
        return "", f"không đọc được ({exc})"
    if len(data) > MAX_UNTRACKED_BYTES:
        return "", "file mới quá lớn"
    if b"\x00" in data[:4096]:
        return "", "nhị phân"
    lines = data.decode("utf-8", "replace").splitlines()
    body = "\n".join("+" + line for line in lines)
    return f"diff --git a/{rel} b/{rel}\nnew file (chưa theo dõi)\n--- /dev/null\n+++ b/{rel}\n@@ -0,0 +1,{len(lines)} @@\n{body}\n", ""


def collect_diff(root: Path, max_chars: int | None = None) -> tuple[str, list[str], list[str], tuple[int, int]]:
    """(diff text, files included, "file: reason" skipped, (+lines, -lines))."""
    root = Path(root).resolve()
    if (_git(root, ["rev-parse", "--is-inside-work-tree"]) or "").strip() != "true":
        raise ReviewError(f"{root} không phải git repository: /review cần git để biết phần nào đã thay đổi.")
    budget = max_chars or _max_chars()
    has_head = _git(root, ["rev-parse", "--verify", "HEAD"]) is not None
    base = ["diff", "HEAD"] if has_head else ["diff", "--cached"]
    tracked = [l.strip() for l in (_git(root, [*base, "--name-only", "--relative"]) or "").splitlines() if l.strip()]
    untracked = [l.strip() for l in (_git(root, ["ls-files", "--others", "--exclude-standard"]) or "").splitlines()
                 if l.strip()]

    pieces: list[tuple[int, str, str]] = []
    skipped: list[str] = []
    for rel in dict.fromkeys(tracked + untracked):
        reason = _skip_reason(root, rel)
        if reason:
            skipped.append(f"{rel}: {reason}")
            continue
        if rel in tracked:
            text = _git(root, [*base, "--unified=3", "--relative", "--", rel]) or ""
            if re.search(r"^Binary files ", text, re.M):
                skipped.append(f"{rel}: nhị phân")
                continue
        else:
            text, reason = _untracked_diff(root, rel)
            if reason:
                skipped.append(f"{rel}: {reason}")
                continue
        if not text.strip():
            continue
        changed = sum(1 for line in text.splitlines()
                      if line[:1] in "+-" and not line.startswith(("+++", "---")))
        pieces.append((changed, rel, text))

    pieces.sort(key=lambda item: -item[0])
    # Most-changed files first, but no single file may eat the whole budget: a huge new file is
    # cut so the smaller (often riskier) edits next to it still get reviewed.
    per_file = budget if len(pieces) == 1 else max(budget // 3, 4000)
    chosen: list[str] = []
    parts: list[str] = []
    used = 0
    for _, rel, text in pieces:
        label = rel
        if len(text) > per_file:
            text = text[:per_file].rsplit("\n", 1)[0] + "\n… (cắt bớt phần còn lại của file này)\n"
            label = rel + " (cắt bớt)"
        if used + len(text) > budget:
            skipped.append(f"{rel}: vượt HUB_REVIEW_MAX_CHARS")
            continue
        parts.append(text)
        chosen.append(label)
        used += len(text)
    diff = "\n".join(parts)
    added = sum(1 for line in diff.splitlines() if line.startswith("+") and not line.startswith("+++"))
    removed = sum(1 for line in diff.splitlines() if line.startswith("-") and not line.startswith("---"))
    return diff, chosen, skipped, (added, removed)


def build_review_prompt(diff: str, skill: str) -> str:
    return (
        skill.strip() + "\n\n"
        "Bạn đang review các thay đổi CHƯA COMMIT của một project (đường dẫn tương đối). "
        "Chỉ nhận xét về phần diff bên dưới, không bịa vấn đề.\n"
        "Trả lời tiếng Việt, đúng mẫu:\n"
        "## Kết luận\n1-2 câu: có nên commit chưa.\n"
        "## Vấn đề\nMỗi dòng: `[nghiêm trọng|nên sửa|nhỏ] file:dòng` — vấn đề — cách sửa. Tối đa 10 dòng, "
        "nghiêm trọng trước. Ghi \"Không thấy vấn đề\" nếu đúng như vậy.\n"
        "## Thiếu test\nCác hành vi mới chưa có test (nếu có).\n\n"
        "<diff>\n" + diff + "\n</diff>"
    )


def run_pr(arg: str, active, llm_factory, runner=None) -> str | None:
    """`/review pr 12 [gửi]`; None when the argument is not about a pull request."""
    from . import pr_review
    try:
        parsed = pr_review.parse_args(arg)
    except pr_review.PRError as exc:
        return str(exc)
    if parsed is None:
        return None
    number, action = parsed
    try:
        root = resolve_root("", active)
    except ReviewError as exc:
        return str(exc)
    runner = runner or pr_review.ops.run
    try:
        if action == "post":
            return pr_review.post_review(number, root, runner)
        if action == "fix":
            return (f"Để sửa theo góp ý: chuyển sang nhánh của PR (`gh pr checkout {number}`), rồi gõ "
                    f"`/code sửa theo review PR #{number}`.")
        return pr_review.review_pr(number, root, llm_factory, _skill_text(), runner, _max_chars())
    except pr_review.PRError as exc:
        return str(exc)
    except Exception as exc:
        return f"Review PR thất bại: {type(exc).__name__}: {exc}"


def run_review(arg: str = "", active: str | Path | None = None, llm_factory=get_llm, runner=None) -> str:
    pr = run_pr(arg, active, llm_factory, runner)
    if pr is not None:
        return pr
    try:
        root = resolve_root(arg, active)
        report("Thu thập git diff…")
        diff, files, skipped, (added, removed) = collect_diff(root)
    except ReviewError as exc:
        return str(exc)
    if not files:
        note = ("\nBỏ qua: " + "; ".join(skipped)) if skipped else ""
        return f"Không có thay đổi nào chưa commit để review trong {root}.{note}"
    report(f"Review {len(files)} file…")
    try:
        with draft.showing():
            response = llm_factory("review").invoke(build_review_prompt(diff, _skill_text()))
    except Exception as exc:
        return f"Review thất bại: {type(exc).__name__}: {exc}"
    content = getattr(response, "content", response)
    if isinstance(content, list):
        content = "\n".join(b if isinstance(b, str) else b.get("text", "") for b in content)
    from . import review_store
    review_store.save(root, "local", f"review thay đổi chưa commit ở {root.name}", str(content).strip())
    lines = [f"## 🔍 Review · {root.name} · {len(files)} file · +{added}/−{removed}", "", str(content).strip(), "",
             "---", f"`Đã xem: {', '.join(files)}`", "Sửa theo góp ý: `/code sửa theo review`"]
    if skipped:
        lines.append(f"`Bỏ qua: {'; '.join(skipped)}`")
    return "\n".join(lines)
