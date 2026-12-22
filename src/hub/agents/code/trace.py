"""`trace`: read the values of variables at one line while the tests or the program run (0 requests).

This is how a developer debugs by hand ("print the score right before it is drawn"), for any project:

* Python: nothing is written anywhere. The command runs with a tiny `sitecustomize` (a temp folder put first on
  PYTHONPATH) that installs `sys.settrace` for that one file and, each time the line is about to run, evaluates the
  requested expressions in the frame. Expressions are checked first (names, attributes, indexing, arithmetic,
  comparisons, len/str/abs/min/max/round/sorted…): nothing that could call into arbitrary code or touch dunders.
  No expression = the simple local variables of the frame.
* JS/TS, Go, Rust, C#, Java, Kotlin: a print line is inserted before that line in a throw-away copy of the project
  (shadow.py), the command runs there, the lines it printed are read back. The user's files are never touched.

The first FIRST_HITS hits and the last LAST_HITS are kept with the total count: "line 42 ran 0 times" is evidence
too (that code is not reached by this command).
"""
from __future__ import annotations

import ast
import json
import os
import re
import tempfile
from pathlib import Path

FIRST_HITS = 20
LAST_HITS = 10
VALUE_CAP = 160
OUTPUT_TAIL = 1200
MAX_EXPRS = 6
MARK = "HUB_TRACE"

_SAFE_CALLS = {"len", "str", "repr", "type", "abs", "round", "min", "max", "sorted", "list", "tuple", "set", "dict",
               "bool", "int", "float", "sum", "any", "all", "isinstance", "id"}
_SAFE_NODES = (ast.Expression, ast.Name, ast.Load, ast.Attribute, ast.Subscript, ast.Constant, ast.Slice, ast.Tuple,
               ast.List, ast.BinOp, ast.UnaryOp, ast.Compare, ast.BoolOp, ast.operator, ast.unaryop, ast.cmpop,
               ast.boolop, ast.Call, ast.IfExp, ast.keyword)
_OTHER_EXPR = re.compile(r"^[A-Za-z_$][\w$]*(?:(?:\.|\?\.|::)[A-Za-z_$][\w$]*|\[(?:\d+|[A-Za-z_$][\w$]*|\"[\w ]*\"|"
                         r"'[\w ]*')\])*(?:\.length|\.size\(\)|\.len\(\)|\.Count|\.Length)?$")


def check_python_expr(expr: str) -> str:
    """The expression if it is safe to evaluate in the user's frame, else ValueError."""
    expr = expr.strip()
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError:
        raise ValueError(f"biểu thức không hợp lệ: {expr[:60]}") from None
    for node in ast.walk(tree):
        if not isinstance(node, _SAFE_NODES):
            raise ValueError(f"biểu thức `{expr[:60]}` dùng {type(node).__name__}: chỉ được tên biến, thuộc tính, "
                             "chỉ số, phép tính, so sánh, len/str/min/max…")
        if isinstance(node, ast.Attribute) and node.attr.startswith("__"):
            raise ValueError(f"không đọc thuộc tính đặc biệt `{node.attr}`")
        if isinstance(node, ast.Name) and node.id.startswith("__"):
            raise ValueError(f"không đọc tên đặc biệt `{node.id}`")
        if isinstance(node, ast.Call) and not (isinstance(node.func, ast.Name) and node.func.id in _SAFE_CALLS):
            raise ValueError(f"`{expr[:60]}`: chỉ được gọi {', '.join(sorted(_SAFE_CALLS))}")
    return expr


def split_exprs(text: str) -> list[str]:
    """`score, head[0], len(snake)` -> 3 expressions (commas inside brackets stay)."""
    out, depth, current = [], 0, ""
    for ch in text or "":
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        if ch in ",;" and depth == 0:
            out.append(current.strip())
            current = ""
        else:
            current += ch
    out.append(current.strip())
    return [e for e in out if e][:MAX_EXPRS]


SITECUSTOMIZE = r'''
import json, os, sys, threading, time
_spec = json.loads(os.environ.get("HUB_TRACE_SPEC") or "{}")
if _spec:
    _file = os.path.normcase(os.path.abspath(_spec["file"]))
    _line, _exprs, _out = int(_spec["line"]), _spec["exprs"], _spec["out"]
    _first, _last, _cap = int(_spec["first"]), int(_spec["last"]), int(_spec["cap"])
    _state = {"count": 0, "first": [], "last": [], "written": 0.0}
    _SIMPLE = (int, float, str, bool, type(None))

    def _short(value):
        try:
            text = repr(value)
        except Exception as exc:
            text = "<repr lỗi: %s>" % type(exc).__name__
        return text if len(text) <= _cap else text[:_cap] + "…"

    def _values(frame):
        if _exprs:
            out = {}
            for expr in _exprs:
                try:
                    out[expr] = _short(eval(expr, frame.f_globals, dict(frame.f_locals)))
                except Exception as exc:
                    out[expr] = "<%s: %s>" % (type(exc).__name__, str(exc)[:80])
            return out
        out = {}
        for name, value in frame.f_locals.items():
            if name.startswith("__"):
                continue
            if isinstance(value, _SIMPLE) or (isinstance(value, (list, tuple)) and len(value) <= 12):
                out[name] = _short(value)
            elif name == "self":
                for key, item in list(vars(value).items())[:20] if hasattr(value, "__dict__") else []:
                    if isinstance(item, _SIMPLE) or (isinstance(item, (list, tuple)) and len(item) <= 12):
                        out["self." + key] = _short(item)
            if len(out) >= 24:
                break
        return out

    def _write(force=False):
        now = time.monotonic()
        if not force and now - _state["written"] < 0.5:
            return
        _state["written"] = now
        try:
            with open(_out + ".tmp", "w", encoding="utf-8") as fh:
                json.dump({"count": _state["count"], "first": _state["first"], "last": _state["last"]}, fh)
            os.replace(_out + ".tmp", _out)
        except OSError:
            pass

    def _local(frame, event, arg):
        if event == "line" and frame.f_lineno == _line:
            _state["count"] += 1
            hit = {"n": _state["count"], "func": frame.f_code.co_name, "vals": _values(frame)}
            if len(_state["first"]) < _first:
                _state["first"].append(hit)
                _write(force=True)
            else:
                _state["last"] = (_state["last"] + [hit])[-_last:]
                _write()
        return _local

    def _global(frame, event, arg):
        if event == "call" and os.path.normcase(os.path.abspath(frame.f_code.co_filename)) == _file:
            return _local
        return None

    import atexit
    atexit.register(lambda: _write(force=True))
    sys.settrace(_global)
    threading.settrace(_global)
'''


def _render_hits(rel: str, line: int, data: dict, exprs: list[str], command: str) -> str:
    count = int(data.get("count") or 0)
    what = ", ".join(exprs) if exprs else "biến cục bộ"
    head = f"trace {rel}:{line} [{what}] khi chạy `{command}`"
    if not count:
        return (f"{head}\nDòng {line} KHÔNG chạy lần nào: lệnh này không đi qua đoạn code đó (hoặc dòng không phải "
                "câu lệnh: chọn dòng có code thật bên trong hàm).")
    hits = [*(data.get("first") or []), *(data.get("last") or [])]
    kept = len(hits)
    lines = [head, f"Dòng {line} chạy {count} lần" + (f" (ghi {kept} lần: đầu và cuối)" if count > kept else "")
             + "; giá trị NGAY TRƯỚC khi dòng đó chạy:"]
    previous = 0
    for hit in hits:
        if hit.get("n", 0) - previous > 1 and previous:
            lines.append(f"… (bỏ qua {hit['n'] - previous - 1} lần)")
        previous = hit.get("n", 0)
        values = " · ".join(f"{k}={v}" for k, v in (hit.get("vals") or {}).items()) or "(không có biến đơn giản)"
        func = f" {hit['func']}()" if hit.get("func") and hit["func"] != "<module>" else ""
        lines.append(f"#{hit.get('n')}{func}: {values}")
    return "\n".join(lines)


def _command_for(root: Path, command: str, settings):
    """(Command, label): the model's command (auto tier only) or the project's tests / its entry program."""
    from .checks import test_command
    from .commands import AUTO, classify_command
    from .tools import has_pytest

    if not command.strip():
        if has_pytest(root):
            command = "python -m pytest -q -x"
        elif argv := test_command(root):
            command = " ".join([Path(argv[0]).stem, *argv[1:]])
        else:
            raise ValueError("trace cần lệnh chạy trong path, vd `python main.py` hoặc `npm test`")
    cmd = classify_command(command, root)
    if cmd.tier != AUTO:
        raise ValueError(f"trace chỉ chạy lệnh chạy thử/test có sẵn ({cmd.reason or 'cần hỏi người dùng'})")
    return cmd


def _only_known_code() -> None:
    from . import gate
    if gate.drafting():
        raise ValueError("code vừa sửa chưa được người dùng xem nên chỉ chạy trong sandbox, trace không dùng được ở đó: dùng run_tests hoặc run")


def trace_python(root: Path, rel: str, line: int, exprs: list[str], command: str, settings) -> str:
    from .commands import _env, argv_for, run_process

    _only_known_code()
    cmd = _command_for(root, command, settings)
    argv, why = argv_for(cmd, root, settings.python_path)
    if argv is None:
        raise ValueError(f"không chạy được lệnh: {why}")
    with tempfile.TemporaryDirectory(prefix="hub-trace-") as folder:
        Path(folder, "sitecustomize.py").write_text(SITECUSTOMIZE, encoding="utf-8")
        out = Path(folder, "hits.json")
        env = _env(cmd.kind)
        env["PYTHONPATH"] = os.pathsep.join([folder, *([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])])
        env["HUB_TRACE_SPEC"] = json.dumps({"file": str((root / rel).resolve()), "line": line, "exprs": exprs,
                                            "out": str(out), "first": FIRST_HITS, "last": LAST_HITS, "cap": VALUE_CAP})
        timeout = cmd.timeout or settings.command_timeout
        code, output, seconds = run_process(argv, root, timeout, env)
        try:
            data = json.loads(out.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
    text = _render_hits(rel, line, data, exprs, cmd.text)
    status = "đã tự dừng sau " + f"{int(seconds)}s" if code is None else f"mã thoát {code}"
    return f"{text}\nKết quả lệnh ({status}):\n{output[-OUTPUT_TAIL:] or '(không có output)'}"


# ----------------------------------------------------------------------------- other languages (in a shadow copy)
def print_line(lang: str, exprs: list[str], indent: str) -> str:
    if lang == "js":
        fields = ", ".join(f"{json.dumps(e)}: ({e})" for e in exprs)
        return (f'{indent}try {{ console.log("{MARK} " + JSON.stringify({{{fields}}})) }} '
                f'catch (e) {{ console.log("{MARK} <không in được: " + e + ">") }}')
    labels = " ".join(f"{e}=%+v" for e in exprs)
    if lang == "go":
        return f'{indent}fmt.Printf("{MARK} {labels}\\n", {", ".join(exprs)})'
    if lang == "rs":
        labels = " ".join(f"{e}={{:?}}" for e in exprs)
        return f'{indent}eprintln!("{MARK} {labels}", {", ".join(exprs)});'
    joined = ' + " " + '.join(f'"{e}=" + ({e})' for e in exprs)
    if lang == "cs":
        return f'{indent}System.Console.WriteLine("{MARK} " + {joined});'
    if lang == "java":
        return f'{indent}System.out.println("{MARK} " + {joined});'
    if lang == "kt":
        return f'{indent}println("{MARK} " + {joined})'
    raise ValueError("trace chưa hỗ trợ ngôn ngữ này")


def _add_go_fmt(text: str) -> str:
    if re.search(r'^\s*"fmt"\s*$|^import\s+"fmt"', text, re.MULTILINE):
        return text
    if m := re.search(r"^import\s*\(\s*$", text, re.MULTILINE):
        return text[:m.end()] + '\n\t"fmt"' + text[m.end():]
    if m := re.search(r"^package\s+\w+\s*$", text, re.MULTILINE):
        return text[:m.end()] + '\n\nimport "fmt"' + text[m.end():]
    return text


def instrument(text: str, line: int, lang: str, exprs: list[str]) -> str:
    lines = text.split("\n")
    if not 1 <= line <= len(lines):
        raise ValueError(f"file chỉ có {len(lines)} dòng")
    target = lines[line - 1]
    indent = target[: len(target) - len(target.lstrip())]
    lines.insert(line - 1, print_line(lang, exprs, indent))
    out = "\n".join(lines)
    return _add_go_fmt(out) if lang == "go" else out


def trace_other(root: Path, rel: str, line: int, lang: str, exprs: list[str], command: str, settings) -> str:
    from .commands import _env, argv_for, run_process
    from .shadow import Shadow, ShadowError

    _only_known_code()
    if not exprs:
        raise ValueError("trace ngoài Python cần biểu thức cần in trong pattern, vd `score, player.x`")
    bad = [e for e in exprs if not _OTHER_EXPR.match(e)]
    if bad:
        raise ValueError(f"chỉ in được tên biến / thuộc tính / chỉ số (không gọi hàm): {', '.join(bad[:3])}")
    cmd = _command_for(root, command, settings)
    original = (root / rel).read_text(encoding="utf-8", errors="replace")
    try:
        with Shadow(root) as sh:
            sh.write(rel, instrument(original, line, lang, exprs))
            argv, why = argv_for(cmd, sh.root, settings.python_path)
            if argv is None:
                raise ValueError(f"không chạy được lệnh: {why}")
            code, output, seconds = run_process(argv, sh.root, cmd.timeout or settings.command_timeout,
                                                sh.env(_env(cmd.kind)))
            output = sh.clean_output(output)
    except ShadowError as exc:
        raise ValueError(str(exc)) from None
    printed = [ln.strip()[len(MARK):].strip() for ln in output.splitlines() if ln.strip().startswith(MARK)]
    head = f"trace {rel}:{line} [{', '.join(exprs)}] khi chạy `{cmd.text}` (dòng in tạm chèn trong bản sao dự án)"
    if printed:
        kept = printed[:FIRST_HITS] + (["…"] if len(printed) > FIRST_HITS + LAST_HITS else []) \
            + printed[max(FIRST_HITS, len(printed) - LAST_HITS):]
        body = f"Dòng {line} chạy {len(printed)} lần; giá trị NGAY TRƯỚC khi dòng đó chạy:\n" + "\n".join(
            f"#{i + 1}: {v}" if v != "…" else v for i, v in enumerate(kept))
    elif code is None:                                      # stopped at the deadline: that proves nothing about the line
        body = (f"Không có dòng nào được in, nhưng chương trình bị dừng vì hết giờ: có thể nó chưa tới dòng {line} hoặc khởi động quá chậm. "
                "Chưa kết luận được dòng này có chạy hay không.")
    else:
        body = (f"Không có dòng nào được in: dòng {line} không chạy với lệnh này, hoặc dòng in chèn vào làm hỏng code "
                "(xem lỗi biên dịch bên dưới: chọn dòng là một câu lệnh hoàn chỉnh).")
    status = f"đã tự dừng sau {int(seconds)}s" if code is None else f"mã thoát {code}"
    rest = "\n".join(ln for ln in output.splitlines() if not ln.strip().startswith(MARK))
    return f"{head}\n{body}\nKết quả lệnh ({status}):\n{rest[-OUTPUT_TAIL:] or '(không có output)'}"


def tool_trace(root: Path, path: str, line: int, pattern: str, command: str, settings) -> str:
    from .security import check_read, normalize_rel
    from .symbols import language

    if not settings.auto_run_tests:
        raise ValueError("auto_run_tests=false: người dùng tắt chạy chương trình")
    rel = normalize_rel(path)
    target = check_read(root, rel)
    if not target.is_file():
        raise ValueError(f"không phải file: {rel}")
    if line <= 0:
        raise ValueError("trace cần số dòng trong start")
    exprs = split_exprs(pattern)
    lang = language(rel)
    if lang == "py":
        return trace_python(Path(root), rel, line, [check_python_expr(e) for e in exprs], command, settings)
    if lang in {"js", "go", "rs", "cs", "java", "kt"}:
        return trace_other(Path(root), rel, line, lang, exprs, command, settings)
    raise ValueError("trace hỗ trợ Python, JS/TS, Go, Rust, C#, Java, Kotlin")
