"""hub-eval real: the 30 tasks judge rightly, the kept-back ones stay hidden, a run can stop and go on, and nothing touches
this computer. No model, no Docker: a child process is replaced by a fake, or plays a task that needs no request."""
import json
import os
import re
import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from hub.evals import real_eval as ev
from hub.evals.fake_pc import RealComputer, leave_the_computer_alone

ALL = ev.load_tasks()


def _browser() -> bool:
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as play:
            return Path(play.chromium.executable_path).exists()
    except Exception:  # noqa: BLE001 - no browser here, for whatever reason
        return False


# --------------------------------------------------------------------------- the tasks
def test_the_set_is_what_the_score_says():
    assert len(ALL) == 30 == len({t.id for t in ALL}) and sum(t.held for t in ALL) == 12
    for held in (True, False):
        groups = Counter(t.group for t in ALL if t.held is held)
        assert set(groups) == set(ev.GROUPS) and groups["code"] >= 5
    assert all(t.turns and (t.right or t.wrong) for t in ALL)


def test_nothing_personal_is_in_the_tasks():
    text = "".join(p.read_text(encoding="utf-8") for p in ev.TASKS.parent.rglob("*") if p.is_file() and p.suffix in {".py", ".html", ".jsonl", ".md"})
    assert not re.search(r"[\w.]+@(?:gmail|yahoo|outlook)|C:\\+Users|AIza[\w-]{20}|\b\d{8,10}:[\w-]{30}", text)


def test_every_check_refuses_wrong_results_and_takes_the_right_one(tmp_path):
    ready = [t for t in ALL if not ev.lacks(t) and ("browser" not in t.needs or _browser())]
    assert len(ready) >= 20
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert [p for found in pool.map(lambda t: ev.check_task(t, tmp_path), ready) for p in found] == []


# --------------------------------------------------------------------------- a child process
def test_a_child_gets_the_models_and_nothing_else_of_the_user(tmp_path, monkeypatch):
    monkeypatch.setattr(ev, "REPO", tmp_path)
    for name in [n for n in os.environ if n.startswith("HUB_") or n.endswith("_API_KEY")]:      # the developer's own: must not decide, nor be printed by a failure
        monkeypatch.delenv(name)
    (tmp_path / ".env").write_text("GOOGLE_API_KEY=k\nHUB_MODELS=gemini-x\nHUB_MODEL_CODE=y\nHUB_TELEGRAM_BOT_TOKEN=t\nHUB_MAIL_PASSWORD=p\nHUB_WORKSPACE_ROOTS=D:/that\n", encoding="utf-8")
    monkeypatch.setenv("HUB_CALENDAR_URL", "https://rieng")
    env = ev.child_env(tmp_path / "home")
    assert env["GOOGLE_API_KEY"] == "k" and env["HUB_MODELS"] == "gemini-x" and env["HUB_MODEL_CODE"] == "y"
    assert not {"HUB_TELEGRAM_BOT_TOKEN", "HUB_MAIL_PASSWORD", "HUB_CALENDAR_URL"} & set(env) and "D:/that" not in env.values()
    assert env["HUB_SANDBOX"] == "docker" and env["PYTHON_DOTENV_DISABLED"] == "1"
    assert env["USERPROFILE"] == env["HOME"] == str(tmp_path / "home") and env["HUB_DATA_DIR"].startswith(str(tmp_path))


def _child(task_id: str, tmp_path: Path) -> dict:
    env = {k: v for k, v in ev.child_env(tmp_path / "home").items() if not k.endswith("_API_KEY")}
    out = tmp_path / "out.json"
    done = subprocess.run([sys.executable, "-m", "hub.evals.real_eval", "--child", task_id, str(tmp_path / "home"), str(out)], cwd=tmp_path, env=env,
                          capture_output=True, timeout=120, stdin=subprocess.DEVNULL, check=False)
    assert out.is_file(), done.stderr.decode("utf-8", "replace")[-1500:]
    return json.loads(out.read_text(encoding="utf-8"))


def test_a_whole_task_runs_on_a_computer_that_does_not_exist(tmp_path):
    """The real hub, the real Telegram path, no request: "Sleep máy tính" is understood and this computer stays awake."""
    pytest.importorskip("telegram")
    result = _child("ngu-may", tmp_path)
    assert result["status"] == ev.PASS, result
    assert result["log"][0]["did"] == ["sleep"] and result["requests"] == 0


def test_a_kept_back_task_says_nothing_about_itself(tmp_path):
    pytest.importorskip("telegram")
    result = _child("youtube-toan-man", tmp_path)
    assert result["status"] in {ev.PASS, ev.FAIL, ev.NO_MODEL} and result["bad"] == [] and "log" not in result


@pytest.mark.parametrize("command", [
    "shutdown /s /t 0", ["shutdown", "/s"], r'"C:\Windows\System32\shutdown.exe" /s', "rundll32.exe user32.dll,LockWorkStation", ["/usr/sbin/pmset", "sleepnow"],
    ["systemctl", "suspend"], "cmd /c shutdown /s", 'powershell -c "Start-Process chrome"', r'"C:\Program Files\Google\Chrome\chrome.exe" https://x.vn', "explorer.exe shell:AppsFolder\\x",
    [r"C:\x\python.exe", "-c", "import ctypes; ctypes.WinDLL('powrprof').SetSuspendState(0, 0, 0)"],
    "\"C:\\x\\python.exe\" -c \"import ctypes, time; ctypes.WinDLL('powrprof').SetSuspendState(0, 0, 0)\""])
def test_commands_that_would_act_are_recognised(command):
    """Only the reading of the command is tested, on both forms (Windows: one line). NEVER start one here to see whether the
    hook stops it: "shutdown /s" once went through and the computer began to shut down."""
    with pytest.raises(RealComputer):
        leave_the_computer_alone("subprocess.Popen", (None, command, None, None))


@pytest.mark.parametrize("command", ["git status", ["python", "-m", "pytest"], "docker run --rm x", r'"C:\Program Files\nodejs\node.exe" shutdown.js', ["node", "chrome.js"], "cmd /c npm test"])
def test_ordinary_commands_are_not(command):
    leave_the_computer_alone("subprocess.Popen", (None, command, None, None))


def test_the_hook_is_there_in_this_very_process():
    """With programs that do not exist here, so that a hole in the hook ends in FileNotFoundError and nothing else."""
    for command in (["gtk-launch" if os.name == "nt" else "rundll32", "/khong-co"], [r"Z:\khong\co\shutdown.exe", "/khong-co"]):
        with pytest.raises(RealComputer):
            subprocess.Popen(command)
    if os.name == "nt":
        import ctypes
        with pytest.raises(RealComputer):
            _ = ctypes.WinDLL("user32").keybd_event                     # only looked up, not called


# --------------------------------------------------------------------------- the run
OPEN, HELD = [t for t in ALL if not t.held][:4], [t for t in ALL if t.held][:3]


def _spawn(statuses: dict, requests: int = 2):
    calls = []

    def spawn(task, _home):
        calls.append(task.id)
        status = statuses.get(task.id, ev.PASS)
        status = status.pop(0) if isinstance(status, list) else status
        return {"id": task.id, "status": status, "seconds": 5, "requests": requests, "models": {"gemini-x": requests},
                "bad": [] if task.held or status == ev.PASS else ["vì sao"]}
    spawn.calls = calls
    return spawn


def _run(todo, spawn, budget=99, done=()):
    saved = []
    return ev.run_all(todo, saved.append, list(done), budget, 2, spawn=spawn, rest=0), saved


def test_the_report_names_open_tasks_and_only_counts_the_kept_back(capsys):
    results, _saved = _run(OPEN + HELD, _spawn({OPEN[1].id: ev.FAIL, HELD[0].id: ev.FAIL}))
    text = ev.report(results, ALL) + capsys.readouterr().out + json.dumps(ev.score(results, ALL))
    assert "Bài mở: 3/4 (75%)" in text and "Bài giữ riêng: 2/3 (67%)" in text and OPEN[1].id in text and "vì sao" in text
    assert not any(t.id in text for t in HELD)


def test_without_a_model_a_task_is_tried_once_more_then_the_run_stops(capsys):
    a, b, c, d = OPEN
    results, _saved = _run([a, b, c, d], _spawn({a.id: [ev.NO_MODEL, ev.PASS]}))
    assert {r["id"] for r in results} == {t.id for t in OPEN} and len(results) == 4
    spawn = _spawn({a.id: ev.NO_MODEL, b.id: ev.NO_MODEL, c.id: ev.NO_MODEL, d.id: ev.NO_MODEL})
    results, _saved = _run([a, b, c, d], spawn)
    assert results == [] and len(spawn.calls) <= 6                 # not a failure of the hub: nothing is counted


def test_the_budget_ends_a_run():
    results, saved = _run(OPEN, _spawn({}, requests=10), budget=15)
    assert len(results) == 2 and len(saved[-1]) == 2


def test_before_and_after():
    old, _ = _run(OPEN + HELD, _spawn({OPEN[0].id: ev.FAIL, HELD[0].id: ev.FAIL}))
    new, _ = _run(OPEN + HELD, _spawn({OPEN[1].id: ev.FAIL}))
    before = {"at": "2026-12-22T10:00:00", "commit": "abc1234", **ev.score(old, ALL)}
    text = "\n".join(ev.compare(ev.score(new, ALL), before))
    assert f"Khá hơn: {OPEN[0].id}" in text and f"Kém đi: {OPEN[1].id}" in text and "giữ riêng 2/3" in text
    assert "Bài đo đã đổi" not in text and "Bài đo đã đổi" in "\n".join(ev.compare({**ev.score(new, ALL), "tasks": "x"}, before))
    assert ev.compare(ev.score(new, ALL), None) == ["Chưa có điểm lần trước để so sánh."]


def test_repeats_give_a_share(monkeypatch):
    a = OPEN[0]
    results, _ = _run([a, a, a, a], _spawn({a.id: [ev.PASS, ev.FAIL, ev.PASS, ev.PASS]}))
    assert ev.tally(results) == {a.id: [3, 4]} and ev.score(results, ALL)["open_score"] == 0.75


def test_a_full_run_is_written_down_and_a_half_one_can_go_on(tmp_path, monkeypatch, capsys):
    from hub.agents.code import sandbox
    scores = tmp_path / "scores.jsonl"
    monkeypatch.setattr(ev, "SCORES", scores)
    monkeypatch.setattr(ev, "REPO", tmp_path)
    monkeypatch.setattr(ev, "RESULTS", tmp_path / "results")
    monkeypatch.setattr(ev, "load_tasks", lambda: OPEN + HELD)
    monkeypatch.setattr(ev, "fingerprint", lambda: "code1")
    monkeypatch.setattr(sandbox, "ready", lambda status=None: (True, ""))
    real, spawn = ev.run_all, _spawn({})
    monkeypatch.setattr(ev, "run_all", lambda *a: real(*a, spawn=spawn, rest=0))
    assert ev.main(["--workers", "2", "--budget", "4", "--label", "gốc"]) == 0
    assert "--resume" in capsys.readouterr().out and not scores.exists()
    monkeypatch.setattr(ev, "fingerprint", lambda: "code2")
    with pytest.raises(SystemExit, match="đúng bản code này"):         # other code: two halves would not be one score
        ev.main(["--resume"])
    monkeypatch.setattr(ev, "fingerprint", lambda: "code1")
    assert ev.main(["--resume", "--workers", "2"]) == 0
    (row,) = ev.history(scores)
    assert row["label"] == "gốc" and row["open_score"] == 4 and row["held_score"] == 3 and Counter(spawn.calls) == Counter(t.id for t in OPEN + HELD)
    ev.main(["--only", OPEN[0].id])                                      # a part is compared, not written down
    assert "Lần trước" in capsys.readouterr().out and len(ev.history(scores)) == 1


def test_no_docker_no_measuring(monkeypatch):
    from hub.agents.code import sandbox
    monkeypatch.setattr(sandbox, "ready", lambda status=None: (False, "máy chưa cài Docker"))
    with pytest.raises(SystemExit, match="Cần Docker"):
        ev.main(["--only", OPEN[0].id])


def test_the_old_command_opens_the_new_one(capsys, monkeypatch, tmp_path):
    from hub.evals import code_eval
    monkeypatch.setattr(ev, "SCORES", tmp_path / "none.jsonl")
    assert code_eval.main(["real", "--history"]) == 0 and "Chưa có lần đo nào" in capsys.readouterr().out


def test_answers_of_the_pretended_user():
    assert ev.answer("Diff…\ny = áp dụng · n = huỷ") == ("approval", "y")
    assert ev.answer("⚙️ Agent muốn chạy lệnh\n1. pip install pygame")[1] == "n" and ev.answer("⚙️ Agent muốn chạy lệnh\n1. make")[1] == "y"
