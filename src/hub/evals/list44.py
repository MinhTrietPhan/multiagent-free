"""How far is the hub from an agent that does things by itself? 44 tasks, 0 to 3 points each, 100 points in all.

    hub-eval 44                         all of it; compared with the last run and written down
    hub-eval 44 --only gia-api,sua-bug  some conversations (nothing written down)
    hub-eval 44 --resume                go on where the daily quota ended
    hub-eval 44 --history               the scores so far (0 requests)
    hub-eval 44 --check-tasks           the tasks themselves (0 requests)

The tasks (benchmarks/list44/tasks.py) are the user's own list. Everything runs in the harness of ``real_eval``: a process,
home and data of its own, a computer that only exists in memory, the model's code only in Docker. Scripts of the Task Agent
really run here, in a container that sees nothing but the pretended home.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import sys
import tempfile
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from ..schedules import fold
from . import real_eval as real
from .real_eval import Seen, Task

TASKS = real.REPO / "benchmarks" / "list44" / "tasks.py"
SCORES = TASKS.with_name("scores.jsonl")
BUDGET, FULL = 220, 3
Marks = dict[str, list[tuple[float, str, bool]]]


@dataclass
class Play:
    id: str
    turns: list[str]
    marks: Callable[[Seen], Marks]
    project: str = ""
    files: dict[str, str] = field(default_factory=dict)
    right: dict = field(default_factory=dict)
    prepare: Callable[[Path], None] | None = None              # files that are not text
    after: Callable[[Path], None] | None = None                # --check-tasks: what a right run leaves besides ``right``
    before: Callable[[Path], None] | None = None               # what runs on the computer when the conversation starts
    later: Callable[[Seen], list[str]] | None = None           # time goes on: what the hub says by itself
    restart: bool = False                                      # the program is closed and opened while it waits for a yes
    needs: tuple[str, ...] = ()


# --------------------------------------------------------------------------- what the checks read
def said(seen: Seen) -> str:
    """Everything the hub said, without accents, in small letters."""
    return fold("\n".join([*seen.replies, *seen.questions])).casefold()


def links(seen: Seen) -> list[str]:
    return list(dict.fromkeys(u.rstrip(").,;") for u in re.findall(r"https?://[^\s)<>\"'`|]+", "\n".join(seen.replies))))


def use_page(seen: Seen, script: Callable) -> list[str]:
    """What is wrong with the page the hub made: an .html file, or a Node project, built in a container and served."""
    import functools
    import http.server
    import threading

    from ..agents.code import sandbox
    from ..process import run
    project = next((f.parent for base in (seen.desktop, seen.root) for f in base.rglob("package.json") if "node_modules" not in f.parts), None)
    if project is None or not seen.boxed:
        return seen.page(seen.newest("*.html"), script)
    env = {k: v for k, v in os.environ.items() if not real._MODELS.fullmatch(k)}
    box = sandbox.container(project, sandbox.node_image(), ["sh", "-c", "npm install --no-audit --no-fund && npm run build"], env, network=True)
    built = run(box.argv, project, 400, env)
    out = next((project / n for n in ("dist", "build") if (project / n / "index.html").is_file()), None)
    if built.code or out is None:
        return [f"không dựng được: {(built.out + built.err)[-300:]}"]
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(out))
    handler.func.log_message = lambda *_a: None
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        return seen.page(f"http://127.0.0.1:{server.server_port}/", script)
    finally:
        server.shutdown()


def code_names(seen: Seen) -> set[str]:
    return {n.strip("() ") for n in re.findall(r"`([^`\n]{2,60})`", "\n".join(seen.replies))}


def load() -> object:
    spec = importlib.util.spec_from_file_location("hub_list44", TASKS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --------------------------------------------------------------------------- one conversation
def _box_scripts(home: Path) -> None:
    """Scripts of the Task Agent run for real, in a container whose only folder is the pretended home."""
    from .. import script_jobs
    from ..agents.code import gate, sandbox
    from ..agents.task import graph, helper
    from ..process import Done, run

    def script(language: str, code: str) -> Done:
        if language != "python":
            return Done(1, "", "Máy này không có PowerShell, viết bằng Python.", 0.1)
        folder = home / "data" / "script"
        folder.mkdir(parents=True, exist_ok=True)
        for shape in (str(home).replace("\\", "\\\\"), str(home), home.as_posix()):
            code = code.replace(shape, "/work")
        code = re.sub(r"/work(?:\\+[^\\'\"\n]+)+", lambda m: re.sub(r"\\+", "/", m.group(0)), code)
        (folder / "script.py").write_text(code, encoding="utf-8")
        (folder / "viec.py").write_text(Path(helper.__file__).read_text(encoding="utf-8"), encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if not real._MODELS.fullmatch(k)}
        with gate.draft(home / "ws"):
            mounts = gate._libraries(home / "ws", "python")
        box = sandbox.container(home, gate._image("python"), sandbox._python_in_box(["-X", "utf8", "/work/data/script/script.py"]), env, mounts=tuple(mounts), variables={"HOME": "/work", "PYTHONPATH": "/work/data/script"})
        done = run(box.argv, home, 120, env)
        back = lambda t: re.sub(r"/work((?:/[^\n]*)?)", lambda m: str(home) + m.group(1).replace("/", os.sep), t)  # noqa: E731
        return Done(done.code, back(done.out), back(done.err), done.seconds)
    graph.run_script = script

    def user_script(path: Path, extra: list[str]) -> Done:     # a script that runs on time: the same container
        env = {k: v for k, v in os.environ.items() if not real._MODELS.fullmatch(k)}
        box = sandbox.container(home, gate._image("python"), sandbox._python_in_box(["-X", "utf8", "/work/" + path.relative_to(home).as_posix(), *extra]), env, variables={"HOME": "/work"})
        return run(box.argv, home, 120, env)
    script_jobs._launch = user_script


def _restart_while_waiting() -> None:
    from ..graph import build_hub
    from ..interfaces.telegram import bot
    from ..memory.store import MemoryStore
    first = bot.TelegramHub

    class Restarted(first):
        def run_message(self, user, chat, text, *args, **more):
            if text == "y":
                store = MemoryStore()
                self.__dict__ = first(build_hub(), store, bot.TelegramSessionStore(store.directory)).__dict__
            return super().run_message(user, chat, text, *args, **more)
    bot.TelegramHub = Restarted


def _ready(play: Play) -> Callable[[Path], None]:
    def go(home: Path) -> None:
        _box_scripts(home)
        if play.before:
            play.before(home)
        if play.restart:
            _restart_while_waiting()
        plain = real.answer

        def answer(question: str) -> tuple[str, str]:
            kind, reply = plain(question)
            return kind, "y" if question.startswith("🛠 Task Agent xin phép") else reply
        real.answer = answer
        real.MAX_ANSWERS = 24                                  # a big job asks after every step, and a user who wants it goes on saying yes
        if play.id == "thieu-thong-tin":
            real.MAX_ANSWERS = 1                               # the question is the result: nobody answers it
    return go


def as_task(play: Play, kept: Marks | None = None) -> Task:
    kept = {} if kept is None else kept

    def check(seen: Seen) -> list[str]:
        trial = seen.python

        def python(*args, **more) -> str:
            try:
                return trial(*args, **more)
            except RuntimeError as exc:                        # the hub left a program that needs what is not there: it does not run
                if "thiếu thư viện" in str(exc):
                    return str(exc)
                raise
        seen.python = python
        if play.later and seen.boxed:
            seen.news = play.later(seen)
        kept.update(play.marks(seen))
        return [f"{name}: {what}" for name, rows in kept.items() for _points, what, ok in rows if not ok]
    return Task(play.id, "list44", play.turns, check, project=play.project, files=play.files, prepare=play.prepare, ready=_ready(play))


def points(marks: Marks) -> dict[str, float]:
    return {name: sum(p for p, _what, ok in rows if ok) for name, rows in marks.items()}


def play_one(play: Play, home: Path) -> dict:
    marks: Marks = {}
    result = real.run_task(as_task(play, marks), home)
    return {**result, "points": points(marks) if result["status"] in {real.PASS, real.FAIL} else {}}


def check_play(play: Play, base: Path) -> list[str]:
    """The right example gets every point; nothing happened gets one at most."""
    task, problems = as_task(play), []
    nothing = play.marks(real._example(task, base / f"{play.id}-0", {}))
    if any(sum(p for p, _w, _o in rows) != FULL for rows in nothing.values()):
        problems.append(f"{play.id}: các mốc không cộng đủ {FULL} điểm")
    if any(got > 1 for got in points(nothing).values()):
        problems.append(f"{play.id}: không làm gì vẫn được điểm: {points(nothing)}")
    seen = real._example(task, base / f"{play.id}-right", play.right)
    if play.after:
        play.after(seen.home)
    if missed := [what for rows in play.marks(seen).values() for _p, what, ok in rows if not ok]:
        problems.append(f"{play.id}: lời giải mẫu bị trừ điểm: {missed}")
    return problems


# --------------------------------------------------------------------------- the score
def score(results: list[dict], module) -> dict:
    """Points per task and the total out of 100; a group counts by its weight."""
    got: dict[str, float] = {name: grade for name, (grade, _why) in module.BY_HAND.items()}
    for result in results:
        got.update(result.get("points") or {})
    groups = {name: round(weight * sum(got.get(f"T{n:02d}", 0) for n in numbers) / (FULL * len(numbers)), 1) for name, (weight, numbers) in module.GROUPS.items()}
    models: Counter = Counter()
    for result in results:
        models.update(result["models"])
    return {"total": round(sum(groups.values()), 1), "groups": groups, "points": dict(sorted(got.items())), "requests": sum(r["requests"] for r in results),
            "seconds": sum(r["seconds"] for r in results), "models": dict(models.most_common())}


def report(results: list[dict], module) -> str:
    lines = []
    for r in results:
        name = " ".join(f"{t} {p:g}/3" for t, p in (r.get("points") or {}).items()) or {real.NO_MODEL: "hết lượt model", real.BROKEN: "lỗi bài đo"}.get(r["status"], "0/3")
        lines.append(f"{r['id']:<20} {name:<18} {r['requests']:>2} request" + (f"  thiếu: {'; '.join(r.get('bad') or [])[:220]}" if r.get("bad") else ""))
    lines += [f"{name}: chấm tay {grade:g}/3, {why}" for name, (grade, why) in module.BY_HAND.items()]
    now = score(results, module)
    return "\n".join([*lines, "", f"TỔNG: {now['total']:g}/100", *(f"  {name}: {value:g}/{module.GROUPS[name][0]}" for name, value in now["groups"].items()),
                      f"{now['requests']} request · " + ", ".join(f"{m} {n}" for m, n in now["models"].items())])


def compare(now: dict, before: dict | None) -> list[str]:
    if not before:
        return ["Chưa có điểm lần trước để so sánh."]
    better, worse = ([t for t, p in now["points"].items() if t in before["points"] and (p - before["points"][t]) * sign > 0] for sign in (1, -1))
    return [f"Lần trước ({before['at'][:10]}{', chấm tay' if before.get('by_hand') else ''}): {before['total']:g}/100", "Khá hơn: " + (", ".join(better) or "không bài nào"), "Kém đi: " + (", ".join(worse) or "không bài nào")]


def _spawn(play: Play, home: Path) -> dict:
    return real._spawn(as_task(play), home, "hub.evals.list44")


def fingerprint() -> str:
    return hashlib.sha1((real.fingerprint() + TASKS.read_text(encoding="utf-8")).encode()).hexdigest()[:12]


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    module = load()
    plays = {p.id: p for p in module.PLAYS}
    if argv[:1] == ["--child"]:
        result = play_one(plays[argv[1]], Path(argv[2]))
        Path(argv[3]).write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
        os._exit(0)
    parser = argparse.ArgumentParser(prog="hub-eval 44", description="Chấm hub theo 44 bài, thang 100 (benchmarks/list44).")
    parser.add_argument("--only", default="", help="chỉ các cuộc trò chuyện này (phân cách bằng dấu phẩy)")
    parser.add_argument("--budget", type=int, default=BUDGET, help=f"dừng khi đã dùng chừng này request (mặc định {BUDGET})")
    parser.add_argument("--workers", type=int, default=real.WORKERS)
    parser.add_argument("--resume", action="store_true", help="làm tiếp lần đo dở dang")
    parser.add_argument("--label", default="", help="ghi chú cho lần đo này")
    parser.add_argument("--history", action="store_true")
    parser.add_argument("--check-tasks", action="store_true", help="kiểm tra các bài đo (0 request)")
    args = parser.parse_args(argv)
    if args.history:
        print("\n".join(f"{h['at'][:16].replace('T', ' ')}  {h['commit']:<9} {h['total']:>5g}/100  {h.get('label', '')}" for h in real.history(SCORES)) or "Chưa có lần đo nào. Chạy: hub-eval 44")
        return 0
    only = [s.strip() for s in args.only.split(",") if s.strip()]
    if unknown := [s for s in only if s not in plays]:
        raise SystemExit(f"Không có: {', '.join(unknown)}")
    todo = [plays[i] for i in only] if only else list(plays.values())
    if args.check_tasks:
        ready = [p for p in todo if all(importlib.util.find_spec(n) for n in p.needs)]
        with tempfile.TemporaryDirectory(prefix="hub-eval-") as base, ThreadPoolExecutor(max_workers=4) as pool:
            problems = [bad for found in pool.map(lambda p: check_play(p, Path(base)), ready) for bad in found]
        print("\n".join(problems) or f"OK: {len(ready)} cuộc trò chuyện hợp lệ" + (f", {len(todo) - len(ready)} chưa kiểm tra vì máy thiếu thư viện." if len(ready) < len(todo) else "."))
        return 1 if problems else 0

    os.environ["HUB_SANDBOX"] = "docker"
    from ..agents.code import sandbox
    usable, why = sandbox.ready()
    if not usable:
        raise SystemExit(f"Cần Docker để đo: code do AI viết chỉ được chạy trong sandbox ({why}).")
    code, done, whole = fingerprint(), [], not only
    path = real.RESULTS / f"list44-{datetime.now():%Y%m%d-%H%M%S}.json"
    if args.resume:
        saved = [(p, json.loads(p.read_text(encoding="utf-8"))) for p in sorted(real.RESULTS.glob("list44-*.json"), reverse=True)[:5]]
        path, old = next(((p, s) for p, s in saved if s["left"] and s["code"] == code), (None, None))
        if path is None:
            raise SystemExit("Không có lần đo dở dang nào của đúng bản code này.")
        done, whole, args.label, todo = old["results"], old["whole"], args.label or old["label"], [plays[i] for i in old["left"]]
    wanted = {p.id for p in todo} | {r["id"] for r in done}

    def left(results: list[dict]) -> list[str]:
        return sorted(wanted - {r["id"] for r in results})

    def save(results: list[dict]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"code": code, "whole": whole, "label": args.label, "left": left(results), "results": results}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Chạy {len(todo)} cuộc trò chuyện, tối đa {args.budget} request…", flush=True)
    results = real.run_all(todo, save, done, args.budget, args.workers, spawn=_spawn)
    print("\n" + report(results, module) + f"\nChi tiết: {path}")
    if left(results):
        print(f"\nCòn {len(left(results))} cuộc chưa chạy (hết lượt model hoặc hết ngân sách). Làm tiếp: hub-eval 44 --resume")
        return 0
    if whole:
        now = {"at": datetime.now().isoformat(timespec="seconds"), "commit": real._git("rev-parse", "--short", "HEAD") + ("+" if real._git("status", "--porcelain", "src") else ""),
               "label": args.label, **score(results, module)}
        print("\n" + "\n".join(compare(now, (real.history(SCORES) or [None])[-1])))
        with SCORES.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(now, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
