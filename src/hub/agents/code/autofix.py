"""Repairs that cost no Gemini request.

* `lint_fixes`: when `ruff check` or `eslint` fails on the files a patch just changed, run the same tool
  with `--fix` on those files first. Python reads the result and restores the originals, so the caller
  applies it like any patch (backup, manifest, `/undo`). Only the files of the failing check are touched.
* `failure_signature`: a normalized fingerprint of a failure. A repair that ends with the same
  fingerprint as the failure it was meant to fix made no progress: the repair loop stops there instead
  of spending the rest of the request budget on the same error.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from ...progress import report as progress
from . import gate
from .checks import ESLINT, _program, _safe_file
from .security import _safe_arg

# Lines that carry the error itself (not the surrounding source or progress output)
_ERROR_LINE = re.compile(
    r"^(?:E\s+\S|FAILED\b|ERROR\b|error\b|fatal\b)"          # pytest "E ..." / summaries, compilers, git
    r"|\b[\w.]*(?:Error|Exception|Exit)\b\s*:"               # NameError: …, AssertionError: …
    r"|\berror(?:\[\w+\])?\s*:|\berror\s+TS\d+|\b[A-Z]{1,4}\d{3,4}\b"   # rustc/eslint/go, tsc, ruff codes
    r"|\bpanic(?:ked)?\b|\bnot (?:defined|found)\b|\bundefined\b|\bcannot\b|\bexpected\b",
    re.IGNORECASE)
_NOISE = ((re.compile(r"0x[0-9a-f]+", re.IGNORECASE), "0x"), (re.compile(r"\d+(?:\.\d+)?"), "#"),
          (re.compile(r"\s+"), " "))


def _normalize(line: str) -> str:
    for pattern, repl in _NOISE:
        line = pattern.sub(repl, line)
    return line.strip()


def failure_signature(text: str) -> str:
    """Same failure -> same value, whatever moved by a few lines or ran a little faster; '' for no output."""
    lines = [l.strip() for l in (text or "").splitlines()]
    lines = [l for l in lines if l and not l.startswith("$ ")]        # "$ <command>" headers of summarize_failures
    picked = [_normalize(l) for l in lines if _ERROR_LINE.search(l)] or [_normalize(l) for l in lines[-5:]]
    picked = sorted({l for l in picked if l})
    return hashlib.sha1("\n".join(picked).encode("utf-8")).hexdigest()[:16] if picked else ""


def failure_key(text: str) -> str:
    """What stopped the program, to tell "the next error" from "the same one in other words": a crash is its message, a wrong
    result is the test that found it (its message changes with every wrong attempt)."""
    text = text or ""
    tests = sorted(set(re.findall(r"^FAILED (\S+)", text, re.MULTILINE)))
    if re.search(r"AssertionError|^E\s+assert\b", text, re.MULTILINE):
        return "assert " + " ".join(tests or sorted(set(re.findall(r"^AssertionError.*|line \d+, in ([^\s^]+)", text, re.MULTILINE))))
    return failure_signature(text)


# ----------------------------------------------------------------------------- lint --fix
def fix_command(argv: list[str], python: str) -> list[str] | None:
    """The `--fix` twin of a ruff/eslint check built by plan_checks, or None."""
    if len(argv) > 4 and argv[0] == python and argv[1:4] == ["-m", "ruff", "check"]:
        return [python, "-m", "ruff", "check", "--fix", "--no-cache", *argv[4:]]
    if len(argv) > 2 and _program(argv[0]) == "node" and argv[1] == ESLINT:
        return [argv[0], ESLINT, "--fix", *argv[2:]]
    return None


def is_allowed_fix(argv: list[str], python: str) -> bool:
    """Exactly the two shapes `fix_command` builds, on relative files inside the project."""
    if len(argv) > 6 and argv[0] == python and argv[1:6] == ["-m", "ruff", "check", "--fix", "--no-cache"]:
        return all(_safe_arg(a) for a in argv[6:])
    if len(argv) > 3 and _program(argv[0]) == "node" and argv[1:3] == [ESLINT, "--fix"]:
        return all(_safe_file(a) for a in argv[3:])
    return False


def _files(argv: list[str]) -> list[str]:
    return argv[6:] if "ruff" in argv[:4] else argv[3:]


def lint_fixes(root: Path, plan: list[list[str]], results: list[dict], python: str, timeout: int, budget,
               display, env: dict) -> tuple[dict[str, str], list[str]]:
    """Run `--fix` for every FAILED lint check. Returns ({path: fixed text}, labels of the fixers that changed
    something). The files on disk are put back as they were: the caller applies the texts as a patch."""
    root = Path(root).resolve()
    failed = {r["cmd"] for r in results if not r.get("ok")}
    fixed: dict[str, str] = {}
    labels: list[str] = []
    for argv in plan:
        if display(argv) not in failed:
            continue
        fix = fix_command(argv, python)
        if not fix or not is_allowed_fix(fix, python) or not budget.try_spend():
            continue
        files = [f for f in _files(fix) if (root / f).is_file()]
        before = {f: (root / f).read_bytes() for f in files}
        label = "ruff --fix" if "ruff" in fix[:4] else "eslint --fix"
        progress(f"Tự sửa lỗi lint: {label}")
        try:
            gate.execute(fix, root, timeout, env)
        except OSError:
            pass
        changed = False
        for rel, data in before.items():
            target = root / rel
            try:
                after = target.read_bytes()
            except OSError:
                after = None
            if after is not None and after != data:
                fixed[rel] = after.decode("utf-8", errors="replace").replace("\r\n", "\n")
                changed = True
            if after != data:
                target.write_bytes(data)            # restore: the caller applies it with backup + manifest
        if changed:
            labels.append(label)
    return fixed, labels
