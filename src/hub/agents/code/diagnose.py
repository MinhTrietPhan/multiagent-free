"""Find the real errors of a project BEFORE asking the model to fix anything (0 requests).

"game bị lỗi gì", "kiểm tra lỗi trong code", "tại sao bị crash": the Code Agent used to read the code and guess, and
when the model found nothing it was pushed to propose an edit anyway. Now it first collects evidence on this machine:

1. compile every Python file (syntax errors);
2. static check for names that do not exist / broken imports (ruff, else pyflakes, when installed);
3. the project's tests (pytest when the project has tests; npm test / go vet / cargo check via language checks);
4. run the main program once with a time limit (games and GUIs start with a dummy display, so a crash at start-up
   shows up as a traceback).

The model then gets these real errors. With none found, a vague request ("kiểm tra lỗi") ends here with what was
checked and a question about the symptom, instead of an invented patch.
"""
from __future__ import annotations

import os
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from ...progress import report as progress
from ...project_files import iter_project_files
from .checks import language_checks
from .commands import probe_entry
from .explore import error_locations
from . import gate, page_check
from .security import is_private_path
from .tools import _clean_env, has_pytest, project_python

MAX_PY_FILES = 400
MAX_OUTPUT = 2500

# Requests that ask to FIND what is wrong (the fix may follow). A sentence that already says what to change
# ("thêm nút", "đổi màu") is a normal request, even with the word "lỗi" in it.
_FIND = re.compile(
    r"(?:kiểm tra|xem|tìm|check|soát|rà|debug|chẩn đoán)\b[^.?!\n]{0,40}\b(?:lỗi|bug|sai|vấn đề|error)"
    r"|\b(?:lỗi|bug|sai|vấn đề) (?:gì|ở đâu|chỗ nào|nào)"
    r"|(?:tại sao|vì sao|sao) [^.?!\n]{0,60}\b(?:lỗi|crash|không chạy|chạy không|bị đứng|tự tắt|văng|treo|error|sai|"
    r"không đúng|không hoạt động|không ăn|bị kẹt|không phản hồi|không nhận|không \w+|xuyên|biến mất|đứng im)"
    r"|(?:bị|có) lỗi (?:gì|không|ko)\b"
    r"|\b(?:what'?s wrong|find (?:the )?bugs?|why (?:does|is) [^?]{0,40}(?:crash|fail|broken))",
    re.IGNORECASE)
_REPORT_ONLY = re.compile(r"chỉ (?:báo|xem|kiểm tra|liệt kê|tìm)|(?:đừng|không|ko|chưa) (?:cần )?sửa|report only|"
                          r"don'?t fix|no fix", re.IGNORECASE)
# Words that carry no symptom: what is left after removing them says whether the user described the bug.
_FILLER = set("""kiểm tra xem tìm check soát rà debug chẩn đoán giúp tôi mình em anh chị bạn cho với hộ code mã nguồn
game dự án project chương trình app ứng dụng hiện tại này đang của trong toàn bộ hết các những lỗi bug sai vấn đề gì ở
đâu chỗ nào có không ko bị tại sao vì sao thế là đi nhé nha ạ à chỉ báo liệt kê đừng sửa chưa cần the and file
review đánh giá logic nói rõ và nằm với đọc nguyên nhân từng
thôi luôn nào hãy trước rồi giùm dùm mọi""".split())


def wants_diagnosis(text: str) -> bool:
    return bool(_FIND.search(text or ""))


def report_only(text: str) -> bool:
    return bool(_REPORT_ONLY.search(text or ""))


_FIX = re.compile(r"\b(?:sửa|sua|fix|vá|khắc phục|khac phuc)\b", re.IGNORECASE)


def wants_fix(text: str) -> bool:
    """"tìm lỗi rồi sửa luôn": more than a list of what is wrong."""
    return bool(_FIX.search(text or "")) and not report_only(text)


def symptom(text: str) -> str:
    """What the user said beyond "check for errors" (e.g. "rắn đi xuyên tường"); '' for a vague request."""
    text = re.sub(r"[\w./\\:-]+\.\w{1,5}\b", " ", text or "")          # file names are not symptoms
    words = re.findall(r"[\wÀ-ỹ]+", text.casefold())
    rest = [w for w in words if w not in _FILLER and not w.isdigit()]
    return " ".join(rest) if len(rest) >= 2 else ""


PLAYED = "chơi thử {} bằng phím giả (các điều kiện `if` có xảy ra được không)"


@dataclass
class Diagnosis:
    results: list[dict] = field(default_factory=list)      # {"cmd", "ok", "skipped", "output", "note"?}
    locations: dict[str, list[int]] = field(default_factory=dict)
    smoke_failed: bool = False
    entry: str = ""                                         # the program that was run (read whole when it failed)
    rerun: list[list[str]] = field(default_factory=list)   # failing static checks, run again after the fix
    replay: dict = field(default_factory=dict)              # {entry, keys}: play again after the fix
    play: object = None                                     # game_probe.PlayResult: the game played with keys

    @property
    def failed(self) -> list[dict]:
        return [r for r in self.results if not r["ok"]]

    @property
    def found(self) -> bool:
        return bool(self.failed)


def _run(argv: list[str], root: Path, timeout: int, env: dict | None = None) -> tuple[int | None, str]:
    try:
        done = gate.execute(argv, root, timeout, env or _clean_env())
    except OSError as exc:
        return -1, f"Không chạy được: {exc}"
    return done.returncode, f"Quá thời gian {timeout}s." if done.returncode is None else done.output


def _python_files(root: Path) -> list[str]:
    files = []
    for path in iter_project_files(root, max_files=5000):
        if path.suffix != ".py":
            continue
        rel = path.relative_to(root).as_posix()
        if not is_private_path(rel, root):
            files.append(rel)
        if len(files) >= MAX_PY_FILES:
            break
    return files


def _source_files(root: Path, limit: int = 200) -> list[str]:
    out = []
    for path in iter_project_files(root, max_files=5000):
        if path.suffix in {".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".go", ".rs", ".cs"}:
            out.append(path.relative_to(root).as_posix())
            if len(out) >= limit:
                break
    return out


def _static_tool(py: str) -> tuple[list[str], str] | None:
    """(argv prefix, label) of a checker that finds undefined names and broken imports, if one is installed."""
    ruff = shutil.which("ruff")
    rules = ["check", "--select", "F821,F822,F823,E9,F63,F7", "--output-format", "concise", "--no-cache"]
    if ruff:
        return [ruff, *rules], "ruff"
    for module, args, label in (("ruff", rules, "ruff"), ("pyflakes", [], "pyflakes")):
        code, _ = _run([py, "-c", f"import {module}"], Path.cwd(), 20)
        if code == 0:
            return [py, "-m", module, *args], label
    return None


def collect(root: Path, timeout: int = 60, python: str = "", run_program: bool = True,
            symptom_text: str = "") -> Diagnosis:
    """Run every check this project allows. Never raises; never changes a file."""
    root = Path(root).resolve()
    py = project_python(root, python)
    diag = Diagnosis()
    pyfiles = _python_files(root)

    if pyfiles:
        progress(f"Kiểm tra cú pháp {len(pyfiles)} file Python…")
        prefix = "pycache_prefix=" + os.path.join(tempfile.gettempdir(), "code-agent-pyc")
        argv = [py, "-X", prefix, "-m", "compileall", "-q", *pyfiles]
        code, output = _run(argv, root, timeout)
        ok = code == 0
        diag.results.append({"cmd": f"biên dịch {len(pyfiles)} file Python", "ok": ok, "skipped": False,
                             "output": output[-MAX_OUTPUT:]})
        if not ok:
            diag.rerun.append(argv)

        tool = _static_tool(py)
        if tool:
            prefix_argv, label = tool
            progress(f"Tìm tên chưa định nghĩa, import hỏng ({label})…")
            argv = [*prefix_argv, *pyfiles]
            code, output = _run(argv, root, timeout)
            output = "\n".join(line for line in output.splitlines()
                               if not re.match(r"^(Found \d+ error|\[\*\]|No fixes available|All checks passed)", line))
            skipped = code == gate.NOT_RUN                   # nobody looked: neither good nor bad
            ok = skipped or code == 0 or not output.strip()
            diag.results.append({"cmd": f"{label}: tên chưa định nghĩa, import hỏng", "ok": ok, "skipped": skipped,
                                 "output": output[-MAX_OUTPUT:]})
            if not ok:
                diag.rerun.append(argv)
        else:
            diag.results.append({"cmd": "kiểm tra tên chưa định nghĩa", "ok": True, "skipped": True,
                                 "output": "Bỏ qua: chưa cài ruff (pip install ruff) để kiểm tra kỹ hơn."})

        if has_pytest(root):
            progress("Chạy test của dự án…")
            argv = [py, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider"]
            code, output = _run(argv, root, max(timeout, 120))
            if code == 5 or re.search(r"No module named '?pytest", output):
                diag.results.append({"cmd": "pytest", "ok": True, "skipped": True,
                                     "output": "Bỏ qua: không có test hoặc chưa cài pytest."})
            else:
                skipped = code == gate.NOT_RUN
                diag.results.append({"cmd": "pytest", "ok": skipped or code == 0, "skipped": skipped, "output": output[-MAX_OUTPUT:]})
                if not skipped and code != 0:
                    diag.rerun.append(argv)

    for argv in language_checks(root, _source_files(root)):
        label = " ".join([Path(argv[0]).stem, *argv[1:3]])
        progress(f"Chạy kiểm tra: {label}…")
        code, output = _run(argv, root, max(timeout, 120))
        skipped = code == gate.NOT_RUN
        diag.results.append({"cmd": label, "ok": skipped or code == 0, "skipped": skipped, "output": output[-MAX_OUTPUT:]})
        if not skipped and code != 0:
            diag.rerun.append(argv)

    if run_program:
        probe = probe_entry(root, min(timeout, 20), python)
        if probe:
            rel, result = probe
            progress(f"Chạy thử {rel}…")
            ok = bool(result.get("ok"))
            note = result.get("note") or ""
            diag.results.append({"cmd": f"chạy thử {result.get('cmd') or rel}", "ok": ok,
                                 "skipped": bool(result.get("skipped")),
                                 "output": (result.get("output") or "")[-MAX_OUTPUT:], **({"note": note} if note else {})})
            diag.smoke_failed = not ok
            diag.entry = rel

    if run_program and symptom_text and diag.failed and pyfiles:
        # it cannot be played now: "không ăn được táo" is looked at once the errors above are gone (replay), or a draft that
        # only makes the program start again would be called a fix
        diag.replay = {"symptom": symptom_text}
    if run_program and symptom_text and not diag.failed:
        # a logic bug in a pygame game: play it with keys that match the symptom and record the loop's variables
        from . import game_probe
        entry = game_probe.game_entry(root)
        if entry:
            progress(f"Chơi thử {entry} bằng phím giả…")
            keys = game_probe.keys_for(symptom_text, start=game_probe.start_key(root, entry))
            played = game_probe.play(root, entry, keys, 6, python)
            diag.play = played
            if stuck := [] if played.crashed else game_probe.impossible(played):
                diag.results.append({"cmd": PLAYED.format(entry), "ok": False, "skipped": False, "output": "\n".join(stuck[:6])})
                diag.replay = {"entry": entry, "keys": keys}
            elif played.crashed:
                diag.results.append({"cmd": f"chơi thử {entry} bằng phím giả", "ok": False, "skipped": False,
                                     "output": played.error})
                diag.smoke_failed, diag.entry = True, entry
            elif played.ran:
                diag.results.append({"cmd": f"chơi thử {entry} bằng phím giả", "ok": True, "skipped": False,
                                     "output": "", "note": played.exit})

    if run_program and (page := page_check.main_page(root)):
        # a web page: opened and clicked like a person would (a dead script leaves every button dead)
        diag.results += page_check.run(root, [page])

    for r in diag.failed:
        for rel, lines in error_locations(root, r["output"]).items():
            diag.locations[rel] = sorted(set(diag.locations.get(rel, [])) | set(lines))
    return diag


def replay(root: Path, how: dict, python: str = "") -> dict | None:
    """The same keys after the fix: the conditions that could never be true must be possible now. None: not a game."""
    from . import game_probe
    first = not how.get("entry")                            # it did not start before: nothing was played yet
    if first:
        if not (entry := game_probe.game_entry(root)):
            return None
        how = {"entry": entry, "keys": game_probe.keys_for(how.get("symptom", ""), start=game_probe.start_key(root, entry))}
    progress(f"Chơi thử lại {how['entry']} bằng phím giả…")
    played = game_probe.play(root, how["entry"], how["keys"], 6, python)
    if first and not played.ran:
        return None                                          # no pygame here, a menu that waits…: no evidence either way
    stuck = game_probe.impossible(played)
    return {"cmd": PLAYED.format(how["entry"]), "skipped": played.refused,
            "ok": played.refused or played.ran and not played.crashed and not stuck,
            "output": played.error or "\n".join(stuck[:6]) or ("" if played.ran else played.note)}


def _mark(r: dict) -> str:
    return "–" if r.get("skipped") else ("✓" if r["ok"] else "✗")


def render_checks(diag: Diagnosis) -> str:
    lines = []
    for r in diag.results:
        note = f" ({r['note']})" if r.get("note") else ""
        reason = f": {r['output'].splitlines()[0][:100]}" if r.get("skipped") and r.get("output") else ""
        lines.append(f"{_mark(r)} {r['cmd']}{note}{reason}")
    return "\n".join(lines)


def play_text(diag: Diagnosis, with_shots: bool = False) -> str:
    from . import game_probe
    return game_probe.render(diag.play, with_shots) if diag.play is not None and diag.play.ran else ""


def as_feedback(diag: Diagnosis, symptom_text: str) -> str:
    """Evidence block for the model: real errors first, then what to do with them."""
    head = ("<diagnosis>\nPython đã tự kiểm tra dự án TRƯỚC khi bạn sửa (kết quả thật, không phải đoán):\n"
            + render_checks(diag))
    played = play_text(diag)
    if diag.found:
        blocks = [f"$ {r['cmd']}\n{r['output'] or '(không có output)'}" for r in diag.failed]
        body = "\n\nLỗi tìm được:\n" + "\n\n".join(blocks)[-6000:] + (f"\n\n{played}" if played else "")
        task = ("\n</diagnosis>\nSửa ĐÚNG các lỗi ở trên (đọc kỹ traceback/dòng lỗi). Trong analysis giải thích ngắn: "
                "lỗi gì, nguyên nhân, sửa thế nào. Không sửa thứ không liên quan."
                + (f"\nNgười dùng mô tả: \"{symptom_text}\". Lỗi trên thường chính là nguyên nhân; sửa tới khi hiện tượng đó hết."
                   if symptom_text else ""))
    else:
        body = "\n\nKhông kiểm tra nào báo lỗi." + (f"\n\nKết quả chơi thử game:\n{played}" if played else "")
        task = ("\n</diagnosis>\nCác kiểm tra tự động không thấy lỗi; người dùng mô tả: "
                f"\"{symptom_text}\". Tìm lỗi LOGIC gây ra đúng hiện tượng đó trong code"
                + (" (so sánh các biến ghi lại khi chơi thử với hành vi đúng)" if played else "")
                + ". Lần theo dữ liệu từ chỗ người dùng thấy sai về tới chỗ sinh ra nó; nghi ngờ thì kiểm chứng bằng trace/play/run/browse "
                  "rồi sửa, tự quyết định cách sửa. KHÔNG đoán bừa; chỉ dùng question khi đã đọc code liên quan mà mô tả vẫn có "
                  "hai cách hiểu dẫn tới hai cách sửa khác nhau.")
    return head + body + task


def render_report(diag: Diagnosis, root: Path, only: bool) -> str:
    """Reply without any request: the user asked only to see the errors, or nothing was found."""
    lines = [f"**Đã kiểm tra dự án** `{Path(root).name}`:", "", render_checks(diag)]
    if play_text(diag):
        lines += ["", play_text(diag, with_shots=True)]
    if diag.found:
        lines += ["", f"**Tìm thấy {len(diag.failed)} lỗi:**"]
        for r in diag.failed:
            lines += ["", f"`{r['cmd']}`", "```", (r["output"] or "(không có output)")[-1500:], "```"]
        if only:
            lines += ["", "Sửa các lỗi này: `/code sửa lỗi` (agent đọc đúng chỗ lỗi rồi đề xuất diff để bạn duyệt)."]
    else:
        lines += ["", "Không thấy lỗi nào khi biên dịch, kiểm tra và chạy thử. Lỗi có thể nằm ở logic (chạy được nhưng "
                      "làm sai). Hãy mô tả hiện tượng cụ thể, ví dụ:",
                  "- `/code rắn đi xuyên tường thay vì thua`",
                  "- `/code bấm phím mũi tên không đổi hướng`",
                  "- dán nguyên thông báo lỗi (traceback) bạn thấy."]
    return "\n".join(lines)
