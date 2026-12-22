"""An error the hub lives with leaves one line, without secrets, and never breaks anything itself."""
import ast
from pathlib import Path

import pytest
from hub import faults, updater


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(faults, "_told", {})


def fail(text):
    try:
        raise ValueError(text)
    except ValueError:
        faults.swallowed()


def test_one_line_with_the_place_and_no_secret():
    fail("https://api.telegram.org/bot1234567890:AAH" + "x9Kq2LmPz7RtVbNc4WsYd8FgHj5" + "aQeR/getMe failed\nsecond line")
    [line] = faults.today()
    assert "test_faults:fail:" in line and "ValueError" in line and "second line" in line and "x9Kq2LmPz7Rt" not in line


def test_the_same_error_again_is_not_repeated(monkeypatch):
    for _ in range(5):
        fail("x")
    assert len(faults.today()) == 1
    monkeypatch.setattr(faults, "EVERY", 0.0)
    fail("x")
    assert len(faults.today()) == 2


def test_it_never_raises(monkeypatch, capsys):
    faults.swallowed()                                     # no error being handled
    monkeypatch.setattr(faults, "path", lambda: 1 / 0)
    fail("x")
    assert capsys.readouterr() == ("", "")


def test_the_log_does_not_grow_for_ever(monkeypatch):
    monkeypatch.setattr(faults, "MAX_BYTES", 10)
    monkeypatch.setattr(faults, "EVERY", 0.0)
    fail("first")
    fail("second")
    assert "second" in faults.path().read_text(encoding="utf-8") and "first" in faults.path().with_suffix(".log.1").read_text(encoding="utf-8")


def test_no_broad_except_is_silent():
    """``except Exception`` must use the error, log it, raise, or call swallowed()."""
    silent = []
    for path in Path(faults.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ExceptHandler) and (node.type is None or ast.unparse(node.type) in {"Exception", "BaseException"}):
                body = ast.unparse(ast.Module(node.body, []))
                if not (node.name and node.name in body or any(word in body for word in ("swallowed()", "LOGGER", "logger", "raise"))):
                    silent.append(f"{path.name}:{node.lineno}")
    assert [s for s in silent if not s.startswith("faults.py")] == []


def test_pins_are_exact():
    lines = [x for x in (Path(updater.__file__).parents[2] / "constraints.txt").read_text(encoding="utf-8").splitlines() if x and x[0] != "#"]
    assert len(lines) > 90 and all("==" in x for x in lines)
