"""Git operations behind /git: Python builds a plan, the user sees every command, nothing runs before a yes.

Read-only (answered at once, 0 LLM requests): status, diff, log, branch list.
Write (shown first, run only after "y"):
* branch <name>   create and switch (or switch to an existing branch)
* commit [msg]    stage every change except secret/private files, commit; Gemini writes the message
                  when none is given (1 request, the diff goes through the LLM gateway like /review)
* commit push     the same, then push
* push            push the current branch (``-u <remote> <branch>`` the first time); never --force
* pr [title]      push if needed, then ``gh pr create`` against the default branch; Gemini writes the
                  title/body when no title is given (1 request)
* merge [branch]  merge <branch> into the current one (``--no-edit``, never squash/rebase/force); with no name on a
                  ``hub/…`` branch of /code plan: switch to the default branch and merge the hub branch into it

Never: force push, reset, rebase, deleting branches, committing secret files, writing attribution lines.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ...privacy import is_private_path, is_secret_path

GIT_TIMEOUT = 30
NETWORK_TIMEOUT = 180
DIFF_CHARS = 12_000
STATUS_FILES = 30
BRANCH_NAME = re.compile(r"^(?!-)(?!.*\.\.)(?!.*//)(?!.*@\{)[\w./+-]{1,100}(?<![./])$")
PROTECTED = {"main", "master", "develop", "trunk"}
_QUOTED = re.compile(r"[\"“'`](.+?)[\"”'`]")
_FILLER = re.compile(r"\b(?:giúp|dùm|hộ|đi|nhé|nha|nhá|luôn|tất cả|hết|thay đổi|các file|cho tôi|cho mình|rồi|và|"
                     r"push|giùm|lại|này|với|please|all|changes|everything|and|then)\b", re.IGNORECASE)
_BRANCH_FILLER = {"mới", "moi", "tên", "ten", "là", "la", "new", "named", "called", "a", "the", "sang", "qua", "to"}
_ATTRIBUTION = re.compile(r"(?im)^\s*(?:co-authored-by:.*|.*generated with .*|🤖.*)$")


@dataclass
class Step:
    program: str                     # git | gh
    args: list[str]
    label: str                       # what the user reads
    input: str = ""
    timeout: int = GIT_TIMEOUT


@dataclass
class Plan:
    action: str
    root: str = ""
    reply: str = ""                  # read-only answer, or why nothing can be done (no steps)
    header: list[str] = field(default_factory=list)
    steps: list[dict] = field(default_factory=list)
    shown: dict = field(default_factory=dict)      # what the page said {"branch", "paths"}: checked again before a commit runs

    def as_dict(self) -> dict:
        return asdict(self)


# --------------------------------------------------------------------------- running
def run(program: str, args: list[str], root: str | Path, input: str = "", timeout: int = GIT_TIMEOUT) -> tuple[int, str]:
    """(exit code, stdout+stderr). Never raises; credentials come from the user's own git/gh setup."""
    exe = shutil.which(program)
    if not exe:
        return 127, f"máy chưa cài {program}"
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GH_PROMPT_DISABLED": "1", "GIT_PAGER": "cat", "PAGER": "cat",
           "GH_NO_UPDATE_NOTIFIER": "1", "NO_COLOR": "1"}
    argv = [exe, "-C", str(root), *args] if program == "git" else [exe, *args]
    try:
        done = subprocess.run(argv, cwd=str(root), input=input or None, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout, env=env,
                              stdin=None if input else subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return 124, f"quá thời gian {timeout}s"
    except OSError as exc:
        return 126, str(exc)
    out, err = done.stdout or "", done.stderr or ""
    # Success: stdout only (warnings such as CRLF notices go to stderr and must not reach a parser), or stderr
    # when that is all there is (`git push` reports there). Failure: both. Leading spaces matter (porcelain).
    text = (out if out.strip() else err) if done.returncode == 0 else out + err
    return done.returncode, text.rstrip()


def _out(runner, args: list[str], root, program: str = "git") -> str | None:
    code, text = runner(program, args, root)
    return text if code == 0 else None


# --------------------------------------------------------------------------- parsing the request
def _message(rest: str) -> str:
    """A commit message / PR title the user actually wrote: quoted, after -m, or a plain phrase."""
    quoted = _QUOTED.search(rest)
    if quoted:
        return quoted.group(1).strip()
    flag = re.search(r"(?:^|\s)(?:-m|message:|msg:|title:)\s*(.+)$", rest, re.IGNORECASE)
    if flag:
        return flag.group(1).strip()
    words = rest.split()
    if len(words) >= 2 and not _FILLER.search(rest):
        return rest.strip()
    return ""


def _branch_name(rest: str) -> str:
    for token in rest.replace(",", " ").split():
        token = token.strip("\"'`“”")
        if token.casefold() in _BRANCH_FILLER or _FILLER.fullmatch(token):
            continue
        return token if BRANCH_NAME.match(token) else ""
    return ""


def parse_request(text: str) -> tuple[str, str]:
    """(action, argument). Actions: status, diff, log, branch, commit, commit_push, push, pr, merge."""
    value = " ".join(str(text or "").split())
    value = re.sub(r"^/?git\b\s*", "", value, flags=re.IGNORECASE)
    low = value.casefold()
    head, _, rest = value.partition(" ")
    head = head.casefold()
    if head in {"", "status", "st", "trạng", "trạng thái"}:
        return "status", ""
    if head == "diff":
        return "diff", rest.strip()
    if head == "log":
        return "log", ""
    if head in {"branch", "nhánh", "checkout", "switch"}:
        return "branch", _branch_name(rest)
    if head == "commit":
        push = re.search(r"\bpush\b", rest, re.IGNORECASE)
        return ("commit_push" if push else "commit"), _message(re.sub(r"\s*\b(?:và|rồi|then|and|\+)?\s*push\b.*$", "",
                                                                     rest, flags=re.IGNORECASE) if push else rest)
    if head == "push":
        return "push", ""
    if head in {"pr", "pull-request", "pullrequest"}:
        return "pr", _message(rest)
    if head in {"merge", "gộp"}:
        return "merge", _branch_name(rest)
    # natural language ("tạo nhánh feature/x", "commit và push giúp tôi", "mở PR")
    if re.search(r"\b(?:pull request|pr)\b", low):
        title = _QUOTED.search(value)
        return "pr", title.group(1).strip() if title else ""
    if re.search(r"\bcommit\b", low):
        quoted = _QUOTED.search(value)
        return ("commit_push" if re.search(r"\bpush\b", low) else "commit"), quoted.group(1).strip() if quoted else ""
    if re.search(r"\bpush\b", low):
        return "push", ""
    match = re.search(r"\b(?:nhánh|branch)\b(.*)$", value, re.IGNORECASE)
    if match:
        return "branch", _branch_name(match.group(1))
    if re.search(r"\bdiff\b|thay đổi", low):
        return "diff", ""
    if re.search(r"\blog\b|lịch sử commit", low):
        return "log", ""
    return "status", ""


# --------------------------------------------------------------------------- repository facts
@dataclass
class Repo:
    root: Path
    branch: str
    upstream: str
    remotes: list[str]
    ahead: int
    behind: int
    has_head: bool


def repo_info(root: Path, runner=run) -> Repo | None:
    if (_out(runner, ["rev-parse", "--is-inside-work-tree"], root) or "").strip() != "true":
        return None
    has_head = _out(runner, ["rev-parse", "--verify", "-q", "HEAD"], root) is not None
    branch = (_out(runner, ["symbolic-ref", "--short", "-q", "HEAD"], root) or "").strip()
    upstream = (_out(runner, ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"], root) or "").strip()
    remotes = [r.strip() for r in (_out(runner, ["remote"], root) or "").splitlines() if r.strip()]
    ahead = behind = 0
    if upstream and has_head:
        counts = (_out(runner, ["rev-list", "--left-right", "--count", f"{upstream}...HEAD"], root) or "").split()
        if len(counts) == 2 and all(c.isdigit() for c in counts):
            behind, ahead = int(counts[0]), int(counts[1])
    return Repo(Path(root), branch, upstream, remotes, ahead, behind, has_head)


def changes(root: Path, runner=run, renames: bool = True) -> list[tuple[str, str]]:
    """(XY status, path) of every change, untracked files included (porcelain -z: safe with any file name).
    ``renames=False``: a renamed file is a deleted one and a new one, so both names are there."""
    text = _out(runner, ["status", "--porcelain=v1", "-z", "--untracked-files=all", *([] if renames else ["--no-renames"])], root) or ""
    entries = text.split("\0")
    out, i = [], 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if len(entry) < 4:
            continue
        status, path = entry[:2], entry[3:]
        if "R" in status or "C" in status:
            i += 1                      # the next entry is the original path of a rename/copy
        out.append((status, path))
    return out


def _skip_reason(root: Path, rel: str) -> str:
    if is_secret_path(rel):
        return "bí mật"
    if is_private_path(rel, root):
        return "riêng tư (.hubignore)"
    return ""


def _branch_line(repo: Repo) -> str:
    if not repo.branch:
        return "Nhánh: (detached HEAD)"
    if not repo.upstream:
        return f"Nhánh: {repo.branch} (chưa có trên remote)"
    sync = []
    if repo.ahead:
        sync.append(f"{repo.ahead} commit chưa push")
    if repo.behind:
        sync.append(f"sau remote {repo.behind} commit")
    return f"Nhánh: {repo.branch} → {repo.upstream}" + (f" ({', '.join(sync)})" if sync else " (đã đồng bộ)")


# --------------------------------------------------------------------------- read-only answers
HELP = ("Lệnh: `/git diff` · `/git commit [\"message\"]` · `/git commit push` · `/git push` · "
        "`/git branch <tên>` · `/git pr [\"tiêu đề\"]` (mọi lệnh ghi đều hỏi trước)")


def status_text(repo: Repo, runner=run) -> str:
    items = changes(repo.root, runner)
    lines = [f"## Git · {repo.root.name}", _branch_line(repo), ""]
    if items:
        lines.append(f"Thay đổi chưa commit ({len(items)}):")
        lines += [f"  {status.strip() or '?'} {path}" for status, path in items[:STATUS_FILES]]
        if len(items) > STATUS_FILES:
            lines.append(f"  … (+{len(items) - STATUS_FILES} file)")
    else:
        lines.append("Không có thay đổi chưa commit.")
    last = _out(runner, ["log", "-1", "--format=%h %s (%cr)"], repo.root) if repo.has_head else None
    if last:
        lines += ["", f"Commit gần nhất: {last.strip()}"]
    return "\n".join([*lines, "", HELP])


def diff_text(repo: Repo, path: str = "", runner=run) -> str:
    base = ["diff", "HEAD"] if repo.has_head else ["diff", "--cached"]
    names = [p for p in (_out(runner, [*base, "--name-only"], repo.root) or "").splitlines() if p.strip()]
    hidden = [p for p in names if _skip_reason(repo.root, p)]
    excludes = [f":(exclude,literal){p}" for p in hidden]
    scope = ["--", f":(literal){path}"] if path else (["--", ".", *excludes] if excludes else [])
    stat = (_out(runner, [*base, "--stat", *scope], repo.root) or "").strip()
    body = _out(runner, [*base, *scope], repo.root) or ""
    untracked = [p for s, p in changes(repo.root, runner) if s == "??" and not _skip_reason(repo.root, p)]
    if not stat and not untracked:
        return f"Không có thay đổi nào{' trong ' + path if path else ''} so với commit gần nhất."
    cut = len(body) > DIFF_CHARS
    body = body[:DIFF_CHARS].rsplit("\n", 1)[0] if cut else body
    lines = [f"## Git diff · {repo.root.name}", ""]
    if stat:
        lines += ["```", stat, "```"]
    if body.strip():
        lines += ["```diff", body.replace("```", "'''"), "```"]
    if cut:
        lines.append(f"(cắt bớt, diff dài hơn {DIFF_CHARS} ký tự: `/git diff <file>` để xem từng file)")
    if untracked:
        lines.append("File mới chưa theo dõi: " + ", ".join(untracked[:15]) + (" …" if len(untracked) > 15 else ""))
    if hidden:
        lines.append("Không hiển thị (bí mật/riêng tư): " + ", ".join(hidden))
    return "\n".join(lines)


def log_text(repo: Repo, runner=run) -> str:
    if not repo.has_head:
        return "Repo chưa có commit nào."
    text = _out(runner, ["log", "-15", "--format=%h %ad %s", "--date=short"], repo.root) or ""
    return "\n".join([f"## Git log · {repo.root.name} · {repo.branch or 'detached'}", "```", text.strip(), "```"])


# --------------------------------------------------------------------------- write plans
def push_step(repo: Repo) -> tuple[dict | None, str]:
    if not repo.branch:
        return None, "Đang ở detached HEAD: chuyển sang một nhánh trước (`/git branch <tên>`)."
    if not repo.remotes:
        return None, "Repo chưa có remote nào (thêm bằng `git remote add origin <url>` trong terminal)."
    if repo.upstream:
        return asdict(Step("git", ["push"], "git push", timeout=NETWORK_TIMEOUT)), ""
    remote = "origin" if "origin" in repo.remotes else repo.remotes[0]
    return asdict(Step("git", ["push", "-u", remote, repo.branch], f"git push -u {remote} {repo.branch}",
                       timeout=NETWORK_TIMEOUT)), ""


def clean_message(text: str, limit: int = 2000) -> str:
    text = _ATTRIBUTION.sub("", str(text or "")).strip().strip("`").strip()
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text[:limit].strip()


def plan_branch(repo: Repo, name: str, runner=run) -> Plan:
    plan = Plan("branch", str(repo.root))
    if not name:
        listing = _out(runner, ["branch", "--format=%(refname:short)"], repo.root) or ""
        plan.reply = "\n".join([f"## Nhánh · {repo.root.name}", _branch_line(repo), "",
                                *[f"{'*' if b == repo.branch else ' '} {b}" for b in listing.split()],
                                "", "Tạo nhánh mới: `/git branch <tên>` (vd feature/dang-nhap)."])
        return plan
    if not BRANCH_NAME.match(name) or runner("git", ["check-ref-format", "--branch", name], repo.root)[0] != 0:
        plan.reply = f"Tên nhánh không hợp lệ: `{name}` (dùng chữ, số, - _ . /; không khoảng trắng)."
        return plan
    if name == repo.branch:
        plan.reply = f"Đang ở nhánh `{name}` rồi."
        return plan
    exists = runner("git", ["show-ref", "--verify", "--quiet", f"refs/heads/{name}"], repo.root)[0] == 0
    dirty = bool(changes(repo.root, runner))
    plan.header = [_branch_line(repo)]
    if dirty:
        plan.header.append("Các thay đổi chưa commit sẽ đi theo sang nhánh mới.")
    if exists:
        plan.steps = [asdict(Step("git", ["switch", name], f"git switch {name}"))]
        plan.header.append(f"Nhánh `{name}` đã có: chuyển sang nhánh đó.")
    else:
        plan.steps = [asdict(Step("git", ["switch", "-c", name], f"git switch -c {name}"))]
        plan.header.append(f"Tạo nhánh mới `{name}` từ `{repo.branch or 'HEAD'}` và chuyển sang.")
    return plan


def plan_commit(repo: Repo, message: str, push: bool, write_message=None, runner=run) -> Plan:
    plan = Plan("commit_push" if push else "commit", str(repo.root))
    items = changes(repo.root, runner, renames=False)
    if not items:
        if push:
            return plan_push(repo, runner)
        plan.reply = "Không có thay đổi nào để commit."
        return plan
    eligible = [(s, p) for s, p in items if not _skip_reason(repo.root, p)]
    skipped = [f"{p} ({_skip_reason(repo.root, p)})" for s, p in items if _skip_reason(repo.root, p)]
    staged_secret = [p for s, p in items if s[0] not in " ?" and _skip_reason(repo.root, p)]
    if staged_secret:
        plan.reply = ("Có file bí mật/riêng tư đang được stage: " + ", ".join(staged_secret)
                      + ". Bỏ stage trước (`git restore --staged <file>`) rồi chạy lại.")
        return plan
    if not eligible:
        plan.reply = "Chỉ có thay đổi ở file bí mật/riêng tư, không commit: " + ", ".join(skipped)
        return plan
    note = ""
    if not message and write_message is not None:
        try:
            message = clean_message(write_message(repo), 600)
        except Exception as exc:              # quota, network: the user can still give a message
            note = f"(Gemini không viết được message: {type(exc).__name__})"
    message = clean_message(message, 2000)
    if not message:
        plan.reply = ("Chưa có commit message. " + (note + " " if note else "")
                      + 'Ghi rõ: `/git commit "Sửa lỗi đăng nhập"`.')
        return plan
    paths = [p for _s, p in eligible]
    plan.shown = {"branch": repo.branch, "paths": paths}
    # Exactly the files on the page, never `git add -A`: one that appears while the page waits is not part of it.
    # Status paths start at the top of the repository and are names, not patterns; "D " is staged and nowhere to be found.
    if unstaged := [f":(top,literal){p}" for s, p in eligible if s[1] != " "]:
        plan.steps.append(asdict(Step("git", ["add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul"],
                                      f"git add {len(unstaged)} file" + (" (bỏ qua file bí mật)" if skipped else ""), input="\0".join(unstaged))))
    plan.steps.append(asdict(Step("git", ["commit", "-F", "-"], "git commit", input=message + "\n")))
    plan.header = [_branch_line(repo)]
    if repo.branch in PROTECTED:
        plan.header.append(f"Lưu ý: commit thẳng vào nhánh `{repo.branch}`.")
    plan.header += ["", f"Commit {len(paths)} file:"]
    plan.header += [f"  {s.strip() or '?'} {p}" for s, p in eligible[:STATUS_FILES]]
    if len(eligible) > STATUS_FILES:
        plan.header.append(f"  … (+{len(eligible) - STATUS_FILES} file)")
    if skipped:
        plan.header.append("Không commit (bí mật/riêng tư): " + ", ".join(skipped))
    plan.header += ["", "Message:", "```", message, "```"]
    if push:
        step, why = push_step(repo)
        if step is None:
            plan.steps, plan.reply = [], why
            return plan
        plan.steps.append(step)
    return plan


def plan_push(repo: Repo, runner=run) -> Plan:
    plan = Plan("push", str(repo.root))
    step, why = push_step(repo)
    if step is None:
        plan.reply = why
        return plan
    if not repo.has_head:
        plan.reply = "Repo chưa có commit nào để push."
        return plan
    if repo.upstream and repo.ahead == 0:
        plan.reply = f"Không có commit mới để push: `{repo.branch}` đã khớp với `{repo.upstream}`."
        return plan
    plan.header = [_branch_line(repo)]
    if repo.behind:
        plan.header.append(f"Cảnh báo: remote có {repo.behind} commit mới hơn, push có thể bị từ chối "
                           "(pull trước trong terminal). Hub không bao giờ force push.")
    commits = _out(runner, ["log", "--format=  %h %s", f"{repo.upstream}..HEAD" if repo.upstream else "-10"],
                   repo.root) or ""
    if commits.strip():
        plan.header += ["", "Commit sẽ push:", commits.rstrip()]
    if changes(repo.root, runner):
        plan.header.append("(còn thay đổi chưa commit: không được push)")
    plan.steps = [step]
    return plan


def default_branch(repo: Repo, runner=run) -> str:
    name = (_out(runner, ["repo", "view", "--json", "defaultBranchRef", "-q", ".defaultBranchRef.name"], repo.root,
                 program="gh") or "").strip()
    if name:
        return name
    ref = (_out(runner, ["symbolic-ref", "--short", "-q", "refs/remotes/origin/HEAD"], repo.root) or "").strip()
    if ref:
        return ref.split("/", 1)[-1]
    for candidate in ("main", "master"):
        if runner("git", ["show-ref", "--verify", "--quiet", f"refs/heads/{candidate}"], repo.root)[0] == 0:
            return candidate
    return "main"


def plan_pr(repo: Repo, title: str, write_pr=None, runner=run) -> Plan:
    plan = Plan("pr", str(repo.root))
    code, text = runner("gh", ["auth", "status"], repo.root)
    if code == 127:
        plan.reply = "Cần GitHub CLI để mở PR: cài `gh` (cli.github.com) rồi chạy `gh auth login` trong terminal."
        return plan
    if code != 0:
        plan.reply = "GitHub CLI chưa đăng nhập: chạy `gh auth login` trong terminal rồi thử lại."
        return plan
    if not repo.branch:
        plan.reply = "Đang ở detached HEAD: chuyển sang một nhánh trước."
        return plan
    base = default_branch(repo, runner)
    if repo.branch == base:
        plan.reply = (f"Đang ở nhánh mặc định `{base}`: PR cần một nhánh riêng. Tạo nhánh bằng "
                      f"`/git branch <tên>` (các commit chưa push của `{base}` sẽ đi theo), rồi `/git pr`.")
        return plan
    existing = (_out(runner, ["pr", "view", repo.branch, "--json", "url", "-q", ".url"], repo.root, program="gh")
                or "").strip()
    if existing.startswith("http"):
        extra = " Có commit mới chưa push: `/git push` để cập nhật PR." if repo.ahead or not repo.upstream else ""
        plan.reply = f"Nhánh `{repo.branch}` đã có PR: {existing}.{extra}"
        return plan
    remote = "origin" if "origin" in repo.remotes else (repo.remotes[0] if repo.remotes else "")
    base_ref = f"{remote}/{base}" if remote and _out(runner, ["rev-parse", "--verify", "-q", f"{remote}/{base}"],
                                                    repo.root) is not None else base
    subjects = (_out(runner, ["log", "--format=%s", f"{base_ref}..HEAD"], repo.root) or "").strip().splitlines()
    if not subjects:
        plan.reply = f"Nhánh `{repo.branch}` chưa có commit nào khác `{base}`: commit trước (`/git commit`)."
        return plan
    stat = (_out(runner, ["diff", "--stat", f"{base_ref}...HEAD"], repo.root) or "").strip()
    body, note = "", ""
    if not title and write_pr is not None:
        try:
            title, body = write_pr(repo, base_ref, subjects, stat)
        except Exception as exc:
            note = f"(Gemini không viết được mô tả: {type(exc).__name__})"
    title = clean_message(title or (subjects[-1] if len(subjects) == 1 else repo.branch.replace("-", " ")), 200)
    title = title.splitlines()[0] if title else repo.branch
    body = clean_message(body, 6000) or "\n".join(f"- {s}" for s in reversed(subjects[:20]))
    step, why = push_step(repo)
    if step is None:
        plan.reply = why
        return plan
    if not repo.upstream or repo.ahead:
        plan.steps.append(step)
    plan.steps.append(asdict(Step("gh", ["pr", "create", "--base", base, "--head", repo.branch, "--title", title,
                                         "--body-file", "-"], f"gh pr create --base {base}", input=body,
                                  timeout=NETWORK_TIMEOUT)))
    plan.header = [_branch_line(repo), f"PR: `{repo.branch}` → `{base}` · {len(subjects)} commit", ""]
    if note:
        plan.header.append(note)
    plan.header += [f"Tiêu đề: {title}", "", "Mô tả:", "```", body, "```"]
    if changes(repo.root, runner):
        plan.header.append("(còn thay đổi chưa commit: không nằm trong PR)")
    return plan


def plan_merge(repo: Repo, name: str, runner=run) -> Plan:
    plan = Plan("merge", str(repo.root))
    if not repo.branch or not repo.has_head:
        plan.reply = "Đang ở detached HEAD hoặc repo chưa có commit: không gộp được."
        return plan
    if changes(repo.root, runner):
        plan.reply = ("Còn thay đổi chưa commit: commit (`/git commit`) hoặc dọn chúng trước khi gộp nhánh, "
                      "để không lẫn vào lần gộp.")
        return plan
    steps, header = [], [_branch_line(repo)]
    if not name:
        if not repo.branch.startswith("hub/"):
            plan.reply = "Gõ `/git merge <nhánh>` để gộp nhánh đó vào nhánh hiện tại `" + repo.branch + "`."
            return plan
        source, target = repo.branch, default_branch(repo, runner)
        if runner("git", ["show-ref", "--verify", "--quiet", f"refs/heads/{target}"], repo.root)[0] != 0:
            plan.reply = f"Không thấy nhánh `{target}` ở máy: `/git merge {source}` từ nhánh bạn muốn gộp vào."
            return plan
        steps.append(asdict(Step("git", ["switch", target], f"git switch {target}")))
        header.append(f"Gộp nhánh `{source}` (kế hoạch của /code) vào `{target}`.")
    else:
        if not BRANCH_NAME.match(name) or runner("git", ["show-ref", "--verify", "--quiet", f"refs/heads/{name}"],
                                                 repo.root)[0] != 0:
            plan.reply = f"Không có nhánh `{name}` ở máy."
            return plan
        if name == repo.branch:
            plan.reply = f"Đang ở nhánh `{name}`: chọn nhánh khác để gộp vào đây."
            return plan
        source, target = name, repo.branch
        header.append(f"Gộp nhánh `{source}` vào nhánh hiện tại `{target}`.")
    count = (_out(runner, ["rev-list", "--count", f"{target}..{source}"], repo.root) or "").strip()
    if count == "0":
        plan.reply = f"`{target}` đã có mọi commit của `{source}`: không có gì để gộp."
        return plan
    if count.isdigit():
        header.append(f"{count} commit sẽ được gộp. Nhánh `{source}` vẫn được giữ (không xoá).")
    header.append("Nếu xung đột: sửa các file bị xung đột rồi `/git commit`, hoặc huỷ bằng `git merge --abort` "
                  "trong terminal.")
    steps.append(asdict(Step("git", ["merge", "--no-edit", source], f"git merge --no-edit {source}")))
    plan.steps, plan.header = steps, header
    return plan


# --------------------------------------------------------------------------- confirm + execute
def render_confirm(plan: dict) -> str:
    lines = ["⚙️ Agent muốn chạy lệnh git trong dự án:", f"Thư mục: {plan.get('root', '')}", ""]
    lines += plan.get("header") or []
    lines += ["", "Lệnh sẽ chạy:"] + [f"- `{s['label']}`" for s in plan.get("steps") or []]
    lines += ["", "Trả lời: y = chạy · n = huỷ (không chạy lệnh nào)."]
    return "\n".join(lines)


def _changed_since(plan: dict, runner) -> str:
    """Why the commit on the page is not the one that would be made now, or ""."""
    shown = plan.get("shown") or {}
    if not shown:
        return ""
    branch = (_out(runner, ["symbolic-ref", "--short", "-q", "HEAD"], plan["root"]) or "").strip()
    if branch != shown["branch"]:
        return f"lúc hỏi đang ở nhánh `{shown['branch'] or 'detached HEAD'}`, giờ là `{branch or 'detached HEAD'}`"
    known = set(shown["paths"])
    staged = [p for s, p in changes(Path(plan["root"]), runner, renames=False) if s[0] not in " ?" and p not in known]
    return ("có file mới được stage mà trang xin phép chưa có: " + ", ".join(staged[:10]) + (" …" if len(staged) > 10 else "")) if staged else ""


def execute(plan: dict, runner=run) -> str:
    root = plan.get("root", "")
    if why := _changed_since(plan, runner):
        return f"## Git · chưa chạy\nDự án đã đổi từ lúc hỏi: {why}.\nChưa stage, chưa commit gì. Gõ lại `/git commit` để xem danh sách mới."
    done, lines = [], []
    for step in plan.get("steps") or []:
        code, output = runner(step["program"], step["args"], root, step.get("input", ""), step.get("timeout", GIT_TIMEOUT))
        if code != 0:
            lines = [f"✗ `{step['label']}` lỗi (mã {code}):", "```", output[-2500:] or "(không có output)", "```"]
            if done:
                lines.insert(0, "Đã chạy: " + ", ".join(f"`{d}`" for d in done))
            lines.append("Các lệnh sau đó không chạy.")
            return "\n".join(["## Git · chưa xong", *lines])
        done.append(step["label"])
        url = re.search(r"https://\S+/pull/\d+", output)
        if url:
            lines.append(f"PR: {url.group(0)}")
    summary = [f"✓ `{d}`" for d in done]
    if plan.get("action") in {"commit", "commit_push"}:
        head = _out(runner, ["log", "-1", "--format=%h %s"], root)
        if head:
            summary.append(f"Commit: {head.strip()}")
    return "\n".join(["## Git · xong", *summary, *lines])
