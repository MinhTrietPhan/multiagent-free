"""Does the hub understand real requests, and does it get them done? 30 tasks in the user's own words, over the whole hub.

    hub-eval real                              all tasks; the score is compared with the last one and saved
    hub-eval real --only gio-hang,am-luong     some of them (nothing saved)
    hub-eval real --group pc,chat              code · chat · pc · research
    hub-eval real --repeat 3                   each task three times: a free model is not the same twice
    hub-eval real --resume                     go on where the daily quota ended
    hub-eval real --history                    the scores so far (0 requests)
    hub-eval real --check-tasks                the tasks themselves: a wrong result must fail, a right one pass (0 requests)

A task is what a user would do: a folder, a few messages in one conversation (the Telegram path, buttons answered yes),
then code looks at what came out: files, the running program, the page in a browser, what was asked of the computer.
No model judges the answers. Tasks live in benchmarks/real/tasks.py.

``held``: twelve tasks are kept back. The report says only how many passed, never which or why, and no transcript is kept,
so nobody (person or model) tunes the hub to them. The number that counts is that one.

Safety: each task runs in a process of its own, with its own data and home folder, a computer that only exists in memory
(fake_pc.py), and none of the user's settings but the model keys. Whatever the model writes runs only in Docker (gate.py):
nobody reads the patches here. What leaves the machine: the tasks' own text to the models, and web searches.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
TASKS = REPO / "benchmarks" / "real" / "tasks.py"
SCORES = TASKS.with_name("scores.jsonl")                       # in git: one line per full run
RESULTS = REPO / "benchmarks" / "results"                      # not in git: transcripts
GROUPS = ("code", "chat", "pc", "research")
TASK_SECONDS, BUDGET, WORKERS, MAX_ANSWERS = 900, 120, 3, 8
SETTINGS = {"approval_mode": "approve", "model_strategy": "strong"}
PASS, FAIL, NO_MODEL, BROKEN = "pass", "fail", "no_model", "broken"
# what a child process gets of the user's settings: which models, and their keys
_MODELS = re.compile(r"HUB_(?:MODEL|LIMITS|RATE|VISION|OPENAI|OLLAMA|THINK|MAX_OUTPUT|LLM)\w*|OLLAMA_\w+|\w+_API_KEY")
CHAT = 14


# --------------------------------------------------------------------------- a task and what came out of it
@dataclass
class Task:
    id: str
    group: str
    turns: list[str]
    check: Callable[[Seen], list[str]]                         # what is wrong; [] = passed
    project: str = ""                                          # name of the open project ("" = none)
    files: dict[str, str] = field(default_factory=dict)        # its files
    pc: dict = field(default_factory=dict)                     # FakePC(...)
    right: dict = field(default_factory=dict)                  # a right result: files (or edits), replies, did, plans
    wrong: list[dict] = field(default_factory=list)            # wrong results, besides "nothing happened"
    held: bool = False
    needs: tuple[str, ...] = ()                                # "browser", "pygame": only for --check-tasks
    prepare: Callable[[Path], None] | None = None              # files that are not text, made in the home folder
    ready: Callable[[Path], None] | None = None                # in the child, after the computer is pretended, before the hub starts


@dataclass
class Seen:
    home: Path
    root: Path                                                 # the project, or the workspace folder without one
    replies: list[str] = field(default_factory=list)
    buttons: list[list[str]] = field(default_factory=list)
    did: list[list[str]] = field(default_factory=list)         # per turn: what was asked of the computer
    asked: list[list[str]] = field(default_factory=list)       # per turn: kinds of questions
    plans: list[dict] = field(default_factory=list)            # reminders and timers
    pc: object = None
    boxed: bool = True
    questions: list[str] = field(default_factory=list)         # what it asked before it went on
    news: list[str] = field(default_factory=list)              # what it said by itself later

    @property
    def desktop(self) -> Path:
        return self.home / "Desktop"

    def python(self, code: str, *args: str, cwd: Path | None = None, seconds: int = 90) -> str:
        """Run a script of the benchmark in the project; '' = exit code 0, else the end of its output."""
        cwd = Path(cwd or self.root)
        script = self.home / "data" / f"check_{hashlib.sha1(code.encode()).hexdigest()[:8]}.py"
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text(code, encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if not _MODELS.fullmatch(k)}
        env.update(PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(cwd))
        if self.boxed:
            from ..agents.code import gate
            with gate.draft(self.root):
                done = gate.execute([sys.executable, str(script), *args], cwd, seconds, env)
            if done.not_run:
                raise RuntimeError(f"không chạy được bài kiểm tra: {done.output}")
            code_, output = done.returncode, done.output
        else:                                                  # --check-tasks: code of the benchmark itself
            try:
                ran = subprocess.run([os.getenv("HUB_EVAL_PYTHON") or sys.executable, str(script), *args], cwd=cwd, capture_output=True, text=True, timeout=seconds,
                                     env=env, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, check=False)
                code_, output = ran.returncode, (ran.stdout + ran.stderr).strip()
            except subprocess.TimeoutExpired:
                code_, output = None, ""
        return "" if code_ == 0 else f"quá {seconds} giây" if code_ is None else output[-350:] or f"mã lỗi {code_}"

    def page(self, path: Path | str, script: Callable) -> list[str]:
        """Open a page in a hidden browser; ``script(page)`` returns what is wrong. Errors of the page count."""
        from playwright.sync_api import sync_playwright
        served = isinstance(path, str)                         # an address (a built project), not a file
        if not path or not served and not Path(path).is_file():
            return ["không có trang HTML"]
        bad: list[str] = []
        with sync_playwright() as play:
            browser = play.chromium.launch(headless=True, args=["--mute-audio"])
            page = browser.new_page()
            page.set_default_timeout(5000)
            page.on("pageerror", lambda e: bad.append(f"JS: {str(e)[:160]}"))
            page.on("dialog", lambda d: d.accept())
            try:
                page.goto(path if served else Path(path).as_uri(), wait_until="domcontentloaded", timeout=30_000)
                page.wait_for_timeout(500)
                if said := script(page):
                    bad.append(said)
            except Exception as exc:                          # a button that is not there: the page is wrong, not the check
                bad.append(f"{type(exc).__name__}: {str(exc)[:160]}")
            finally:
                browser.close()
        return bad

    def newest(self, pattern: str) -> Path | None:
        """The newest file on the desktop (or in the project) with this pattern."""
        skip = {".venv", "node_modules", "__pycache__"}
        found = [f for base in (self.desktop, self.root) for f in base.rglob(pattern) if not skip & set(f.parts)]
        return max(found, key=lambda f: f.stat().st_mtime) if found else None

    def all_did(self) -> list[str]:
        return [act for turn in self.did for act in turn]


def load_tasks(path: Path = TASKS) -> list[Task]:
    spec = importlib.util.spec_from_file_location("hub_real_tasks", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.TASKS


def write_files(base: Path, home: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        target = home / name[2:] if name.startswith("~/") else base / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")


def folders(home: Path, task: Task) -> Path:
    """An empty home for this task; returns the folder the conversation works in."""
    shutil.rmtree(home, ignore_errors=True)
    for name in ("Desktop", "Downloads", "Documents", "data", "ws"):
        (home / name).mkdir(parents=True, exist_ok=True)
    root = home / "ws" / task.project if task.project else home / "ws"
    root.mkdir(exist_ok=True)
    write_files(root, home, task.files)
    if task.prepare:
        task.prepare(home)
    return root


# --------------------------------------------------------------------------- are the tasks themselves right?
def _example(task: Task, home: Path, result: dict) -> Seen:
    root = folders(home, task)
    files = dict(result.get("files") or {})
    for name, edits in (result.get("edits") or {}).items():
        text = task.files[name]
        for old, new in edits:
            if old not in text:
                raise ValueError(f"{task.id}: không có đoạn {old[:50]!r} trong {name}")
            text = text.replace(old, new)
        files[name] = text
    write_files(root, home, files)
    for gone in result.get("gone", []):
        (root / gone).unlink()
    turns = len(task.turns)
    from .fake_pc import FakePC
    screen = {**task.pc, **(result.get("pc") or {})}
    full = screen.pop("full", False)
    pc = FakePC(**screen)
    pc.full = full
    soon = (datetime.now() + timedelta(minutes=30)).isoformat(timespec="seconds")
    plans = [{**p, "next_run": soon if p["next_run"] == "+30" else p["next_run"]} for p in result.get("plans") or []]
    return Seen(home, root, result.get("replies") or ["Xong."] * turns, result.get("buttons") or [[]] * turns, result.get("did") or [[]] * turns,
                result.get("asked") or [[]] * turns, plans, pc, boxed=False, news=result.get("news") or [])


def lacks(task: Task) -> str:
    """What this computer misses to check the task itself (measuring needs only Docker and the browser)."""
    if "pygame" in task.needs and not os.getenv("HUB_EVAL_PYTHON") and importlib.util.find_spec("pygame") is None:
        return "pygame (hoặc HUB_EVAL_PYTHON = Python có pygame)"
    if "browser" in task.needs and importlib.util.find_spec("playwright") is None:
        return "playwright"
    return ""


def check_task(task: Task, base: Path) -> list[str]:
    """Problems of the task: its check must refuse "nothing happened" and every wrong result, and accept the right one."""
    problems = []
    for number, result in enumerate([{}, *task.wrong]):
        if not task.check(_example(task, base / f"{task.id}-{number}", result)):
            problems.append(f"{task.id}: kết quả sai số {number} vẫn được tính là đạt")
    if bad := task.check(_example(task, base / f"{task.id}-right", task.right)):
        problems.append(f"{task.id}: lời giải mẫu bị chấm trượt: {bad}")
    return problems


# --------------------------------------------------------------------------- one task, in its own process
ANSWERS = {"approval": "y", "folder": "y", "tool": "n", "choice": "1", "menu": "1", "plan": "y", "web": "n", "web_hand": "dừng", "web_ask": "dừng"}


def answer(question: str) -> tuple[str, str]:
    """(kind of question, what the user of the evaluation answers): yes, but no to installs and unknown programs."""
    from ..questions import classify
    kind = classify(question)
    if kind == "command":
        return kind, "n" if re.search(r"lệnh lạ|pip install|npm (?:install|ci)|venv", question) else "y"
    return kind, ANSWERS.get(kind, "bạn tự chọn cách tốt nhất rồi làm luôn")


def run_task(task: Task, home: Path) -> dict:
    """Play the conversation against the real hub. Only inside a child process (see ``child_env``)."""
    from .fake_pc import FakePC, forbid
    root = folders(home, task)
    (home / "data" / "code-agent.json").write_text(json.dumps(SETTINGS), encoding="utf-8")
    pc = FakePC(**task.pc).install(home)
    forbid()
    if task.ready:
        task.ready(home)
    from .. import guard
    from ..agents.code import gate
    from ..agents.qa.project import add_workspace_root
    from ..graph import build_hub
    from ..interfaces.telegram.bot import TelegramHub, TelegramSessionStore
    from ..memory.store import MemoryStore
    from ..model_router import TRACKER, pool_for
    guard._save(hinted=True)                                   # the one-time advice about a PIN is not part of an answer
    declared = [line for line in task.files.get("requirements.txt", "").splitlines() if line.strip()]
    gate.wanted = lambda _project, _python="": ["pytest", *declared]                # not what this computer happens to have
    execute = gate.execute

    def only_boxed(argv, cwd, timeout, env, out=None):
        if gate.drafting() is None:
            raise RuntimeError("code của AI suýt chạy ngoài sandbox")
        return execute(argv, cwd, timeout, env, out)
    gate.execute = only_boxed

    store = MemoryStore()
    bot = TelegramHub(build_hub(), store, TelegramSessionStore(store.directory))
    if task.project:
        add_workspace_root(root)
        bot.run_message(CHAT, CHAT, f"/project {root}")
    pc.did.clear()
    seen = Seen(home, root, pc=pc)
    log, starved, started = [], False, time.time()
    for turn in task.turns:
        said, requests, kinds, questions, at, before = turn, 0, [], [], time.time(), len(pc.did)
        for _ in range(MAX_ANSWERS):
            with gate.draft(root):                             # nobody reads the patches here: all of it stays in the box
                reply = bot.run_message(CHAT, CHAT, said)
            requests += TRACKER.turn_calls
            question = bot.waiting_question(CHAT, CHAT)
            if not question:
                break
            kind, said = answer(question)
            kinds.append(kind)
            questions.append(question[:2000])
        starved = starved or TRACKER.next_model(pool_for(None)) is None
        seen.replies.append(str(reply))
        seen.buttons.append([data for row in getattr(reply, "buttons", []) for _label, data in row])
        seen.did.append(pc.did[before:])
        seen.asked.append(kinds)
        seen.questions += questions
        log.append({"turn": turn, "reply": str(reply), "asked": questions, "did": seen.did[-1], "requests": requests, "seconds": round(time.time() - at)})
    try:
        saved = json.loads((home / "data" / "reminders.json").read_text(encoding="utf-8"))
        seen.plans = saved if isinstance(saved, list) else saved.get("reminders", [])
    except (OSError, ValueError):
        pass
    try:
        bad = task.check(seen)
        status = PASS if not bad else NO_MODEL if starved else FAIL
    except Exception as exc:                                   # the check itself broke: not the hub's fault
        where = traceback.extract_tb(exc.__traceback__)[-1]
        bad, status = [f"{type(exc).__name__} ở {Path(where.filename).name}:{where.lineno}: {str(exc)[:200]}"], BROKEN
    result = {"id": task.id, "status": status, "seconds": round(time.time() - started), "requests": sum(x["requests"] for x in log), "models": _models(home)}
    if task.held:                                              # kept back: no reasons, no transcript
        return {**result, "bad": [bad[0].split(":")[0]] if status == BROKEN else []}
    return {**result, "bad": bad, "log": log}


def _models(home: Path) -> dict[str, int]:
    """model → answers it gave in this task, from the task's own ledger."""
    import sqlite3
    from contextlib import closing
    try:
        with closing(sqlite3.connect(home / "data" / "usage.sqlite3")) as db:
            return dict(db.execute("SELECT model, count(*) FROM calls WHERE ok = 1 AND model != 'cache' GROUP BY model"))
    except sqlite3.Error:
        return {}


def child_env(home: Path) -> dict[str, str]:
    """The environment of a child: this one without the user's hub settings, plus their models and keys."""
    from dotenv import dotenv_values
    real_home = Path.home()
    known = {**{k: v or "" for k, v in dotenv_values(REPO / ".env").items()}, **os.environ}
    env = {k: v for k, v in os.environ.items() if not k.startswith("HUB_")}
    env.update({k: v for k, v in known.items() if _MODELS.fullmatch(k)})
    env.update(PYTHON_DOTENV_DISABLED="1", PYTHONIOENCODING="utf-8", PYTHONPATH=str(REPO / "src"), HUB_DATA_DIR=str(home / "data"),
               HUB_WORKSPACE_ROOTS=str(home / "ws"), HUB_BACKUP_DIR="off", HUB_SPINNER="false", HUB_SANDBOX="docker", HUB_SANDBOX_START="0",
               USERPROFILE=str(home), HOME=str(home), DOCKER_CONFIG=os.environ.get("DOCKER_CONFIG") or str(real_home / ".docker"),
               PLAYWRIGHT_BROWSERS_PATH=os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or _browsers(real_home))
    return env


def _browsers(home: Path) -> str:
    local = os.environ.get("LOCALAPPDATA")
    places = [Path(local) / "ms-playwright"] if local else []
    return str(next((p for p in [*places, home / ".cache" / "ms-playwright", home / "Library" / "Caches" / "ms-playwright"] if p.is_dir()), home / ".cache" / "ms-playwright"))


def _spawn(task: Task, home: Path, module: str = "hub.evals.real_eval") -> dict:
    home.mkdir(parents=True, exist_ok=True)
    out = home.with_suffix(".json")
    out.unlink(missing_ok=True)
    broken = {"id": task.id, "status": BROKEN, "seconds": 0, "requests": 0, "models": {}}
    try:
        done = subprocess.run([sys.executable, "-m", module, "--child", task.id, str(home), str(out)], cwd=home.parent,
                              env=child_env(home), capture_output=True, timeout=TASK_SECONDS, stdin=subprocess.DEVNULL, check=False)
        result = json.loads(out.read_text(encoding="utf-8"))
        out.unlink()
        return result
    except subprocess.TimeoutExpired:
        return {**broken, "status": FAIL, "seconds": TASK_SECONDS, "bad": [] if task.held else [f"quá {TASK_SECONDS // 60} phút"]}
    except (OSError, ValueError):
        last = done.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or ["tiến trình không trả kết quả"]
        return {**broken, "bad": [last[0][:80 if task.held else 300]]}


# --------------------------------------------------------------------------- the run
def fingerprint() -> str:
    """Of the code and the tasks: half a run may only be finished with the same ones."""
    digest = hashlib.sha1()
    for path in [*sorted((REPO / "src" / "hub").rglob("*.py")), TASKS]:
        digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


def _git(*args: str) -> str:
    try:
        return subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True, timeout=15, check=False).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def tally(results: list[dict]) -> dict[str, list[int]]:
    """id → [passed, runs]; what no model answered or the check broke on is not counted."""
    out: dict[str, list[int]] = {}
    for r in results:
        if r["status"] in {PASS, FAIL}:
            row = out.setdefault(r["id"], [0, 0])
            row[0] += r["status"] == PASS
            row[1] += 1
    return out


def score(results: list[dict], tasks: list[Task]) -> dict:
    """What is written down: every open task by name, the kept-back ones only as a number."""
    counted, held = tally(results), {t.id for t in tasks if t.held}
    share = lambda ids: round(sum(counted[i][0] / counted[i][1] for i in ids if i in counted), 2)  # noqa: E731
    models: Counter = Counter()
    for r in results:
        models.update(r["models"])
    return {"open": {t.id: counted[t.id] for t in tasks if not t.held and t.id in counted}, "open_score": share([t.id for t in tasks if not t.held]),
            "open_tasks": len([t for t in tasks if not t.held and t.id in counted]), "held_score": share(held), "held_tasks": len([i for i in held if i in counted]),
            "requests": sum(r["requests"] for r in results), "seconds": sum(r["seconds"] for r in results), "models": dict(models.most_common())}


def history(path: Path | None = None) -> list[dict]:
    try:
        return [json.loads(line) for line in (path or SCORES).read_text(encoding="utf-8").splitlines() if line.strip()]
    except OSError:
        return []


def _percent(passed: float, of: int) -> str:
    return f"{passed:g}/{of} ({passed / of:.0%})" if of else "chưa đo"


def compare(now: dict, before: dict | None) -> list[str]:
    """Before and after, in words."""
    if not before:
        return ["Chưa có điểm lần trước để so sánh."]
    lines = [f"Lần trước ({before['at'][:10]}, {before['commit']}): {_percent(before['open_score'], before['open_tasks'])}"
             + (f" · giữ riêng {_percent(before['held_score'], before['held_tasks'])}" if now["held_tasks"] else "")]
    if now.get("tasks") != before.get("tasks"):
        lines.append("Bài đo đã đổi từ lần đó: hai con số chỉ so được gần đúng.")
    rate = lambda row: row[0] / row[1]  # noqa: E731
    both = [i for i in now["open"] if i in before["open"]]
    better = [i for i in both if rate(now["open"][i]) > rate(before["open"][i])]
    worse = [i for i in both if rate(now["open"][i]) < rate(before["open"][i])]
    return [*lines, "Khá hơn: " + (", ".join(better) or "không bài nào"), "Kém đi: " + (", ".join(worse) or "không bài nào")]


def report(results: list[dict], tasks: list[Task]) -> str:
    known, now = {t.id: t for t in tasks}, score(results, tasks)
    lines = []
    for r in results:
        if known[r["id"]].held:
            continue
        mark = {PASS: "ĐẠT ", FAIL: "HỎNG", NO_MODEL: "hết lượt", BROKEN: "lỗi bài đo"}[r["status"]]
        lines.append(f"{mark} {r['id']:<18} {r['seconds']:>4}s {r['requests']:>3} request" + (f"  {'; '.join(r.get('bad') or [])[:200]}" if r.get("bad") else ""))
    groups = {g: [i for i in now["open"] if known[i].group == g] for g in GROUPS}
    lines += ["", f"Bài mở: {_percent(now['open_score'], now['open_tasks'])}   "
              + " · ".join(f"{g} {sum(now['open'][i][0] / now['open'][i][1] for i in ids):g}/{len(ids)}" for g, ids in groups.items() if ids)]
    if any(known[r["id"]].held for r in results):
        lines.append(f"Bài giữ riêng: {_percent(now['held_score'], now['held_tasks'])}")
    if out := [r for r in results if r["status"] in {NO_MODEL, BROKEN}]:
        count = Counter(r["status"] for r in out)
        lines.append(f"Không tính điểm: {count[NO_MODEL]} bài hết lượt model, {count[BROKEN]} bài lỗi ở bài đo"
                     + (f" ({'; '.join(sorted({b for r in out if r['status'] == BROKEN for b in r.get('bad') or []}))[:300]})" if count[BROKEN] else ""))
    lines.append(f"{now['requests']} request · {now['seconds'] / 60:.0f} phút máy · " + ", ".join(f"{m} {n}" for m, n in now["models"].items()))
    return "\n".join(lines)


def _history_text() -> str:
    rows = [f"{h['at'][:16].replace('T', ' ')}  {h['commit']:<9} mở {_percent(h['open_score'], h['open_tasks']):<14} giữ riêng {_percent(h['held_score'], h['held_tasks']):<14}"
            f" {h['requests']:>4} request  {h.get('label', '')}" for h in history()]
    return "\n".join(rows) or "Chưa có lần đo nào. Chạy: hub-eval real"


def _pick(tasks: list[Task], only: str, group: str) -> list[Task]:
    wanted, groups = {s.strip() for s in only.split(",") if s.strip()}, {s.strip() for s in group.split(",") if s.strip()}
    if missing := (wanted - {t.id for t in tasks}) | (groups - set(GROUPS)):
        raise SystemExit(f"Không có: {', '.join(sorted(missing))}")
    return [t for t in tasks if (not wanted or t.id in wanted) and (not groups or t.group in groups)]


def _unfinished(code: str) -> tuple[Path, dict] | None:
    for path in sorted(RESULTS.glob("real-*.json"), reverse=True)[:5]:
        saved = json.loads(path.read_text(encoding="utf-8"))
        if saved["left"]:
            return (path, saved) if saved["code"] == code else None
    return None


def run_all(todo: list[Task], save: Callable[[list[dict]], None], done: list[dict], budget: int, workers: int, spawn=_spawn, rest: float = 65) -> list[dict]:
    """Run them, some at a time, until none is left, the budget is used or no model answers any more."""
    base, results, queue, tries = Path(tempfile.gettempdir()) / "hub-eval-real", list(done), list(todo), Counter()
    known = {id(t): f"{t.id}-{n}" if n else t.id for n, t in ((sum(o is t or o.id == t.id for o in todo[:k]), t) for k, t in enumerate(todo))}
    used, dry = 0, False
    with ThreadPoolExecutor(max_workers=workers) as pool:
        while queue and used < budget and not dry:
            now, queue = queue[:workers], queue[workers:]       # in rounds: the same few folders, and a clear moment to stop
            starved = False
            for task, result in zip(now, pool.map(lambda t: spawn(t, base / known[id(t)]), now)):
                used += result["requests"]
                if result["status"] == NO_MODEL and not tries[task.id]:
                    tries[task.id] += 1
                    starved = True
                    queue.append(task)                          # perhaps only the limit of this minute
                    continue
                dry = dry or result["status"] == NO_MODEL
                if not dry:
                    results.append(result)
                    word = "xong" if getattr(task, "held", False) else {PASS: "ĐẠT", FAIL: "HỎNG", BROKEN: "lỗi bài đo"}[result["status"]]
                    print(f"  {len(results):>3}. {'(giữ riêng)' if getattr(task, 'held', False) else task.id:<18} {word} · {result['seconds']}s · {result['requests']} request", flush=True)
            save(results)
            if starved and queue and not dry:
                print(f"  … model đang nghỉ, chờ {rest:.0f} giây", flush=True)
                time.sleep(rest)
    return results


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--child"]:
        task = next(t for t in load_tasks() if t.id == argv[1])
        result = run_task(task, Path(argv[2]))
        Path(argv[3]).write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
        os._exit(0)                                             # no waiting for background threads of the hub
    parser = argparse.ArgumentParser(prog="hub-eval real", description="Đo cả hub bằng 30 việc thật (benchmarks/real).")
    parser.add_argument("--only", default="", help="chỉ các bài này (phân cách bằng dấu phẩy)")
    parser.add_argument("--group", default="", help="code, chat, pc, research")
    parser.add_argument("--repeat", type=int, default=1, help="mỗi bài mấy lần")
    parser.add_argument("--budget", type=int, default=BUDGET, help=f"dừng khi đã dùng chừng này request (mặc định {BUDGET})")
    parser.add_argument("--workers", type=int, default=WORKERS)
    parser.add_argument("--resume", action="store_true", help="làm tiếp lần đo dở dang")
    parser.add_argument("--label", default="", help="ghi chú cho lần đo này")
    parser.add_argument("--history", action="store_true")
    parser.add_argument("--check-tasks", action="store_true", help="kiểm tra các bài đo (0 request)")
    args = parser.parse_args(argv)
    if args.history:
        print(_history_text())
        return 0
    everything = load_tasks()
    tasks = _pick(everything, args.only, args.group)
    if args.check_tasks:
        ready = [t for t in tasks if not lacks(t)]
        with tempfile.TemporaryDirectory(prefix="hub-eval-") as base, ThreadPoolExecutor(max_workers=4) as pool:
            problems = [p for found in pool.map(lambda t: check_task(t, Path(base)), ready) for p in found]
        for task in tasks:
            if task not in ready:
                print(f"Chưa kiểm tra {task.id}: máy thiếu {lacks(task)}")
        print("\n".join(problems) or f"OK: {len(ready)} bài đo hợp lệ.")
        return 1 if problems else 0

    os.environ["HUB_SANDBOX"] = "docker"
    from ..agents.code import sandbox
    usable, why = sandbox.ready()
    if not usable:
        raise SystemExit(f"Cần Docker để đo: code do AI viết chỉ được chạy trong sandbox ({why}).")
    code, done, path = fingerprint(), [], RESULTS / f"real-{datetime.now():%Y%m%d-%H%M%S}.json"
    todo = [t for _ in range(max(1, args.repeat)) for t in tasks]
    whole = not args.only and not args.group
    if args.resume:
        if (found := _unfinished(code)) is None:
            raise SystemExit("Không có lần đo dở dang nào của đúng bản code này.")
        path, saved = found
        done, whole, args.label = saved["results"], saved["whole"], args.label or saved["label"]
        by_id = {t.id: t for t in everything}
        todo = [by_id[i] for i in saved["left"]]
    plan = Counter(t.id for t in todo) + Counter(r["id"] for r in done)

    def save(results: list[dict]) -> None:
        left = list((plan - Counter(r["id"] for r in results)).elements())
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"code": code, "whole": whole, "label": args.label, "left": left, "results": results}, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"Đo {len(todo)} lượt, mỗi lúc {args.workers} bài, tối đa {args.budget} request…", flush=True)
    results = run_all(todo, save, done, args.budget, args.workers)
    left = sum((plan - Counter(r["id"] for r in results)).values())
    print("\n" + report(results, everything))
    if left:
        print(f"\nCòn {left} lượt chưa đo (hết lượt model hoặc hết ngân sách). Làm tiếp: hub-eval real --resume")
        return 0
    now = {"at": datetime.now().isoformat(timespec="seconds"), "commit": _git("rev-parse", "--short", "HEAD") + ("+" if _git("status", "--porcelain", "src") else ""),
           "tasks": hashlib.sha1(TASKS.read_bytes()).hexdigest()[:8], "label": args.label, **score(results, everything)}
    print("\n" + "\n".join(compare(now, (history() or [None])[-1])))
    if whole:
        with SCORES.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(now, ensure_ascii=False) + "\n")
        print(f"Đã ghi điểm vào {SCORES.relative_to(REPO).as_posix()}. Chi tiết: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
