"""What `/run` means, decided by Python only (0 Gemini requests).

* ``/run`` / ``/run test`` -> the project's tests (pytest, npm test, go test, cargo test, dotnet test);
* ``/run build`` -> its build (npm run build, tsc, go build, cargo build, dotnet build);
* ``/run install`` -> its dependencies (pip install -r requirements.txt / -e . into .venv, npm install, …);
* "chạy thử xem" -> its program (``python main.py``, the server), or its page opened in a hidden browser;
* anything else -> the command itself, one per line (up to 6): ``python main.py``, ``pytest -k login``,
  ``npm run lint``, ``pip install requests``…

Every command goes through the Code Agent's classifier (``code/commands.py``), so the rules are the same:
checks and runs inside the project start at once, installs and unfamiliar programs wait for a yes, shells,
deleting, network tools, absolute paths and shell syntax are refused. A target project can follow the
command: ``pytest trong agent-hub`` / ``npm test @ D:/web/shop``.
"""
from __future__ import annotations

import re
from pathlib import Path

from ...schedules import fold
from ..code import commands as cmd
from ..code.checks import npm_scripts, real_test_script

TEST_WORDS = {"", "test", "tests", "kiểm tra", "kiem tra", "chạy test", "chay test", "chạy tests"}
BUILD_WORDS = {"build", "biên dịch", "bien dich", "chạy build"}
INSTALL_WORDS = {"install", "cài", "cài đặt", "cai dat", "cài thư viện", "deps", "dependencies"}
_TARGET = re.compile(r"\s+(?:@|trong|ở|in)\s+(?P<target>(?:dự án|du an|project)?\s*\S.*)$", re.IGNORECASE)


_VI_WORD = re.compile(r"[ăâđêôơưàảãáạằẳẵắặầẩẫấậèẻẽéẹềểễếệìỉĩíịòỏõóọồổỗốộờởỡớợùủũúụừửữứựỳỷỹýỵ]")


# "chạy thử xem", "vậy chạy lại đi": run what this project has. On accent-free text.
_TRY = re.compile(r"^(?:(?:vay|gio|bay gio|ok|oke|roi|u|hay|ban|giup|cho|toi|minh|em)[\s,]+)*(?:(?:chay|test)\s+thu|chay\s+(?:di|luon|lai|len))"
                  r"(?:\s+(?:xem|di|coi|lai|nhe|nha|luon|len|cho|toi|minh|giup|no|code|game|app|trang|web|chuong trinh|du an|nay|do|sao|the nao"
                  r"|duoc|chua|khong|ko|phat|cai|ra|gi|ket qua|dum|gium|thu|mot|lan|voi))*$")


# "code này chạy sao", "giờ chạy game thế nào", "làm sao để mở app lên": how to start it
_HOW = re.compile(r"\b(?:chay|mo|bat|khoi dong)(?:\s+(?:no|code|game|app|trang|web|chuong trinh|du an|project|nay|do|len|cai))*\s+"
                  r"(?:sao|the nao|nhu nao|nhu the nao|kieu gi|cach nao|bang (?:gi|lenh (?:gi|nao)))\b"
                  r"|\b(?:lam sao|cach|lenh)(?:\s+(?:de|nao|gi))*\s+(?:chay|mo|khoi dong)(?:\s+(?:no|code|game|app|trang|web|chuong trinh"
                  r"|du an|project|nay|do|len|cai))*$")
# Words of a sentence that no command line holds. "code" is also a program: "code này chạy sao" once opened VS Code.
_SPOKEN = re.compile(r"\b(?:nay|sao|chay|giup|toi|minh|nhe|nha|lam|gi|the nao|duoc|khong|di|cho|xem|thu)\b")


# "dự án này để làm gì vậy, chạy sao": two questions; the run command answers only one of them
_WHAT = re.compile(r"\b(?:de lam gi|dung lam gi|lam (?:duoc )?(?:nhung )?gi|la (?:cai )?gi|gom (?:nhung )?gi|co (?:nhung )?gi|noi ve)\b")


def wants_how(text: str) -> bool:
    said = " ".join(fold(text).split()).strip(" .!?")
    return len(said.split()) <= 14 and bool(_HOW.search(said)) and not _WHAT.search(said)


def is_sentence(line: str) -> bool:
    """Words for a person, not a command: letters with Vietnamese marks outside quotes, or several spoken words."""
    bare = re.sub(r"\"[^\"]*\"|'[^']*'", " ", line)
    if re.match(r"\s*\$?\s*(?:python3?|node)\s+\S+\.\w+(?:\s|$)", bare):        # "python bài1.py"
        return False
    return bool(_VI_WORD.search(bare.casefold())) or len(set(_SPOKEN.findall(fold(bare)))) >= 2


def wants_try(text: str) -> bool:
    return bool(_TRY.match(" ".join(fold(text).split()).strip(" .!?")))


def try_commands(root: Path) -> list[str]:
    """The program of the project: its entry script, or its server. A web page is opened instead (see graph.py)."""
    if entries := cmd.entry_candidates(root):
        return [f"python {entries[0]}"]
    found = cmd.server_entry(root)
    return [found[1].text] if found else []


def split_target(text: str) -> tuple[str, str]:
    """('pytest -x', 'agent-hub') from 'pytest -x trong agent-hub'. A command line never holds ' trong '."""
    value = re.sub(r"^/?run\b\s*", "", str(text or "").strip(), flags=re.IGNORECASE).strip()
    first = value.splitlines()[0] if value else ""
    match = _TARGET.search(first)
    if not match:
        return value, ""
    target = match.group("target").strip()
    target = re.sub(r"^(?:dự án|du an|project)\s+", "", target, flags=re.IGNORECASE)
    return (value[:match.start()] + value[len(first):]).strip(), target


def _py_project(root: Path) -> bool:
    return any((root / n).is_file() for n in ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt")) \
        or any(root.glob("*.py"))


def test_commands(root: Path) -> list[str]:
    found = []
    if real_test_script(root):
        found.append("npm test")
    if (root / "go.mod").is_file():
        found.append("go test ./...")
    if (root / "Cargo.toml").is_file():
        found.append("cargo test")
    if any(root.glob("*.sln")) or any(root.glob("*.csproj")):
        found.append("dotnet test")
    if _py_project(root) and (any(root.glob("test_*.py")) or any(root.glob("tests/**/test_*.py"))
                              or any(root.glob("tests/**/*_test.py")) or any(root.glob("*_test.py"))):
        found.insert(0, "python -m pytest")
    return found


def build_commands(root: Path) -> list[str]:
    scripts = npm_scripts(root)
    found = []
    if "build" in scripts:
        found.append("npm run build")
    elif (root / "tsconfig.json").is_file():
        found.append("npx tsc --noEmit")
    if (root / "go.mod").is_file():
        found.append("go build ./...")
    if (root / "Cargo.toml").is_file():
        found.append("cargo build")
    if any(root.glob("*.sln")) or any(root.glob("*.csproj")):
        found.append("dotnet build")
    return found


def install_commands(root: Path) -> list[str]:
    found = []
    if (root / "requirements.txt").is_file():
        found.append("pip install -r requirements.txt")
    elif (root / "pyproject.toml").is_file() or (root / "setup.py").is_file():
        found.append("pip install -e .")
    if (root / "package.json").is_file():
        pm = "pnpm" if (root / "pnpm-lock.yaml").is_file() else "yarn" if (root / "yarn.lock").is_file() else "npm"
        found.append(f"{pm} install")
    if (root / "go.mod").is_file():
        found.append("go mod download")
    if (root / "Cargo.toml").is_file():
        found.append("cargo fetch")
    return found


def expand(request: str, root: Path) -> tuple[list[str], str]:
    """(command lines, what was asked: 'test' | 'build' | 'install' | 'command')."""
    word = " ".join(request.split()).casefold().strip(" .!")
    if wants_try(request):
        return try_commands(root), "try"
    if word in TEST_WORDS:
        return test_commands(root), "test"
    if word in BUILD_WORDS:
        return build_commands(root), "build"
    if word in INSTALL_WORDS:
        return install_commands(root), "install"
    if wants_how(request):
        return try_commands(root), "how"
    if word and "\n" not in request.strip() and is_sentence(request):
        # "chạy test giúp tôi", "cài thư viện cho dự án": words, not a command line
        for words, kind, finder in ((("test", "kiểm thử", "kiem thu"), "test", test_commands),
                                    (("build", "biên dịch", "bien dich"), "build", build_commands),
                                    (("cài", "install", "thư viện"), "install", install_commands)):
            if any(w in word for w in words):
                return finder(root), kind
        return [], "unclear"
    lines = [line.strip() for line in request.splitlines() if line.strip() and not line.strip().startswith("#")]
    return [_normalize(line) for line in lines][: cmd.MAX_COMMANDS], "command"


def _normalize(line: str) -> str:
    line = re.sub(r"^\$\s+", "", line)                       # a pasted "$ npm test"
    head, _, rest = line.partition(" ")
    if head.casefold() in {"pytest", "py.test"}:
        return f"python -m pytest {rest}".strip()
    return line


def classify(lines: list[str], root: Path) -> list[cmd.Command]:
    """The Code Agent's tiers, but a program run here is the user's own run: it gets the full timeout,
    except programs that never exit on their own (windows, servers), which only get a bounded headless start."""
    items = cmd.classify_all(lines, root)
    for item in items:
        if item.kind == "smoke":
            script = item.parts[0] if item.parts else ""
            kind = cmd.program_kind(root, script)[0] if script.endswith(".py") else ""
            if not kind:                                      # "gui" / "server" keep the bounded start
                item.timeout = 0                              # 0 = command_timeout from the settings
    return items
