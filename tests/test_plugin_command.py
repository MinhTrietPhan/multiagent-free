"""/plugin: look first, install after a yes, a list of plugins, on and off, remove; who may use it."""
import json

import pytest

from hub import act, plugins, quick
from hub.plugin_command import as_command, plugin_command
from hub.quick import Context
from hub.skills import SkillRegistry

PHONE = Context("telegram", 7, 7)


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(plugins, "_looks", {})
    monkeypatch.setattr("hub.plugin_command._last", {})
    return tmp_path


def make(root, name, skills=("tom-tat",), server=False):
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": name, "description": f"Bộ {name}", "version": "1.2"}), encoding="utf-8")
    for skill in skills:
        (root / "skills" / skill).mkdir(parents=True)
        (root / "skills" / skill / "SKILL.md").write_text(f"---\ndescription: Việc {skill}\n---\nx", encoding="utf-8")
    if server:
        (root / ".mcp.json").write_text(json.dumps({"docs": {"command": "node", "args": ["a.js"]}}), encoding="utf-8")
    return root


def run(arg, ctx=PHONE):
    return plugin_command(arg, ctx)


def tap(reply, row=0, col=0, ctx=PHONE):
    command = reply.buttons[row][col][1]
    assert len(f"q|{command}".encode()) <= 64
    return run(command.removeprefix("/plugin "), ctx)


def test_look_install_switch_and_remove(home):
    (home / "bộ của tôi").mkdir()
    source = make(home / "bộ của tôi" / "src", "viet-bai", server=True)
    assert "Chưa cài" in run("")
    seen = run(str(source))
    assert "viet-bai" in seen and "tom-tat" in seen and "node a.js" in seen and plugins.installed() == []
    done = tap(seen)
    assert "Đã cài" in done and plugins.installed() == ["viet-bai"] and "đang tắt" in done
    assert "viet-bai" in run("") and "1 skill" in run("")
    off = run("tắt viet-bai")
    assert "Đã tắt" in off and SkillRegistry().load_all() == []
    assert "Đã bật" in tap(off) and [s.name for s in SkillRegistry().load_all()] == ["tom-tat"]
    assert "Đã tắt skill" in run("tắt tom-tat") and SkillRegistry().load_all() == []
    assert "Đã bật skill" in run("bật tom-tat")
    asked = run("gỡ viet-bai")
    assert plugins.installed() == ["viet-bai"] and quick.is_serious(asked.buttons[0][0][1])      # asked, nothing removed yet
    assert "Đã gỡ" in tap(asked) and plugins.installed() == [] and source.is_dir()


def test_a_list_of_plugins_is_chosen_from_by_number(home):
    root = home / "market"
    for name in ("alpha", "beta"):
        make(root / name, name, (f"{name}-skill",))
    (root / ".claude-plugin").mkdir()
    (root / ".claude-plugin" / "marketplace.json").write_text(json.dumps({"plugins": [
        {"name": n, "source": f"./{n}", "description": f"Mô tả {n}"} for n in ("beta", "alpha")]}), encoding="utf-8")
    listed = run(str(root))
    assert "1. **alpha**" in listed and "2. **beta**" in listed and plugins.installed() == []
    assert "beta-skill" in run("2") and "alpha-skill" in tap(listed)
    found = run("tìm mô tả beta")
    assert "2. **beta**" in found and "alpha" not in found
    assert "beta-skill" in run("2") and "Đã cài" in run("cài") and plugins.installed() == ["beta"]
    assert "không có số 9" in run("9").casefold()
    make(home / "market2", "beta", ("moi",))
    assert "đã cài" in run("cập nhật beta").casefold() and "Đã cài" in run("cài")
    assert "Chưa xem" in run("cài", Context("telegram", 8, 8))                         # another chat has its own list


def test_what_goes_wrong_is_said_in_a_sentence(home):
    for arg, part in (("gỡ khong-co", "Không có plugin"), ("tắt khong-co", "Không có plugin hay skill"), ("cài", "Chưa xem"),
                      (str(home / "nowhere"), "Không có thư mục"), ("cái gì vậy", "github.com"), ("3", "Chưa xem"), ("cài 0123456789abcdef", "cũ")):
        reply = run(arg)
        assert part in reply and not reply.ok, arg


def test_only_the_user_starts_it(home):
    command = next(c for c in quick.COMMANDS if c.name == "plugin")
    assert command.private and "plugin" not in act.ACTIONS
    (result,) = act.run([f"/plugin {home}"], "cài plugin này", ctx=PHONE)
    assert not result.ran
    assert "tự gõ" in run(str(home), Context("schedule", 7, 7)) and "Chưa cài" in run("", Context("schedule", 7, 7))


@pytest.mark.parametrize("text, command", [
    ("cài plugin https://github.com/chu/repo", "/plugin https://github.com/chu/repo"),
    ("cài giúp tôi repo skill này https://github.com/chu/repo/tree/main/skills/x nhé", "/plugin https://github.com/chu/repo/tree/main/skills/x"),
    ("thêm skill từ github.com/chu/repo", "/plugin github.com/chu/repo"),
    ("cài plugin chu/repo", "/plugin chu/repo"),
    ("gỡ plugin viet-bai", "/plugin gỡ viet-bai"), ("tắt plugin viet-bai đi", "/plugin tắt viet-bai"),
    ("xem các plugin đã cài", "/plugin"),
    ("cách cài plugin cho vs code", None), ("cài plugin eslint cho dự án", None), ("tắt nhạc", None),
    ("review giúp tôi https://github.com/chu/repo", None), ("viết plugin cho chrome", None), ("https://github.com/chu/repo", None),
])
def test_sentences(text, command):
    assert as_command(text) == command
