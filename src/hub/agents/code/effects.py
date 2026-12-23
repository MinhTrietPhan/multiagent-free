"""What a check command would do besides checking. Exploring runs checks before the user has approved anything, so a check that
rewrites files (`eslint --fix`, `jest -u`, an npm script that calls `prettier --write`) or starts a program of its
own choice (`go vet -vettool=…`) has to be asked about like any other command."""
from __future__ import annotations

import re
import shlex
from pathlib import Path

CHANGES = "sửa file của dự án"
OTHER = "chạy chương trình khác"
_SHORT = {"eslint": "o", "prettier": "w", "jest": "u", "vitest": "u"}                       # `-w`, also inside `-lw`
_LONG = {"eslint": {"fix", "fixtype", "outputfile", "init"}, "prettier": {"write"}, "mocha": set(),
         "jest": {"update", "updatesnapshot", "init", "outputfile"}, "vitest": {"update", "updatesnapshot", "outputfile"},
         "tsc": {"init", "generatetrace", "generatecpuprofile"}}
_ANY = {"fix", "write", "updatesnapshot", "updatesnapshots"}                                # a tool this file does not know
_ONLY_SHOWS = {"noemit", "v", "version", "h", "help", "all", "showconfig", "listfilesonly"}
_MANAGERS = {"npm", "pnpm", "yarn", "bun", "run-s", "run-p", "npm-run-all", "run-many"}
_MANAGER_OPTIONS = {"scriptshell", "nodeoptions", "prefix", "dir", "cwd", "c", "userconfig", "globalconfig"}
_GO_SWITCHES = {"race", "msan", "asan", "cover", "v", "x", "n", "a", "work", "trimpath", "linkshared", "modcacherw", "i", "json"}


def _key(arg: str) -> str:
    """`--update-snapshot=true` → "updatesnapshot"; "" when it is not a flag."""
    return arg.split("=", 1)[0].lstrip("-").replace("-", "").casefold() if arg.startswith("-") else ""


def tool_changes(tool: str, args: list[str], root: Path | None = None) -> str:
    """The reason to ask before `tool args`, or "". ``root``: also ask when tsc would write its output there."""
    long, short = _LONG.get(tool, _ANY), _SHORT.get(tool, "")
    for arg in args:
        if _key(arg) in long or short and re.fullmatch(rf"-[a-zA-Z]*{short}[a-zA-Z]*(?:=.*)?", arg):
            return f"{CHANGES} ({arg})"
    if tool == "tsc" and root is not None and not _checks_only(args, root):
        return f"{CHANGES} (ghi file .js đã biên dịch; thêm --noEmit để chỉ kiểm tra)"
    return ""


def _checks_only(args: list[str], root: Path) -> bool:
    for i, arg in enumerate(args):
        if _key(arg) in _ONLY_SHOWS:
            return args[i + 1:i + 2] != ["false"] and not arg.casefold().endswith("=false")
    if any(not a.startswith("-") or _key(a) in {"p", "project", "b", "build", "outdir", "outfile"} for a in args):
        return False                                       # other settings than the project's tsconfig.json
    try:
        text = (Path(root) / "tsconfig.json").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return bool(re.search(r'"noEmit"\s*:\s*true', re.sub(r"/\*.*?\*/|//[^\n]*", "", text, flags=re.DOTALL)))


def script_changes(scripts: dict[str, str], name: str, extra: list[str], seen: frozenset[str] = frozenset()) -> str:
    """The same for `npm run name -- extra`: what the script says, the scripts it calls, and its pre/post scripts."""
    options = extra[:extra.index("--")] if "--" in extra else extra
    if bad := next((a for a in options if _key(a) in _MANAGER_OPTIONS), ""):
        return f"{OTHER} hoặc ở thư mục khác ({bad})"
    tools: set[str] = set()
    for part in (f"pre{name}", name, f"post{name}"):
        if part in seen or part not in scripts:
            continue
        for words in _commands(scripts[part]):
            tool = next((w for w in map(_program, words) if w in _LONG), "")
            if part == name:
                tools.add(tool)
            if why := tool_changes(tool, words):
                return f"{why}, trong script {part}"
            if words and _program(words[0]) in _MANAGERS:
                for called in words[1:]:
                    if called in scripts and (why := script_changes(scripts, called, [], seen | {part, name})):
                        return why
    for arg in extra:
        if _key(arg) in {"u", "w", "update"} | _ANY if tools <= {""} else any(tool_changes(t, [arg]) for t in tools):
            return f"{CHANGES} ({arg})"
    return ""


def _program(word: str) -> str:
    return re.split(r"[\\/]", word)[-1].casefold().removesuffix(".cmd").removesuffix(".js")


def _commands(script: str) -> list[list[str]]:
    out = []
    for piece in re.split(r"&&|\|\||[;|&\n]", script):
        try:
            out.append(shlex.split(piece))
        except ValueError:
            out.append(piece.replace('"', " ").replace("'", " ").split())
    return out


def compiler_effects(tool: str, args: list[str]) -> str:
    """go / cargo: flags that start another program, fetch code from the internet or rewrite sources."""
    if tool == "cargo":
        for arg in args[:args.index("--")] if "--" in args else args:
            if arg.startswith("-Z") or _key(arg) == "config":
                return f"{OTHER} ({arg})"
            if _key(arg) == "fix":
                return f"{CHANGES} ({arg})"
    if tool != "go":
        return ""
    for i, arg in enumerate(args[1:], 1):
        key = _key(arg)
        if key in {"exec", "toolexec", "vettool"} or key in {"ldflags", "gccgoflags"} and "extld" in "".join(args[i:i + 2]):
            return f"{OTHER} ({arg})"
        if key in {"fix", "update"} or key == "mod" and "mod" in {arg.partition("=")[2], *([] if "=" in arg else args[i + 1:i + 2])}:
            return f"{CHANGES} ({arg})"
        if key:
            continue
        if "@" in arg:
            return f"tải code từ mạng rồi {OTHER} ({arg})"
        before = args[i - 1]                              # `-tags demo`: the value of a flag, not the package yet
        if args[0] == "run" and not (_key(before) and "=" not in before and _key(before) not in _GO_SWITCHES):
            return ""                                      # what follows the package belongs to the program
    return ""
