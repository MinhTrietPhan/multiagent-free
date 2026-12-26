"""Tests that pass whatever the code does, and code that only knows the answers of its tests (0 requests).

"assertIsInstance(result, tuple)" is green for a wrong date too, so "đã viết test, tất cả đều qua" said nothing. The new
tests of a draft are read by code: a test must compare with a value. When most of a file only looks at types, the draft goes
back once.

The other way round, "if year == 2024 and month == 2 and day == 10: return (1, 1, 2024)" makes honest tests green while every
other date is wrong: branches that hold the very inputs and results of the tests are found too.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

from ...schedules import fold
from .tools import _is_test_file

NOTE = "Bản nháp có test không kiểm tra kết quả: đã yêu cầu viết lại"
UNTESTED = "Bản nháp có test không gọi tới hàm chính: đã yêu cầu thêm"
COPIED = "Bản nháp làm giả kết quả (chép đáp án của test hoặc tự ghi là giả lập): đã yêu cầu viết thật"
_WEAK = {"assertIsInstance", "assertIsNotNone", "assertNotIsInstance"}
_KINDS = {"isinstance", "callable", "hasattr", "type", "issubclass"}


def _value(node: ast.AST) -> bool:
    """This condition can fail for a wrong result, not only for a wrong type."""
    if isinstance(node, ast.BoolOp):
        return any(map(_value, node.values))
    if isinstance(node, ast.UnaryOp):
        return _value(node.operand)
    if isinstance(node, ast.Constant):
        return False
    if isinstance(node, ast.Call):
        return not (isinstance(node.func, ast.Name) and node.func.id in _KINDS)
    if isinstance(node, ast.Compare):
        if all(isinstance(c, ast.Constant) and c.value is None for c in node.comparators):
            return isinstance(node.ops[0], ast.Is)                   # "is None" is a result, "is not None" is hardly one
        return not (isinstance(node.left, ast.Call) and isinstance(node.left.func, ast.Name) and node.left.func.id == "type")
    return True


def _checks(test: ast.AST) -> bool:
    for node in ast.walk(test):
        if isinstance(node, ast.Assert) and _value(node.test):
            return True
        if isinstance(node, ast.Call):
            name = node.func.attr if isinstance(node.func, ast.Attribute) else node.func.id if isinstance(node.func, ast.Name) else ""
            if name in {"assertTrue", "assertFalse"}:
                if node.args and _value(node.args[0]):
                    return True
            elif name.startswith("assert") and name not in _WEAK or name in {"raises", "fail", "expect", "check"}:
                return True
    return False


def _fixed(node: ast.AST) -> list | None:
    """The values written in this expression when nothing in it is computed: 3, (1, 2), date(2024, 2, 10); else None."""
    if isinstance(node, ast.Constant):
        return [node.value]
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub) and isinstance(node.operand, ast.Constant) and isinstance(node.operand.value, (int, float)):
        return [-node.operand.value]
    inside = node.elts if isinstance(node, (ast.Tuple, ast.List)) else node.values if isinstance(node, ast.Dict) \
        else [*node.args, *(k.value for k in node.keywords)] if isinstance(node, ast.Call) else None
    if not inside:
        return None
    parts = [_fixed(n) for n in inside]
    return None if None in parts else [x for part in parts for x in part]


def _telling(given: list) -> bool:
    """An input nobody writes by chance: two values, or a text such as "2024-02-10". `n == 0` is an ordinary special case."""
    return len(given) >= 2 or bool(given) and isinstance(given[0], str) and len(re.findall(r"\d+", given[0])) >= 2


def _known_answers(tree: ast.AST) -> list[list]:
    """The inputs whose result stands ready in the code: an `if`, a `case` or a table entry with a fixed result."""
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and len(node.body) == 1 and isinstance(node.body[0], ast.Return) and node.body[0].value is not None:
            parts = node.test.values if isinstance(node.test, ast.BoolOp) and isinstance(node.test.op, ast.And) else [node.test]
            if _fixed(node.body[0].value) and all(isinstance(p, ast.Compare) and len(p.ops) == 1 and isinstance(p.ops[0], ast.Eq) for p in parts):
                given = [_fixed(p.comparators[0]) for p in parts]
                found.append([] if None in given else [x for g in given for x in g])
        elif isinstance(node, ast.match_case) and len(node.body) == 1 and isinstance(node.body[0], ast.Return) and node.body[0].value is not None and _fixed(node.body[0].value):
            found.append([n.value.value for n in ast.walk(node.pattern) if isinstance(n, ast.MatchValue) and isinstance(n.value, ast.Constant)])
        elif isinstance(node, ast.Dict):
            found += [_fixed(key) or [] for key, value in zip(node.keys, node.values) if key is not None and _fixed(value)]
    return [given for given in found if _telling(given)]


def _numbers_of(node: ast.AST) -> list:
    return [n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and not isinstance(n.value, bool)]


def copied_answers(root: Path, changes: list[dict]) -> str:
    """Two or more cases of the tests that the code answers from a list instead of working them out; '' = none."""
    tests = [c["new_text"] for c in changes if _is_test_file(c["path"])]
    tests += [p.read_text(encoding="utf-8", errors="replace") for p in [*Path(root).glob("tests/**/test_*.py"), *Path(root).glob("test_*.py")][:100]]
    cases = [_numbers_of(node) for text in tests for test in tests_in(text) for node in ast.walk(test) if isinstance(node, (ast.Assert, ast.Call, ast.Tuple))]
    said = []
    for change in changes:
        if not change["path"].endswith(".py") or _is_test_file(change["path"]):
            continue
        try:
            answers = _known_answers(ast.parse(change["new_text"]))
        except SyntaxError:
            continue
        hit = [given for given in answers if any(all(x in case for x in given) for case in cases)]
        if len(hit) >= 2 and len(hit) * 2 >= len(answers):               # a real table (tax rates, holidays) holds far more than the tests ask
            said.append(f"{change['path']} (đầu vào {', '.join('/'.join(map(str, g)) for g in hit[:3])})")
    return "Code chép sẵn đáp án của test: " + "; ".join(said) if said else ""


_ROUGH = re.compile(r"\b(?:uoc (?:luong|tinh)|xap xi|gan dung|tuong doi (?:chuan|chinh xac|don gian)|gia lap|minh hoa|dummy|stub|tam thoi|don gian hoa|simplified|placeholder|approximat\w+|not accurate|todo)\b")


_FAKE = re.compile(r"\b(?:gia lap|placeholder|dummy|du lieu gia|ket qua gia|minh hoa|tra ve (?:tam|mau)|for demo\w*|fake|stub)\b")


def faked(rough: str, request: str) -> bool:
    """The comment does not say "roughly right" but "not real": such a draft is written again once."""
    quoted = re.search(r"«(.*)»", rough)
    return bool(quoted and _FAKE.search(fold(quoted[1]))) and not _FAKE.search(fold(request))


def admits(changes: list[dict], request: str = "") -> str:
    """What the new code itself says about being only roughly right (its comments), so "hoàn tất" does not hide it; '' = nothing."""
    if _ROUGH.search(fold(request)):                                     # asked for an estimate: that is what it is
        return ""
    said_all = []
    for change in changes:
        if _is_test_file(change["path"]) or not change["path"].endswith((".py", ".js", ".ts", ".jsx", ".tsx", ".go", ".rs", ".java", ".cs")):
            continue
        for line in str(change.get("diff") or "").splitlines():
            said = re.search(r"(?:#|//)\s*(.+)", line) if line.startswith("+") and not line.startswith("+++") else None
            if said and _ROUGH.search(fold(said.group(1))):
                said_all.append((said.group(1).strip()[:140], change["path"]))
    if not said_all:
        return ""
    said, path = next((s for s in said_all if _FAKE.search(fold(s[0]))), said_all[0])          # the worst of them is the one to show
    return f"Chính code ghi là chỉ làm gần đúng hoặc chưa đầy đủ: «{said}» ({path}). Nên thử với vài đầu vào khác trước khi dùng."


def tests_in(text: str) -> list[ast.AST]:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    return [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test")]


def _names(tree: ast.AST) -> set[str]:
    """Every name this code uses (an import alone is no use), under the name it has at home."""
    real = {a.asname: a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names if a.asname}
    used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} | {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    return used | {real[n] for n in used if n in real}


def _defs(text: str) -> dict[str, ast.AST]:
    try:
        return {n.name: n for n in ast.parse(text).body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
    except SyntaxError:
        return {}


def untested(root: Path, changes: list[dict]) -> str:
    """The new function the others are there for is never called by the new tests: "all green" is about its helpers only. '' = it is."""
    tests = [c["new_text"] for c in changes if _is_test_file(c["path"]) and c["path"].endswith(".py")]
    if not tests:
        return ""
    tests += [p.read_text(encoding="utf-8", errors="replace") for p in [*Path(root).glob("tests/**/test_*.py"), *Path(root).glob("test_*.py")][:100]]
    where, uses, fresh = {}, {}, set()
    for change in changes:
        if not change["path"].endswith(".py") or _is_test_file(change["path"]):
            continue
        if any(Path(change["path"]).name in text for text in tests):         # run as a program by the tests
            return ""
        there = Path(root) / change["path"]
        before = _defs(there.read_text(encoding="utf-8", errors="replace")) if there.is_file() else {}
        for name, node in _defs(change["new_text"]).items():
            where[name], uses[name] = change["path"], _names(node) - {name}
            screen = node.decorator_list or name in {"main", "run", "cli"} or uses[name] & {"input", "argparse"}
            if name not in before and not name.startswith("_") and not screen:
                fresh.add(name)
    outside = {n for n in uses if n in {"main", "run", "cli"}}                # what the program's start calls is still a main function
    called = set().union(*(names for name, names in uses.items() if name not in outside)) if uses else set()
    tops = [n for n in fresh if n not in called]
    if not tops:
        return ""

    def reach(name: str) -> int:
        seen, todo = {name}, [name]
        while todo:
            new = (uses[todo.pop()] & uses.keys()) - seen
            seen, todo = seen | new, [*todo, *new]
        return len(seen)
    most = max(map(reach, tops))
    tested = set()
    for text in tests:
        try:
            tested |= _names(ast.parse(text))
        except SyntaxError:
            return ""
    main = sorted(n for n in tops if reach(n) == most)
    if any(n in tested for n in main):
        return ""
    return f"Test chưa gọi tới {', '.join(main[:3])} ({where[main[0]]}): đó là hàm chính, test hiện có chỉ thử phần khác nên hàm chính sai vẫn xanh"


def empty_tests(root: Path, changes: list[dict]) -> str:
    """What is wrong with the new tests of a draft; '' when they compare results."""
    said = []
    for change in changes:
        if not _is_test_file(change["path"]):
            continue
        there = Path(root) / change["path"]
        before = {ast.dump(t) for t in tests_in(there.read_text(encoding="utf-8", errors="replace") if there.is_file() else "")}
        new = [t for t in tests_in(change["new_text"]) if ast.dump(t) not in before]
        bad = [t.name for t in new if not _checks(t)]
        if bad and len(bad) * 2 >= len(new):
            said.append(f"{change['path']}: {', '.join(bad[:5])}")
    return ("Các test này không kiểm tra kết quả (chỉ xem kiểu dữ liệu, hoặc không assert gì) nên code sai vẫn qua: " + "; ".join(said)
            + ". Viết lại: mỗi test so sánh với giá trị đúng đã biết chắc (tính tay, hoặc lấy từ nguồn), có cả trường hợp biên.") if said else ""
