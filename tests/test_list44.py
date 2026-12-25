"""The 44-task benchmark itself: every task is graded once, a right result gets all points, nothing gets (almost) none."""
import importlib.util
import json
import re
from concurrent.futures import ThreadPoolExecutor

import pytest

from hub.evals import list44, real_eval

MODULE = list44.load()


def _browser() -> bool:
    try:
        from pathlib import Path

        from playwright.sync_api import sync_playwright
        with sync_playwright() as play:
            return Path(play.chromium.executable_path).exists()
    except Exception:  # noqa: BLE001 - no browser here, for whatever reason
        return False


def test_every_play_takes_the_right_result_and_refuses_nothing(tmp_path):
    ready = [p for p in MODULE.PLAYS if all(importlib.util.find_spec(n) for n in p.needs) and ("playwright" not in p.needs or _browser())]
    assert len(ready) >= 30
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert [bad for found in pool.map(lambda p: list44.check_play(p, tmp_path), ready) for bad in found] == []


def test_each_of_the_44_is_graded_exactly_once(tmp_path):
    names = [name for play in MODULE.PLAYS if "playwright" not in play.needs or _browser()
             for name in play.marks(real_eval._example(list44.as_task(play), tmp_path / play.id, {}))]
    names += list(MODULE.BY_HAND) + ([] if _browser() else ["T10", "T23", "T40"])
    assert sorted(names) == [f"T{n:02d}" for n in range(1, 45)]
    assert sum(weight for weight, _numbers in MODULE.GROUPS.values()) == 100 and sum(len(n) for _w, n in MODULE.GROUPS.values()) == 44


def test_nothing_personal_is_in_the_tasks():
    text = list44.TASKS.read_text(encoding="utf-8") + (list44.SCORES.read_text(encoding="utf-8") if list44.SCORES.is_file() else "")
    assert not re.search(r"[\w.]+@(?:gmail|yahoo|outlook)|C:\\+Users|AIza[\w-]{20}|\b\d{8,10}:[\w-]{30}", text)


def test_points_become_a_score_out_of_100():
    row = lambda points: {"id": "x", "status": "pass", "requests": 1, "seconds": 2, "models": {"m": 1}, "points": points}  # noqa: E731
    everything = list44.score([row({f"T{n:02d}": 3 for n in range(1, 45)})], MODULE)
    assert everything["total"] == 100 and everything["groups"]["Lập trình"] == 20
    assert list44.score([], MODULE)["total"] == pytest.approx(20 / 24, abs=0.1)         # only what was graded by hand
    assert "Khá hơn: T01" in list44.compare({"points": {"T01": 3, "T02": 1}}, {"at": "2026-01-01", "total": 5, "points": {"T01": 1, "T02": 2}})[1]
    assert "TỔNG" in list44.report([row({"T01": 2})], MODULE)


def test_history_and_wrong_names(capsys, monkeypatch, tmp_path):
    from hub.evals import code_eval
    monkeypatch.setattr(list44, "SCORES", tmp_path / "s.jsonl")
    assert code_eval.main(["44", "--history"]) == 0 and "Chưa có lần đo nào" in capsys.readouterr().out
    (tmp_path / "s.jsonl").write_text(json.dumps({"at": "2026-12-25T10:00:00", "commit": "abc", "total": 58.5, "label": "gốc"}) + "\n", encoding="utf-8")
    assert list44.main(["--history"]) == 0 and "58.5/100" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="Không có: khong-co"):
        list44.main(["--only", "khong-co"])


@pytest.mark.skipif(not _browser(), reason="no browser")
@pytest.mark.parametrize(("keeps", "points"), [(True, 3), (False, 2)])
def test_a_page_that_forgets_loses_a_point(tmp_path, keeps, points):
    """The settings button comes first and a tip changes by itself: neither counts as something written down."""
    page = ("<body><button onclick=\"s.hidden=false\">cài đặt</button><p id=s hidden>Mục tiêu 2000</p><button onclick='add()'>+250 ml</button><p id=n></p><p id=t></p>"
            "<script>let v = +(localStorage.v || 0); const show = () => n.textContent = v + ' ml';"
            "function add() { v += 250; " + ("localStorage.v = v; " if keeps else "") + "show() } show(); t.textContent = 'mẹo ' + Math.random()</script></body>")
    play = next(p for p in MODULE.PLAYS if p.id == "nhieu-cach-lam")
    seen = real_eval._example(list44.as_task(play), tmp_path, {"files": {"~/Desktop/a.html": page}})
    assert list44.points(play.marks(seen)) == {"T40": points}


def test_a_web_search_is_not_a_facebook_post(tmp_path):
    play = next(p for p in MODULE.PLAYS if p.id == "bai-facebook")
    seen = real_eval._example(list44.as_task(play), tmp_path, {"replies": ["Hiện chưa có thông tin về quán cà phê sách ở Huế. " + "chữ " * 80 + "\nNguồn: [1](https://a.com)"]})
    assert list44.points(play.marks(seen)) == {"T33": 0}


def test_a_program_that_needs_what_is_not_there_gets_no_points(tmp_path):
    play = next(p for p in MODULE.PLAYS if p.id == "tra-roi-viet")
    marks = {}
    task = list44.as_task(play, marks)
    seen = real_eval._example(task, tmp_path, {"files": {"amlich.py": "import khong_co\n"}, "replies": ["x"]})

    def lacks(*_a, **_k):
        raise RuntimeError("không chạy được bài kiểm tra: sandbox thiếu thư viện khong_co")
    seen.python = lacks
    assert task.check(seen) and list44.points(marks) == {"T24": 0}
