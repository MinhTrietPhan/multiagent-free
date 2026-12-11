"""Automatic checks for non-Python projects: only the tools the project already uses and has installed.

After a patch Python picks, from the changed files and the project's own config (0 LLM requests):

* TypeScript: ``tsc --noEmit`` from the project's ``node_modules`` when there is a ``tsconfig.json``.
* JavaScript without TypeScript: ``node --check`` on each changed script (syntax only).
* ESLint from ``node_modules`` on the changed files when the project has an ESLint config.
* ``npm test`` when ``package.json`` has a real test script (not the npm placeholder, not a watcher).
* Go: ``go vet ./...`` (compiles everything) and ``go test ./...`` when there are ``_test.go`` files.
* Rust: ``cargo check --all-targets``.  C#: ``dotnet build``.

Nothing is downloaded (no ``npx`` fetches): a tool that is not installed is simply not run. Every argv
built here is re-checked against ``is_allowed_check`` before it runs.

Whole-project checks (tsc, go vet, cargo, dotnet) also report errors that existed before the patch.
``unrelated_failure`` tells those apart: errors only in files the patch neither touched nor references
do not start a repair round (they are shown as a note instead), so a legacy project with old type errors
does not burn requests on fixes nobody asked for.
"""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path, PurePosixPath, PureWindowsPath

JS_EXTS = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts", ".vue", ".svelte")
TS_EXTS = (".ts", ".tsx", ".mts", ".cts", ".vue")
TSC = "node_modules/typescript/bin/tsc"
ESLINT = "node_modules/eslint/bin/eslint.js"
TSC_ARGS = [TSC, "--noEmit", "--pretty", "false", "-p", "tsconfig.json"]
ESLINT_CONFIGS = ("eslint.config.js", "eslint.config.mjs", "eslint.config.cjs", "eslint.config.ts", ".eslintrc",
                  ".eslintrc.js", ".eslintrc.cjs", ".eslintrc.json", ".eslintrc.yml", ".eslintrc.yaml")
MAX_NODE_CHECK_FILES = 10
NPM_PLACEHOLDER = "no test specified"
_FILE_ARG = re.compile(r"^[\w./@+-]+$")
# path(line,col) [tsc, dotnet] · path:line[:col] [go, eslint unix, node] · --> path:line:col [cargo]
_ERROR_PATH = re.compile(r"(?P<path>(?:[A-Za-z]:)?[\w./\\@+-]+\.(?:ts|tsx|mts|cts|js|jsx|mjs|cjs|vue|svelte|go|rs|cs))"
                         r"(?:\(\d+,\d+\)|:\d+)")
# checks whose failures may predate the patch (whole project); per-file checks are always "ours"
WHOLE_PROJECT = ("tsc", "go vet", "go test", "cargo check", "dotnet build")


def _safe_file(arg: str) -> bool:
    if not arg or arg.startswith(("-", "/", "\\", "~")) or ":" in arg or not _FILE_ARG.match(arg):
        return False
    return not any(".." in p.parts for p in (PurePosixPath(arg), PureWindowsPath(arg)))


def which(program: str) -> str | None:
    return shutil.which(program)


def package_json(root: Path) -> dict:
    try:
        data = json.loads((Path(root) / "package.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def npm_scripts(root: Path) -> dict[str, str]:
    scripts = package_json(root).get("scripts")
    return {str(k): str(v) for k, v in scripts.items()} if isinstance(scripts, dict) else {}


def real_test_script(root: Path) -> bool:
    script = npm_scripts(root).get("test", "")
    return bool(script) and NPM_PLACEHOLDER not in script and "--watch" not in script


def has_eslint_config(root: Path) -> bool:
    root = Path(root)
    return any((root / name).is_file() for name in ESLINT_CONFIGS) or "eslintConfig" in package_json(root)


def _esm_package(root: Path) -> bool:
    return package_json(root).get("type") == "module"


def _node_checkable(root: Path, rel: str) -> bool:
    """`node --check` parses .js as CommonJS unless the package is ESM: skip files it would misread."""
    if rel.endswith((".mjs", ".cjs")):
        return True
    if not rel.endswith(".js"):
        return False
    if _esm_package(root):
        return True
    try:
        text = (Path(root) / rel).read_text(encoding="utf-8", errors="ignore")[:200_000]
    except OSError:
        return False
    return not re.search(r"^\s*(?:import\s|export\s)", text, re.MULTILINE)


def _has_files(root: Path, pattern: str, limit: int = 2000) -> bool:
    for count, _path in enumerate(Path(root).rglob(pattern)):
        if "node_modules" not in _path.parts and "vendor" not in _path.parts:
            return True
        if count > limit:
            break
    return False


def language_checks(root: Path, changed: list[str]) -> list[list[str]]:
    """argv lists (absolute program path first) for the non-Python files of a patch."""
    root = Path(root)
    changed = [c.replace("\\", "/") for c in changed]
    commands: list[list[str]] = []
    js = [c for c in changed if c.endswith(JS_EXTS)]
    node = which("node") if js else None
    if js and node:
        if (root / "tsconfig.json").is_file() and (root / TSC).is_file():
            commands.append([node, *TSC_ARGS])
        else:
            files = [c for c in js if _safe_file(c) and _node_checkable(root, c)][:MAX_NODE_CHECK_FILES]
            commands += [[node, "--check", rel] for rel in files]
        lintable = [c for c in js if _safe_file(c)]
        if lintable and has_eslint_config(root) and (root / ESLINT).is_file():
            commands.append([node, ESLINT, *lintable])
        npm = which("npm")
        if npm and real_test_script(root) and (root / "node_modules").is_dir():
            commands.append([npm, "test"])
    if any(c.endswith(".go") for c in changed) and (root / "go.mod").is_file() and (go := which("go")):
        commands.append([go, "vet", "./..."])
        if _has_files(root, "*_test.go"):
            commands.append([go, "test", "./..."])
    if any(c.endswith(".rs") for c in changed) and (root / "Cargo.toml").is_file() and (cargo := which("cargo")):
        commands.append([cargo, "check", "--quiet", "--all-targets"])
    if any(c.endswith(".cs") for c in changed) and (dotnet := which("dotnet")) \
            and (any(root.glob("*.csproj")) or any(root.glob("*.sln"))):
        commands.append([dotnet, "build", "--nologo", "-v", "q"])
    return commands


def test_command(root: Path) -> list[str] | None:
    """The project's own test command for a non-pytest project (the `run_tests` tool), or None."""
    root = Path(root)
    if (root / "go.mod").is_file() and (go := which("go")):
        return [go, "test", "./..."]
    if (root / "Cargo.toml").is_file() and (cargo := which("cargo")):
        return [cargo, "test", "--quiet"]
    if real_test_script(root) and (root / "node_modules").is_dir() and (npm := which("npm")):
        return [npm, "test"]
    if (any(root.glob("*.csproj")) or any(root.glob("*.sln"))) and (dotnet := which("dotnet")):
        return [dotnet, "test", "--nologo"]
    return None


def _program(argv0: str) -> str:
    name = re.split(r"[\\/]", str(argv0))[-1].casefold()
    for ext in (".exe", ".cmd", ".bat"):
        if name.endswith(ext):
            name = name[: -len(ext)]
    return name


def is_allowed_check(argv: list[str]) -> bool:
    """Allowlist for the argv shapes `language_checks` / `test_command` build (nothing else)."""
    if not argv:
        return False
    program, rest = _program(argv[0]), list(argv[1:])
    if program == "node":
        if rest == TSC_ARGS:
            return True
        if rest[:1] == [ESLINT]:
            return len(rest) > 1 and all(_safe_file(a) for a in rest[1:])
        return len(rest) == 2 and rest[0] == "--check" and _safe_file(rest[1])
    allowed = {
        "npm": (["test"],),
        "go": (["vet", "./..."], ["test", "./..."]),
        "cargo": (["check", "--quiet", "--all-targets"], ["test", "--quiet"]),
        "dotnet": (["build", "--nologo", "-v", "q"], ["test", "--nologo"]),
    }
    return rest in [list(shape) for shape in allowed.get(program, ())]


def display(argv: list[str]) -> str:
    """Readable form of a non-Python check."""
    program, rest = _program(argv[0]), list(argv[1:])
    if program == "node" and rest[:1] == [TSC]:
        return "tsc --noEmit"
    if program == "node" and rest[:1] == [ESLINT]:
        files = rest[1:]
        shown = files[:3] + ([f"... (+{len(files) - 3} file)"] if len(files) > 3 else [])
        return " ".join(["eslint", *shown])
    return " ".join([program, *rest])


def _rel(path: str, root: Path) -> str:
    value = path.replace("\\", "/")
    base = str(Path(root).resolve()).replace("\\", "/").rstrip("/") + "/"
    if value.casefold().startswith(base.casefold()):
        value = value[len(base):]
    while value.startswith("./"):
        value = value[2:]
    return value


def error_files(output: str, root: Path) -> set[str]:
    return {_rel(m.group("path"), root) for m in _ERROR_PATH.finditer(output or "")}


def unrelated_failure(label: str, output: str, root: Path, changed: list[str]) -> list[str] | None:
    """Files with errors when NONE of them is a changed file or mentions one (old errors); else None."""
    if not changed or not label.startswith(WHOLE_PROJECT):
        return None
    files = error_files(output, root)
    if not files:
        return None
    changed_set = {c.replace("\\", "/") for c in changed}
    if files & changed_set:
        return None
    stems = {Path(c).stem for c in changed_set if len(Path(c).stem) >= 3}
    for rel in files:
        try:
            text = (Path(root) / rel).read_text(encoding="utf-8", errors="ignore")[:300_000]
        except OSError:
            continue
        if any(re.search(rf"\b{re.escape(stem)}\b", text) for stem in stems):
            return None              # the broken file uses something the patch changed: our error
    return sorted(files)
