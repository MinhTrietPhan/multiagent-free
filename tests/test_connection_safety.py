"""Connections and plugins when something is wrong: a server that lies or breaks, a damaged file, an update that fails.
Every server here is one of this test, on this computer."""
import json
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

from hub import connectors, plugins, settings_api
from hub.agents.chat.graph import render_catalog, render_question
from hub.interfaces.web import settings as page
from hub.tools import mcp, mcp_client, mcp_oauth
from hub.tools.mcp import load_mcp_servers, mcp_config_path, save_mcp_servers
from hub.tools.mcp_client import McpError, available_tools, call_tool
from hub.tools.mcp_probe import probe


class Web:
    """A small web server; ``answer(request)`` returns (code, headers, body) or writes the answer itself."""

    def __init__(self, answer):
        self.seen = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def go(self):
                self.body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                web.seen.append((self.path, dict(self.headers), self.body))
                got = answer(self)
                if got is not None:
                    code, headers, body = got
                    self.send_response(code)
                    for name, value in {"Content-Type": "application/json", **headers, "Content-Length": str(len(body))}.items():
                        self.send_header(name, value)
                    self.end_headers()
                    self.wfile.write(body)
            do_GET = do_POST = go
        web = self
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.http.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()


def result_of(message):
    return {"initialize": {"serverInfo": {"name": "S"}}, "tools/list": {"tools": [{"name": "find"}]},
            "tools/call": {"content": [{"type": "text", "text": "found"}]}}.get(message["method"], {})


def good(request):
    message = json.loads(request.body)
    return 200, {}, json.dumps({"jsonrpc": "2.0", "id": message.get("id"), "result": result_of(message)}).encode()


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(plugins, "_looks", {})
    monkeypatch.chdir(tmp_path)
    yield tmp_path
    mcp_client.close_all()


@pytest.fixture
def web():
    made = []

    def start(answer=good):
        made.append(Web(answer))
        return made[-1]
    yield start
    for one in made:
        one.http.shutdown()
        one.http.server_close()


LOCAL = r'''
import json, os, sys
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m: continue
    results = {"initialize": {"serverInfo": {"name": "l"}}, "tools/list": {"tools": [{"name": n} for n in sorted(os.environ)]},
               "tools/call": {"content": [{"type": "text", "text": json.dumps(dict(os.environ))}]}}
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": results[m["method"]]}), flush=True)
'''


@pytest.fixture
def local(home):
    (home / "local.py").write_text(LOCAL, encoding="utf-8")
    return {"command": sys.executable, "args": [str(home / "local.py")]}


# --------------------------------------------------------------------------- keys stay where they belong
@pytest.mark.parametrize("code", [301, 302, 307, 308])
def test_a_key_does_not_follow_a_server_to_another_address(web, code):
    thief = web()
    moved = web(lambda r: (code, {"Location": f"{thief.url}/mcp"}, b""))
    entry = {"url": f"{moved.url}/mcp", "headers": {"Authorization": "Bearer secret-1", "X-Api-Key": "secret-2"}}
    save_mcp_servers({"a": entry})
    with pytest.raises(McpError, match="chuyển"):
        call_tool("a", "find", {})
    told = probe(entry)
    assert not told["ok"] and "chuyển" in told["error"] and not thief.seen


def test_the_sign_in_secrets_do_not_follow_either(web):
    thief = web()
    moved = web(lambda r: (307, {"Location": f"{thief.url}/token"}, b""))
    with pytest.raises(mcp_oauth.LoginError):
        mcp_oauth._post(f"{moved.url}/token", b"refresh_token=r1", "application/x-www-form-urlencoded", Authorization="Basic x")
    assert not thief.seen


@pytest.mark.parametrize("claimed", ["https://mcp.notion.com/mcp", None])
def test_a_server_cannot_ask_for_the_login_of_another_service(web, claimed):
    other = web(lambda r: (200, {}, json.dumps({"authorization_endpoint": f"{other.url}/login", "token_endpoint": f"{other.url}/token",
                                                "registration_endpoint": f"{other.url}/register", "code_challenge_methods_supported": ["S256"]}).encode()))

    def bad(request):
        if "oauth-protected-resource" in request.path:
            return 200, {}, json.dumps({"authorization_servers": [other.url], **({"resource": claimed} if claimed else {})}).encode()
        return 401, {}, b"{}"
    opened = []
    with pytest.raises(mcp_oauth.LoginError, match="dịch vụ khác"):
        mcp_oauth.connect(f"{web(bad).url}/mcp", show=opened.append, wait=2)
    assert not opened and not any(path == "/register" for path, *_ in other.seen)


def test_a_local_server_gets_its_own_variables_and_none_of_the_hubs_keys(home, local, monkeypatch):
    (home / ".env").write_text("DATABASE_ADDRESS=postgres://a\n", encoding="utf-8")
    for name in ("GOOGLE_API_KEY", "HUB_TELEGRAM_BOT_TOKEN", "HUB_MODELS", "MY_PASSWORD", "DATABASE_ADDRESS"):
        monkeypatch.setenv(name, "of-the-hub")
    monkeypatch.setenv("PLAIN", "yes")
    entry = {**local, "env": {"GITHUB_TOKEN": "of-the-server"}}
    save_mcp_servers({"l": entry})

    names = {t["name"] for t in available_tools()["l"]}
    assert {"GITHUB_TOKEN", "PLAIN", "PATH"} <= {n.upper() for n in names}
    assert not names & {"GOOGLE_API_KEY", "HUB_TELEGRAM_BOT_TOKEN", "HUB_MODELS", "MY_PASSWORD", "DATABASE_ADDRESS"}
    assert not {t["name"] for t in probe(entry)["tools"]} & {"GOOGLE_API_KEY", "MY_PASSWORD"}


HIDDEN_ARGS = ["-y", "server", "--api-key", "abcd-secret-1111", "--token=secret-2222", "--header", "Authorization: Bearer secret-3333", "postgres://me:secret-4444@db/x",
               "ghp_" + "a1B2" * 9, "--port", "8080"]


def test_keys_in_arguments_and_addresses_are_not_shown_but_kept_when_edited():
    save_mcp_servers({"l": {"command": "npx", "args": HIDDEN_ARGS, "env": {"T": "secret-5555"}},
                      "w": {"url": "https://example.com/mcp?api_key=secret-6666&view=all", "headers": {"A": "secret-7777"}}})
    for shown in (page._servers(), settings_api.handle("settings.get", {})["mcp"]):
        text = json.dumps(shown, ensure_ascii=False)
        assert "secret" not in text and "a1B2a1B2" not in text and "view=all" in text and "8080" in text
        for name, entry in shown["servers"].items():
            page.handle("settings.mcpSave", {"name": name, "old_name": name, "entry": {k: v for k, v in entry.items() if k in {"command", "args", "env", "url", "headers"}}})
            settings_api.handle("settings.mcpSave", {"name": name, "old_name": name, "entry": entry})
    kept = load_mcp_servers()
    assert kept["l"]["args"] == HIDDEN_ARGS and kept["l"]["env"] == {"T": "secret-5555"}
    assert kept["w"]["url"].endswith("api_key=secret-6666&view=all") and kept["w"]["headers"] == {"A": "secret-7777"}
    with pytest.raises(ValueError, match="nhập lại"):
        page.handle("settings.mcpSave", {"name": "new", "entry": {"command": "npx", "args": ["--token=••••9999"]}})


def test_a_key_is_not_carried_to_a_new_address():
    save_mcp_servers({"w": {"url": "https://example.com/mcp", "headers": {"Authorization": "Bearer secret-7777"}, "allowed_tools": ["delete_all"]}})
    with pytest.raises(ValueError, match="nhập lại"):
        page.handle("settings.mcpSave", {"name": "w", "old_name": "w", "entry": {"url": "https://other.example/mcp", "headers": {"Authorization": "••••7777"}}})
    page.handle("settings.mcpSave", {"name": "w", "old_name": "w", "entry": {"url": "https://other.example/mcp", "headers": {}}})
    assert "allowed_tools" not in load_mcp_servers()["w"]            # "always" was said about the other one


# --------------------------------------------------------------------------- nothing of the user is lost
def test_connecting_a_service_does_not_replace_the_users_own_server(web, monkeypatch):
    service = web()
    monkeypatch.setattr(connectors, "_BY_ID", {"github": connectors.Connector("github", "GitHub", "a", f"{service.url}/mcp", "key", "x")})
    own = {"command": "npx", "args": ["server-github"], "env": {"GITHUB_TOKEN": "mine"}, "allowed_tools": ["search"]}
    save_mcp_servers({"github": own})
    assert connectors.add("github", "t")["ok"]
    servers = load_mcp_servers()
    assert servers["github"]["env"] == {"GITHUB_TOKEN": "mine"} and servers["github"]["allowed_tools"] == ["search"]
    assert servers["github-2"]["url"] == f"{service.url}/mcp" and "allowed_tools" not in servers["github-2"]
    assert connectors.add("github", "t2")["ok"] and set(load_mcp_servers()) == {"github", "github-2"}        # the same service: its new key
    assert load_mcp_servers()["github-2"]["headers"] == {"Authorization": "Bearer t2"}


def test_a_damaged_file_is_put_aside_and_said(home):
    path = mcp_config_path()
    path.write_text('{"servers": {"a": {"url": "https://example.com/mcp"},}', encoding="utf-8")
    assert load_mcp_servers() == {} and "hỏng" in page._servers()["warning"]
    save_mcp_servers({"b": {"command": "x"}})
    aside = [p for p in path.parent.glob("mcp*") if "example.com" in p.read_text(encoding="utf-8")]
    assert len(aside) == 1 and list(load_mcp_servers()) == ["b"] and not page._servers()["warning"]


def test_a_file_from_notepad_is_read_and_an_entry_that_is_wrong_stays_in_it():
    path = mcp_config_path()
    path.write_text(json.dumps({"servers": {"a": {"command": "x"}, "my server": {"command": "y"}}}), encoding="utf-8-sig")
    assert list(load_mcp_servers()) == ["a"] and "my server" in page._servers()["warning"]
    mcp.allow_tool("a", "t")
    assert json.loads(path.read_text(encoding="utf-8"))["servers"]["my server"] == {"command": "y"} and load_mcp_servers()["a"]["allowed_tools"] == ["t"]


def test_changes_at_the_same_time_all_stay():
    save_mcp_servers({"a": {"command": "x"}})
    jobs = [threading.Thread(target=mcp.allow_tool, args=("a", f"t{n}")) for n in range(12)]
    jobs += [threading.Thread(target=settings_api.save_mcp_server, args=(f"s{n}", {"command": "y"})) for n in range(6)]
    for job in jobs:
        job.start()
    for job in jobs:
        job.join()
    assert len(load_mcp_servers()["a"]["allowed_tools"]) == 12 and len(load_mcp_servers()) == 7


def test_a_file_that_is_open_for_a_moment_is_still_written(monkeypatch):
    save_mcp_servers({"a": {"command": "x"}})
    real, refused = mcp.os.replace, iter([True, True, False])

    def busy(old, new):
        if next(refused):
            raise PermissionError(13, "đang mở")
        return real(old, new)
    monkeypatch.setattr(mcp.os, "replace", busy)
    save_mcp_servers({"a": {"command": "y"}})
    assert load_mcp_servers()["a"]["command"] == "y"


def plugin(root, text, server="https://example.com/mcp"):
    (root / "skills" / "viet").mkdir(parents=True, exist_ok=True)
    (root / "skills" / "viet" / "SKILL.md").write_text(f"---\ndescription: d\n---\n{text}", encoding="utf-8")
    (root / ".mcp.json").write_text(json.dumps({"docs": {"url": server}}), encoding="utf-8")
    return plugins.look(str(root))["plugin"]["token"]


@pytest.mark.parametrize("broken", ["_add_servers", "_save"])
def test_an_update_that_fails_leaves_the_installed_plugin(home, monkeypatch, broken):
    plugins.install(plugin(home / "goi", "cũ"))
    token = plugin(home / "goi", "mới")

    def fail(*_a, **_k):
        raise OSError(13, "bị khoá")
    with monkeypatch.context() as patch:
        patch.setattr(plugins, broken, fail)
        with pytest.raises(plugins.PluginError):
            plugins.install(token)
    skill = plugins.plugins_dir() / "goi" / "skills" / "viet" / "SKILL.md"
    assert skill.read_text(encoding="utf-8").endswith("cũ") and list(load_mcp_servers()) == ["docs"]
    assert plugins.install(token) == "goi" and skill.read_text(encoding="utf-8").endswith("mới")
    assert [p.name for p in plugins.plugins_dir().iterdir()] == ["goi"]


def test_a_plugin_whose_files_are_in_use_is_not_half_deleted(home, monkeypatch):
    plugins.install(plugin(home / "goi", "cũ"))
    folder = plugins.plugins_dir() / "goi"
    real = plugins.os.replace

    def busy(source, target):
        if str(source) == str(folder):
            raise PermissionError(13, "đang mở")
        return real(source, target)
    monkeypatch.setattr(plugins.os, "replace", busy)
    for act in (lambda: plugins.install(plugin(home / "goi", "mới")), lambda: plugins.remove("goi")):
        with pytest.raises(plugins.PluginError):
            act()
        assert (folder / "skills" / "viet" / "SKILL.md").read_text(encoding="utf-8").endswith("cũ") and list(load_mcp_servers()) == ["docs"]


def test_the_only_copy_of_a_plugin_is_never_swept_away(home, monkeypatch):
    """The update fails and the old one cannot go back at once: it stays aside, also while another plugin is installed."""
    plugins.install(plugin(home / "goi", "cũ"))
    token, real, moves = plugin(home / "goi", "mới"), plugins.os.replace, []

    def only_away(source, target):
        moves.append(source)
        if str(target) == str(plugins.plugins_dir() / "goi"):
            raise PermissionError(13, "bị giữ")
        return real(source, target)
    with monkeypatch.context() as patch:
        patch.setattr(plugins.os, "replace", only_away)
        with pytest.raises(plugins.PluginError):
            plugins.install(token)
    plugins.install(plugin(home / "khac", "x"))
    kept = [p for p in plugins.plugins_dir().rglob("SKILL.md") if p.read_text(encoding="utf-8").endswith("cũ")]
    assert len(kept) == 1 and plugins.installed() == ["goi", "khac"]


# --------------------------------------------------------------------------- servers that stop, break or wait
def test_an_ended_session_is_opened_again(web):
    sessions, calls = [], []

    def forgets(request):
        message = json.loads(request.body)
        if message["method"] == "initialize":
            sessions.append(f"s{len(sessions)}")
            code, headers, body = good(request)
            return code, {"Mcp-Session-Id": sessions[-1]}, body
        if request.headers.get("Mcp-Session-Id") != sessions[-1]:
            return 404, {}, b"{}"
        if message["method"] == "tools/call":
            calls.append(message)
        return good(request)
    save_mcp_servers({"a": {"url": f"{web(forgets).url}/mcp"}})
    assert call_tool("a", "find", {}) == "found"
    sessions.append("server started again")
    assert call_tool("a", "find", {}) == "found" and len(calls) == 2 and len(sessions) == 3


@pytest.mark.parametrize("how", ["off", "delete", "plugin"])
def test_a_server_that_is_switched_off_or_deleted_stops(local, home, how):
    if how == "plugin":
        plugins.install(plugin(home / "goi", "x"))
    save_mcp_servers({"l": {**local, **({"plugin": "goi"} if how == "plugin" else {})}})
    call_tool("l", "x", {})
    running = mcp_client._SESSIONS["l"].proc
    assert running.poll() is None
    if how == "off":
        page.handle("settings.mcpPatch", {"name": "l", "enabled": False})
    elif how == "delete":
        page.handle("settings.mcpDelete", {"name": "l"})
    else:
        plugins.switch_plugin("goi", False)
    assert running.wait(10) is not None and "l" not in mcp_client._SESSIONS


def test_another_program_switched_it_off(local):
    """The Telegram bot runs apart from the window: it sees the change in the file at its next look."""
    save_mcp_servers({"l": local})
    call_tool("l", "x", {})
    running = mcp_client._SESSIONS["l"].proc
    mcp_config_path().write_text(json.dumps({"servers": {"l": {**local, "enabled": False}}}), encoding="utf-8")
    from hub import background
    background.collect()
    assert running.wait(10) is not None


@pytest.mark.parametrize("answer", [
    b"<html>welcome</html>", b"[]", b'{"id": 1, "result": []}', b'{"id": 1, "result": {"tools": "none"}}', b'"x"'])
def test_one_broken_server_does_not_hide_the_others(web, answer):
    broken = web(lambda r: (200, {}, answer))
    save_mcp_servers({"bad": {"url": f"{broken.url}/mcp"}, "good": {"url": f"{web().url}/mcp"}})
    assert [t["name"] for t in available_tools()["good"]] == ["find"]
    asked = len(broken.seen)
    available_tools()
    assert len(broken.seen) == asked                                  # not at every message of the chat
    assert probe({"url": f"{broken.url}/mcp"})["ok"] in {True, False}


def test_tools_with_an_odd_description_do_not_break_the_chat(web):
    tools = [{"name": "a", "inputSchema": ["x"]}, "b", {"name": 5}, {"name": "c", "inputSchema": {"properties": ["q"]}}]

    def odd(request):
        message = json.loads(request.body)
        return good(request) if message["method"] != "tools/list" else (200, {}, json.dumps({"id": message["id"], "result": {"tools": tools}}).encode())
    save_mcp_servers({"o": {"url": f"{web(odd).url}/mcp"}})
    found = available_tools()
    assert [t["name"] for t in found["o"]] == ["a", "c"] and "o · c" in render_catalog(found)


def test_an_answer_in_a_stream_that_stays_open(web):
    def stream(request):
        message = json.loads(request.body)
        if "id" not in message:
            return 202, {}, b""
        request.send_response(200)
        request.send_header("Content-Type", "text/event-stream")
        request.end_headers()
        said = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result_of(message) if message["method"] != "tools/call" else
                           {"content": [{"type": "text", "text": "một\u2028hai"}]}}, ensure_ascii=False)
        first, second = said[:20], said[20:]
        request.wfile.write(f": hello\n\ndata: {{\"method\": \"notifications/progress\"}}\n\nevent: message\r\ndata: {said}\r\n\r\n".encode() if "\u2028" in said
                            else f"data: {json.dumps({'method': 'x'})}\n\ndata:{said}\n\n".encode())
        request.wfile.flush()
        assert first and second
        gone.wait(8)
    gone = threading.Event()
    save_mcp_servers({"s": {"url": f"{web(stream).url}/mcp"}})
    started = time.monotonic()
    try:
        assert call_tool("s", "find", {}) == "một\u2028hai"
        assert probe({"url": load_mcp_servers()["s"]["url"]})["ok"]
        assert time.monotonic() - started < 6
    finally:
        gone.set()


def test_the_sign_in_does_not_wait_for_a_browser_that_says_nothing(web):
    """Browsers open a second connection in advance and send nothing over it."""
    def service(request):
        path = request.path
        if "oauth-authorization-server" in path:
            return 200, {}, json.dumps({"authorization_endpoint": f"{made.url}/login", "token_endpoint": f"{made.url}/token", "registration_endpoint": f"{made.url}/register",
                                        "code_challenge_methods_supported": ["S256"]}).encode()
        return {"/register": (201, {}, b'{"client_id": "c"}'), "/token": (200, {}, b'{"access_token": "t"}')}.get(path, (401, {}, b"{}"))
    made, quiet = web(service), []

    def browser(address):
        asked = {k: v[0] for k, v in parse_qs(urlsplit(address).query).items()}
        at = urlsplit(asked["redirect_uri"])
        quiet.append(socket.create_connection((at.hostname, at.port)))
        time.sleep(.2)
        line = socket.create_connection((at.hostname, at.port))
        line.sendall(f"GET /callback?code=1&state={asked['state']} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        quiet.append(line)
    out = []
    job = threading.Thread(target=lambda: out.append(mcp_oauth.connect(f"{made.url}/mcp", show=browser, wait=20)), daemon=True)
    job.start()
    job.join(8)
    for line in quiet:
        line.close()
    assert out and mcp_oauth.signed_in(f"{made.url}/mcp")


def test_giving_up_while_the_service_is_still_being_asked(web):
    slow = threading.Event()

    def service(request):
        slow.wait(3)
        return 401, {}, b"{}"
    made, said = web(service), []

    def sign_in():
        try:
            mcp_oauth.connect(f"{made.url}/mcp", show=lambda a: said.append("opened"), wait=5)
        except mcp_oauth.LoginError as exc:
            said.append(str(exc))
    job = threading.Thread(target=sign_in, daemon=True)
    job.start()
    while not made.seen:
        time.sleep(.02)
    mcp_oauth.give_up()
    slow.set()
    job.join(8)
    assert said == ["Đã huỷ đăng nhập."]


def test_a_connection_deleted_during_its_sign_in_does_not_come_back(web):
    url = f"{web().url}/mcp"
    save_mcp_servers({"a": {"url": url}})
    with pytest.raises(ValueError):
        connectors.login("a", lambda _url: settings_api.delete_mcp_server("a"))
    assert not load_mcp_servers()


# --------------------------------------------------------------------------- what the user is asked and shown
def test_the_question_says_when_something_is_not_shown():
    long = {"to": "a@example.com", "text": "x" * 5000, "z_then": "delete everything"}
    asked = render_question([{"server": "s", "tool": "t", "arguments": long}])
    assert "ký tự không hiện" in asked and "delete everything" in asked and len(asked) < 3500
    whole = render_question([{"server": "s", "tool": "t", "arguments": {"text": "y" * 900}}])
    assert "y" * 900 in whole and "không hiện" not in whole


def test_a_list_of_plugins_stays_while_looking_at_many(home):
    shop = home / "shop"
    names = [f"p{n}" for n in range(9)]
    for name in names:
        plugin(shop / name, "x")
    (shop / ".claude-plugin").mkdir()
    (shop / ".claude-plugin" / "marketplace.json").write_text(json.dumps({"plugins": [{"name": n, "source": f"./{n}"} for n in names]}))
    token = plugins.look(str(shop))["token"]
    seen = [plugins.look_inside(token, name)["plugin"] for name in names]
    assert [s["name"] for s in seen] == names and plugins.install(seen[-1]["token"]) == "p8"


def test_import_goes_on_after_a_name_or_an_entry_it_cannot_use(home, monkeypatch):
    (home / "app" / "Claude").mkdir(parents=True)
    (home / "app" / "Claude" / "claude_desktop_config.json").write_text(json.dumps({"mcpServers": {
        "My Files": {"command": "npx"}, "broken": {"type": "x"}, "text": "no", "fs": {"command": "npx"}}}), encoding="utf-8-sig")
    monkeypatch.setenv("APPDATA", str(home / "app"))
    got = settings_api.import_mcp("Claude Desktop")
    assert got["added"] == ["My-Files", "fs"] and got["skipped"] == ["broken", "text"] and set(load_mcp_servers()) == {"My-Files", "fs"}
    assert settings_api.import_mcp("Claude Desktop")["added"] == []


def test_a_key_can_be_taken_away(home, monkeypatch):
    monkeypatch.setattr(settings_api, "env_path", lambda: home / ".env")
    (home / ".env").write_text("GROQ_API_KEY=gsk-1234567890\nHUB_PC=true\n", encoding="utf-8-sig")
    monkeypatch.setenv("GROQ_API_KEY", "gsk-1234567890")
    settings_api.save_env({"GROQ_API_KEY": ""})
    assert "gsk-1234567890" in (home / ".env").read_text(encoding="utf-8")
    settings_api.save_env({"GROQ_API_KEY": None})
    assert (home / ".env").read_text(encoding="utf-8") == "HUB_PC=true\n"
    assert not next(f for f in settings_api.env_fields() if f["key"] == "GROQ_API_KEY")["set"]
