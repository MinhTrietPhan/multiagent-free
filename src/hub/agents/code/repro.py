"""Reproduce a logic bug BEFORE fixing it (1 request), then require the reproduction to pass after the fix.

When the checks find nothing but the user describes a symptom ("rắn đi xuyên tường", "tổng tiền sai"), a fix is
otherwise a guess. The model first writes code that drives the project's own code and asserts the CORRECT behaviour:
while the bug is there it must fail on an assertion. Python runs it:

* fails on an assertion -> the bug is reproduced: the code and its output go to the fix proposal, and it must pass
  after the patch (it joins the checks that are run again);
* passes -> it does not show the bug: the model is told, and may still fix from the code;
* breaks in another way (compile/import error, timeout) -> ignored, noted for the model.

Two forms, picked by Python from the project:
* Python: a standalone script in the hub's data dir, run with the project's Python from the project root.
* Other languages: a test file in the project's own framework (vitest, jest, node:test, go test, cargo test), run in
  a throw-away copy of the project (shadow.py): the user's files are never touched. The model may add it to its
  patch as a regression test; then it goes through approval like any other file.
"""
from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, Field

from . import gate

HEADER = ("import os, sys\nos.environ.setdefault('SDL_VIDEODRIVER', 'dummy')\nos.environ.setdefault('SDL_AUDIODRIVER', "
          "'dummy')\nos.environ.setdefault('PYGAME_HIDE_SUPPORT_PROMPT', '1')\nsys.path.insert(0, os.getcwd())\n"
          "# ---- script tái hiện lỗi (do Code Agent viết) ----\n")
TIMEOUT = 20


class Repro(BaseModel):
    reproducible: bool = Field(description="False nếu không viết được script tái hiện (vd logic nằm hết trong vòng "
                                           "lặp vẽ màn hình, không gọi riêng được)")
    explanation: str = Field(default="", description="Nghi vấn: lỗi có thể nằm ở đâu, script kiểm tra điều gì")
    script: str = Field(default="", description="Python: script độc lập chạy từ gốc dự án; ngôn ngữ khác: TOÀN BỘ "
                                                "nội dung file test theo framework của dự án")
    path: str = Field(default="", description="Chỉ khi KHÔNG phải Python: đường dẫn file test tạm (tên chứa hub_repro)")
    command: str = Field(default="", description="Chỉ khi KHÔNG phải Python: lệnh chạy riêng file test đó")


PROMPT = """Bạn là kỹ sư kiểm thử. Người dùng báo một lỗi LOGIC (chương trình chạy được nhưng làm sai):
"{symptom}"

Viết MỘT script Python ngắn tái hiện lỗi này bằng cách gọi trực tiếp code của dự án (import module, gọi hàm/class,
hoặc chạy vài bước logic của game), rồi `assert` hành vi ĐÚNG mà người dùng mong đợi. Khi lỗi còn, script phải
dừng với AssertionError; sau khi sửa đúng, script phải chạy hết không lỗi.

Quy tắc:
- Thư mục làm việc là gốc dự án và đã nằm trong sys.path: `import main`, `from game import Snake`…
- KHÔNG chạy vòng lặp chính, không mở cửa sổ thật, không chờ phím bấm, không ghi file, không dùng mạng; xong trong 10s.
  pygame dùng được với màn hình ảo (đã đặt sẵn). Module chạy game ngay khi import (không có `if __name__ == "__main__"`)
  thì đừng import nó: reproducible=false.
- In ra các giá trị liên quan trước khi assert, vd `print("đầu rắn", head)`, và viết thông điệp assert rõ ràng.
- Chỉ kiểm tra đúng hiện tượng người dùng nói; không kiểm tra thứ khác.
- Không viết được (logic dính chặt vào vòng lặp vẽ, thiếu thông tin) thì reproducible=false và giải thích.
{play}
CODE CỦA DỰ ÁN:
{context}
"""


PROMPT_TEST = """Bạn là kỹ sư kiểm thử. Người dùng báo một lỗi LOGIC (chương trình chạy được nhưng làm sai):
"{symptom}"

Viết MỘT file test ({framework}) tái hiện lỗi này: gọi trực tiếp code của dự án và assert/expect hành vi ĐÚNG mà
người dùng mong đợi. Khi lỗi còn, test phải FAIL ở assertion; sau khi sửa đúng, test phải PASS.

Quy tắc:
- path: file MỚI, tên chứa `hub_repro`, đặt đúng chỗ framework tìm thấy và import được code cần thử. Gợi ý: {example}
- command: lệnh chạy RIÊNG file đó. Gợi ý: `{command}`
- Chỉ dùng thư viện dự án đã có; không mạng, không ghi file, không chờ nhập; xong trong vài giây.
- In/ghi rõ giá trị liên quan trong thông điệp assert.
- Chỉ kiểm tra đúng hiện tượng người dùng nói.
- Không viết được (logic không gọi riêng được, thiếu thông tin) thì reproducible=false và giải thích.
{play}
CODE CỦA DỰ ÁN:
{context}
"""

# compile / import / setup failures: the test is broken, not "failing because of the bug"
_BROKEN = re.compile(r"SyntaxError|Cannot find module|ERR_MODULE_NOT_FOUND|error TS\d+|Test suite failed to run|"
                     r"ModuleNotFoundError|ImportError|error\[E\d+\]|could not compile|build failed|undefined: |"
                     r"cannot find package|no test files|0 passed|No tests? (?:found|files)|ReferenceError|"
                     r"is not defined|is not a function|cannot be resolved", re.IGNORECASE)
_ASSERT = re.compile(r"AssertionError|assert_eq|assertion failed|assertion `|panicked at|--- FAIL|Expected|"
                     r"expect\(|toBe|toEqual|AssertionFailedError|Assert\.|\bFAIL\b|✖|not ok \d", re.IGNORECASE)


def framework(root: Path) -> tuple[str, str, str] | None:
    """(name, example path, example command) of a test framework this project can run now, or None."""
    from .checks import package_json, which
    root = Path(root)
    if (root / "go.mod").is_file() and which("go"):
        return "go test", "<thư mục package>/hub_repro_test.go (cùng package)", "go test ./<thư mục package> -run TestHubRepro"
    if (root / "Cargo.toml").is_file() and which("cargo"):
        return "cargo test", "tests/hub_repro.rs (chỉ dùng API pub của crate)", "cargo test --test hub_repro"
    pkg = package_json(root)
    deps = {**(pkg.get("dependencies") or {}), **(pkg.get("devDependencies") or {})} if pkg else {}
    if pkg and (root / "node_modules").is_dir():
        if "vitest" in deps and (root / "node_modules" / "vitest").is_dir():
            return "vitest", "cạnh file cần thử, vd src/hub_repro.test.ts", "npx vitest run src/hub_repro.test.ts"
        if "jest" in deps and (root / "node_modules" / "jest").is_dir():
            return "jest", "cạnh file cần thử, vd src/hub_repro.test.js", "npx jest src/hub_repro.test.js"
    if (pkg or any(root.glob("*.js")) or any(root.glob("*.mjs"))) and which("node"):
        return ("node:test (node:assert; chỉ file .js/.mjs, import code JS của dự án)",
                "hub_repro.test.mjs ở gốc dự án", "node --test hub_repro.test.mjs")
    return None


@dataclass
class ReproResult:
    status: str                # reproduced | passed | broken | skipped
    script_path: str = ""
    output: str = ""
    explanation: str = ""
    test: dict | None = None   # other languages: {"path", "content", "command"}

    @property
    def reproduced(self) -> bool:
        return self.status == "reproduced"


def _folder() -> Path:
    from ...memory.store import data_dir
    folder = data_dir() / "repro"
    folder.mkdir(parents=True, exist_ok=True)
    for old in sorted(folder.glob("*.py"), key=lambda p: p.stat().st_mtime)[:-30]:
        try:
            old.unlink()
        except OSError:
            pass
    return folder


def build_prompt(symptom: str, context: str, play_text: str = "", tests: tuple[str, str, str] | None = None) -> str:
    play = f"\nKẾT QUẢ CHẠY THỬ GAME (biến trong vòng lặp, do Python ghi lại):\n{play_text}\n" if play_text else ""
    if tests:
        name, example, command = tests
        return PROMPT_TEST.format(symptom=symptom.strip()[:500], context=context[-60000:], play=play, framework=name,
                                  example=example, command=command)
    return PROMPT.format(symptom=symptom.strip()[:500], context=context[-60000:], play=play)


def save_script(root: Path, script: str) -> Path:
    key = hashlib.sha1(f"{Path(root).resolve()}{time.time()}".encode()).hexdigest()[:10]
    path = _folder() / f"repro_{key}.py"
    path.write_text(HEADER + script.strip() + "\n", encoding="utf-8")
    return path


def argv_for(root: Path, path: Path, python: str = "") -> list[str]:
    from .tools import project_python
    return [project_python(Path(root), python), str(path)]


def run_script(root: Path, argv: list[str], env: dict | None = None) -> tuple[int | None, str]:
    """The model wrote this script and nobody has read it: always through the gate."""
    from .commands import _env
    try:
        with gate.draft(root):
            done = gate.execute(argv, Path(root), TIMEOUT, {**_env("smoke"), **(env or {})})
    except OSError as exc:
        return -1, f"Không chạy được: {exc}"
    if done.returncode is None:
        return None, f"Quá thời gian {TIMEOUT}s (script chạy vòng lặp chính hoặc chờ nhập?)."
    return done.returncode, done.output[-2500:]


def judge(code: int | None, output: str) -> str:
    if code == 0:
        return "passed"
    if code is not None and "AssertionError" in output:
        return "reproduced"
    return "broken"


def judge_test(code: int | None, output: str) -> str:
    """Any language: an assertion failure without a compile/setup error is a reproduction."""
    if code == 0 and not re.search(r"no test files|0 passed|No tests? (?:found|files)|testing: warning: no tests",
                                   output, re.IGNORECASE):
        return "passed"
    if code is None or _BROKEN.search(output):
        return "broken"
    return "reproduced" if _ASSERT.search(output) else "broken"


def check_test(root: Path, step: Repro) -> tuple[str, str]:
    """(path, why-not): the test path must be a NEW file inside the project whose name says hub_repro."""
    from .security import PathDenied, check_read, normalize_rel
    rel = normalize_rel(step.path or "")
    if not rel or "hub_repro" not in rel.rsplit("/", 1)[-1].casefold().replace("-", "_"):
        return "", "đường dẫn test phải có tên chứa hub_repro"
    try:
        check_read(root, rel)
    except PathDenied as exc:
        return "", str(exc)
    if (Path(root) / rel).exists():
        return "", f"{rel} đã tồn tại: test tái hiện phải là file mới"
    return rel, ""


def run_test(root: Path, test: dict, timeout: int, shadow=None) -> tuple[int | None, str]:
    """Write the test into a throw-away copy of the project (or the given one) and run its command there."""
    from .commands import AUTO, _env, argv_for as command_argv, classify_command, run_process
    from .shadow import Shadow, ShadowError
    project = shadow.source if shadow is not None else Path(root)
    cmd = classify_command(test["command"], project)
    if cmd.tier != AUTO:
        return -1, f"lệnh `{test['command']}` không tự chạy được ({cmd.reason or 'cần hỏi người dùng'})"

    def run_in(sh) -> tuple[int | None, str]:
        sh.write(test["path"], test["content"])
        argv, why = command_argv(cmd, sh.root if sh.link else project)
        if argv is None:
            return -1, f"không chạy được: {why}"
        env = sh.env(_env(cmd.kind))
        with gate.draft(project):
            if gate.drafting():
                done = gate.boxed_process(argv, sh.root, max(timeout, 60), env)
                code, output = done.returncode, done.output
            else:
                code, output, _ = run_process(argv, sh.root, max(timeout, 60), env)
        return code, sh.clean_output(output)[-2500:]

    try:
        if shadow is not None:
            try:
                return run_in(shadow)
            finally:
                try:
                    shadow.path(test["path"]).unlink()
                except OSError:
                    pass
        with Shadow(root, link=not gate.on()) as sh:
            return run_in(sh)
    except ShadowError as exc:
        return -1, str(exc)
    except OSError as exc:
        return -1, f"Không chạy được: {exc}"


def attempt(root: Path, step: Repro, python: str = "", tests: tuple | None = None, timeout: int = 120) -> ReproResult:
    """Save and run the model's script (Python) or test (other languages) once. Never raises."""
    if not step.reproducible or not step.script.strip():
        return ReproResult("skipped", explanation=step.explanation)
    if tests:
        rel, why = check_test(root, step)
        if not rel or not step.command.strip():
            return ReproResult("broken", output=why or "thiếu command để chạy test", explanation=step.explanation)
        test = {"path": rel, "content": step.script.rstrip() + "\n", "command": " ".join(step.command.split())}
        code, output = run_test(root, test, timeout)
        return ReproResult(judge_test(code, output), "", output, step.explanation, test)
    path = save_script(root, step.script)
    code, output = run_script(root, argv_for(root, path, python))
    return ReproResult(judge(code, output), str(path), output, step.explanation)


def feedback(result: ReproResult) -> str:
    """Block for the fix proposal."""
    if result.status == "skipped":
        return f"<repro>\nKhông viết được script tái hiện: {result.explanation[:400]}\n</repro>"
    if result.test:
        script, lang = result.test["content"], result.test["path"].rsplit(".", 1)[-1]
        what = f"Test `{result.test['path']}` (chạy bằng `{result.test['command']}` trong bản sao dự án)"
    else:
        script = Path(result.script_path).read_text(encoding="utf-8").split("# ----", 1)[-1] if result.script_path else ""
        lang, what = "python", "Script"
    head = {"reproduced": f"{what} dưới đây TÁI HIỆN được lỗi (fail ở assertion):",
            "passed": f"{what} dưới đây chạy QUA, tức là KHÔNG tái hiện được lỗi (có thể nghi vấn sai chỗ):",
            "broken": f"{what} tái hiện bị hỏng (lỗi biên dịch/import, không phải assertion), đừng dựa vào nó:"
            }[result.status]
    task = ("Sửa CODE DỰ ÁN (không sửa phần tái hiện) sao cho nó chạy qua; Python sẽ chạy lại nó sau khi áp dụng. "
            "Muốn giữ nó làm test hồi quy thì thêm vào edits (create) dưới tên/vị trí test bình thường của dự án."
            if result.reproduced else "Tìm nguyên nhân trong code; chỉ sửa khi chắc chắn, không thì hỏi người dùng.")
    return (f"<repro>\nNghi vấn: {result.explanation[:400]}\n{head}\n```{lang}\n{script.strip()[:3000]}\n```\n"
            f"Kết quả chạy:\n{result.output or '(không có output)'}\n{task}\n</repro>")
