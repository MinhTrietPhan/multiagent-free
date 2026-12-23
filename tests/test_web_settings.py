"""The Cài đặt page of the chat window: what it is told, what it may change, starting the server again."""
import http.client
import json
import os
import re
import threading
import urllib.error
from io import BytesIO

import pytest

from hub import plugins, settings_api
from hub.interfaces.web import launch, settings
from hub.interfaces.web.server import STATIC, Hub, LocalServer
from hub.memory.store import MemoryStore
from hub.tools.mcp import load_mcp_servers, save_mcp_servers


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("HUB_BACKUP_DIR", str(tmp_path / "backup"))
    monkeypatch.setattr(settings_api, "env_path", lambda: tmp_path / ".env")
    monkeypatch.setattr(settings_api, "telegram_state", lambda: {"running": False})
    monkeypatch.chdir(tmp_path)
    return tmp_path


def ask(method, **params):
    return Hub(session=object()).call(f"settings.{method}", params)


def test_everything_is_there_and_no_key_goes_to_the_page(home, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk-secret-value-1234")
    save_mcp_servers({"gh": {"url": "https://example.com/mcp", "headers": {"Authorization": "Bearer very-secret-9876"}},
                      "fs": {"command": "npx", "env": {"TOKEN": "abc-secret-5555", "EMPTY": ""}}})
    got = ask("get")
    text = json.dumps(got, ensure_ascii=False)
    assert not any(key in text for key in ("very-secret", "abc-secret", "secret-value")) and got["mcp"]["servers"]["gh"]["headers"] == {"Authorization": "••••9876"}
    assert got["mcp"]["servers"]["fs"]["env"]["EMPTY"] == "" and got["mcp"]["connectors"] and got["models"]["names"]
    assert {"overview", "env", "code", "plugins", "skills", "memory", "telegram", "backup", "pin"} <= set(got)


def test_a_connection_is_edited_without_typing_its_key_again():
    save_mcp_servers({"gh": {"url": "https://example.com/mcp", "headers": {"Authorization": "Bearer very-secret-9876"}, "allowed_tools": ["a", "b"], "auth": "oauth"}})
    ask("mcpSave", name="git", old_name="gh", entry={"url": "https://example.com/mcp", "headers": {"Authorization": "••••9876", "X": "1"}})
    entry = load_mcp_servers()["git"]
    assert entry["headers"] == {"Authorization": "Bearer very-secret-9876", "X": "1"} and entry["allowed_tools"] == ["a", "b"] and entry["auth"] == "oauth"
    with pytest.raises(ValueError, match="nhập lại"):
        ask("mcpSave", name="git", old_name="git", entry={"url": "https://example.com/mcp", "headers": {"Other": "••••9876"}})
    with pytest.raises(ValueError, match="Đã có"):
        ask("mcpSave", name="git", entry={"command": "x"})
    ask("mcpPatch", name="git", enabled=False, allowed_tools=["b", "new"])
    entry = load_mcp_servers()["git"]
    assert entry["enabled"] is False and entry["allowed_tools"] == ["b"] and entry["headers"]["X"] == "1"
    assert ask("mcpDelete", name="git")["mcp"]["servers"] == {}
    with pytest.raises(ValueError):
        ask("mcpDelete", name="git")


def test_skills_are_written_changed_switched_and_deleted(home):
    ask("skillSave", name="Tóm tắt họp", description="Khi có biên bản", body="1. Đọc\n2. Tóm tắt")
    shown = ask("skillShow", name="tom-tat-hop")
    assert shown["body"] == "1. Đọc\n2. Tóm tắt" and shown["description"] == "Khi có biên bản"
    with pytest.raises(ValueError, match="Đã có"):
        ask("skillSave", name="tom tat hop", body="x")
    got = ask("skillSave", name="hop", old_name="tom-tat-hop", description="d", body="mới")["skills"]
    assert [(s["name"], s["on"], s["own"]) for s in got] == [("hop", True, True)]
    assert ask("skillSwitch", name="hop", on=False)["skills"][0]["on"] is False
    (home / "skills" / "san").mkdir(parents=True)
    (home / "skills" / "san" / "SKILL.md").write_text("x")
    with pytest.raises(ValueError, match="Chỉ xoá"):
        ask("skillDelete", name="san")
    assert [s["name"] for s in ask("skillDelete", name="hop")["skills"]] == ["san"] and not plugins.off_skills()


def test_plugins_memory_backup_and_model(home):
    source = home / "p" / "skills" / "viet"
    source.mkdir(parents=True)
    (source / "SKILL.md").write_text("---\ndescription: d\n---\nx")
    token = ask("plugin", action="look", source=str(home / "p"))["plugin"]["token"]
    got = ask("plugin", action="install", token=token)
    assert got["installed"] == "p" and got["skills"][0]["plugin"] == "p"
    assert ask("plugin", action="switch", name="p", on=False)["plugins"][0]["on"] is False
    assert ask("plugin", action="remove", name="p")["plugins"] == []

    MemoryStore().append_user_memory("thích trả lời ngắn")
    assert ask("memory", add="tôi làm việc buổi sáng")["memory"] == ["thích trả lời ngắn", "Tôi làm việc buổi sáng"]
    assert ask("memory", forget="thích trả lời ngắn")["memory"] == ["Tôi làm việc buổi sáng"]
    for wrong in ({"forget": "thích trả lời ngắn"}, {"add": "mật khẩu của tôi là 123456"}):
        with pytest.raises(ValueError):
            ask("memory", **wrong)
    assert len(ask("backup")["backup"]["copies"]) == 1

    assert ask("model", model="ollama:qwen3")["models"]["chosen"] == "ollama:qwen3" and ask("model", model="")["models"]["chosen"] == ""
    with pytest.raises(ValueError):
        ask("model", model="nobody:x")


def test_a_key_is_tried_without_being_in_the_address():
    seen = []

    def answers(code):
        def opener(request, timeout):
            seen.append(request)
            if code:
                raise urllib.error.HTTPError(request.full_url, code, "x", {}, BytesIO())
            return BytesIO(b"{}")
        return opener
    for code, ok in ((0, True), (401, False), (429, True)):
        assert settings.test_key("GOOGLE_API_KEY", "typed-key", answers(code))["ok"] is ok
    assert "typed-key" not in seen[0].full_url and seen[0].get_header("X-goog-api-key") == "typed-key"
    with pytest.raises(ValueError):
        settings.test_key("HUB_MODELS", "x")


def test_the_switches_show_what_the_code_does_without_a_setting():
    """A switch that was never touched must stand where the code that reads it starts."""
    from hub import draft, images, opener, pc, player, supervisor
    fields = {f["key"]: f for f in settings_api.env_fields() if f["type"] == "bool"}
    source = "\n".join(p.read_text(encoding="utf-8") for p in (settings_api.HUB_DIR / "src" / "hub").rglob("*.py") if p.name != "settings_api.py")
    for key, item in fields.items():
        found = re.search(rf'(?:getenv|_flag)\("{key}"(?:, ?"?(\w*)"?)?\)', source)
        if found:                                    # one name is put together by the code that reads it (HUB_RESEARCH_<source>)
            assert item["default"] is (found[1] not in {"0", "false", "False"}), key
    assert all((draft, images, opener, pc, player, supervisor))


def test_the_server_starts_again_for_the_same_window(home, monkeypatch):
    started = []
    monkeypatch.setattr(LocalServer, "start_again", staticmethod(started.append))
    busy, free = (type("H", (), {"idle": lambda self, now=now: now})() for now in (False, True))
    for hub, code in ((busy, 400), (free, 200)):
        server = LocalServer(hub)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        line = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
        line.request("POST", "/api/restart", b"{}", {"X-Agent-Hub-Token": server.token})
        assert line.getresponse().status == code and server.closing.wait(5 if code == 200 else .1) is (code == 200)
        line.close()
        server.shutdown()
        server.server_close()
    assert started == [f"{server.port} {server.token}"]
    seen = {}

    class Popen:
        def __init__(self, _args, env, **_more):
            seen.update(env)
    launch._start_server(Popen, same="0 abc")
    assert seen[launch.SAME] == "0 abc"
    monkeypatch.setenv(launch.SAME, "0 the-same-token")

    class Quiet:
        def warm_up(self): pass
        def background(self, stop): pass
        def idle(self): return True
        listeners = type("L", (), {"ever": True, "gone_for": lambda self: 99.0})()
    assert launch.serve(0, hub=Quiet()) == 0                       # nobody looks: it ends by itself
    assert launch.SAME not in os.environ and not (home / "data" / "web.json").exists()
    assert LocalServer(Hub(session=object()), 0, "kept").token == "kept"


def test_the_page_has_every_part_the_script_uses():
    page, script = (STATIC / "index.html").read_text(encoding="utf-8"), (STATIC / "settings.js").read_text(encoding="utf-8")
    assert "style=" not in script and "onclick=" not in script and not re.search(r"innerHTML = (?!icon\(|render\()", script)
    for name in set(re.findall(r'\$\("([\w-]+)"\)', script)):
        assert f'id="{name}"' in page, name
    top = [set(re.findall(r"^(?:async )?(?:function|const|let) (\w+)", (STATIC / f).read_text(encoding="utf-8"), re.MULTILINE)) for f in ("app.js", "text.js", "settings.js")]
    assert not (top[0] | top[1]) & top[2]                          # they share one scope: a second function of a name replaces the first
