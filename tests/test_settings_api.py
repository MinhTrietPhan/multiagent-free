"""Settings page backend: .env editing (secrets never returned), Code Agent settings, MCP store and probe."""
import io
import json
import os
import sys

import pytest

from hub import settings_api
from hub.tools import mcp as mcp_mod
from hub.tools.mcp_probe import probe

FAKE_MCP = r'''
import json, sys
print("booting", file=sys.stderr)
print("not json log line", flush=True)
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("method") == "initialize":
        out = {"jsonrpc": "2.0", "id": msg["id"], "result": {"protocolVersion": "2025-03-26", "capabilities": {},
               "serverInfo": {"name": "fake", "version": "1.0"}}}
    elif msg.get("method") == "tools/list":
        out = {"jsonrpc": "2.0", "id": msg["id"], "result": {"tools": [{"name": "echo", "description": "Echo  text"}]}}
    else:
        continue
    print(json.dumps(out), flush=True)
'''


@pytest.fixture
def envdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("# my comment\nGOOGLE_API_KEY=AIzaSECRETVALUE1234\nOTHER=keep me\n"
                                   "HUB_MODEL_QA=old\nHUB_MODEL_QA=dup\n", encoding="utf-8")
    for key in ("GOOGLE_API_KEY", "HUB_MODEL_QA", "HUB_MODEL_CODE", "HUB_REDACT"):
        monkeypatch.delenv(key, raising=False)
    return tmp_path


def test_env_fields_never_return_secret_values(envdir):
    fields = {f["key"]: f for f in settings_api.env_fields()}
    key = fields["GOOGLE_API_KEY"]
    assert key["set"] and key["value"] == "" and key["hint"] == "••••1234"
    assert "SECRETVALUE" not in json.dumps(settings_api.get_all(), ensure_ascii=False)
    assert fields["HUB_MODEL_QA"]["value"] == "dup"


def test_save_env_updates_in_place_and_keeps_other_lines(envdir):
    result = settings_api.save_env({"HUB_MODEL_QA": "gemini-2.5-flash", "HUB_MODEL_CODE": "gemini-2.5-pro",
                                    "GOOGLE_API_KEY": "", "HUB_REDACT": "on"})
    text = (envdir / ".env").read_text(encoding="utf-8")
    assert "# my comment" in text and "OTHER=keep me" in text
    assert "GOOGLE_API_KEY=AIzaSECRETVALUE1234" in text          # empty secret = unchanged
    assert text.count("HUB_MODEL_QA=") == 1 and "HUB_MODEL_QA=gemini-2.5-flash" in text
    assert "HUB_MODEL_CODE=gemini-2.5-pro" in text and "HUB_REDACT=true" in text
    assert (envdir / ".env.bak").read_text(encoding="utf-8").count("HUB_MODEL_QA") == 2
    assert result["restart"] and "GOOGLE_API_KEY" not in result["changed"]
    settings_api.save_env({"HUB_MODEL_CODE": ""})                 # empty = back to default
    assert "HUB_MODEL_CODE" not in (envdir / ".env").read_text(encoding="utf-8")


@pytest.mark.parametrize("values", [
    {"PATH": "x"}, {"HUB_REDACT": "maybe"}, {"HUB_MODEL_QA": "a\nGOOGLE_API_KEY=x"}, {"HUB_MODEL_QA": "bad model!"},
    {"HUB_PROJECT_SCAN_DEPTH": "-1"}, {"HUB_CHECKPOINT": "redis"}, {"HUB_WORKSPACE_ROOTS": "Z:/no/such/dir"},
])
def test_save_env_rejects_bad_values(envdir, values):
    before = (envdir / ".env").read_text(encoding="utf-8")
    with pytest.raises(ValueError):
        settings_api.save_env(values)
    assert (envdir / ".env").read_text(encoding="utf-8") == before


def test_values_with_spaces_are_quoted(envdir):
    settings_api.save_env({"HUB_REDACT_TERMS": 'Acme Corp; "Beta"'})
    from dotenv import dotenv_values
    assert dotenv_values(envdir / ".env")["HUB_REDACT_TERMS"] == 'Acme Corp; "Beta"'


def test_code_settings_round_trip_and_auto_stays_hand_only():
    data = settings_api.code_settings()
    keys = {f["key"]: f for f in data["fields"]}
    assert keys["approval_mode"]["type"] == "readonly" and keys["max_rounds"]["type"] == "int"
    settings_api.save_code_settings({"max_rounds": "2", "approval_mode": "auto", "auto_run_tests": False})
    keys = {f["key"]: f for f in settings_api.code_settings()["fields"]}
    assert keys["max_rounds"]["value"] == 2 and keys["approval_mode"]["value"] == "approve"
    assert keys["auto_run_tests"]["value"] is False
    with pytest.raises(ValueError):
        settings_api.save_code_settings({"nope": 1})


def test_overview_lists_agents_and_paths():
    data = settings_api.overview()
    assert {a["name"] for a in data["agents"]} >= {"chat", "code", "qa"}
    assert data["data_dir"] and data["version"] != "?"


def test_mcp_store_validates_and_merges_env(monkeypatch):
    monkeypatch.setenv("HUB_MCP_SERVERS", json.dumps({"fromenv": {"command": "npx", "args": ["x"]}}))
    state = settings_api.save_mcp_server("gh", {"command": "npx", "args": "-y server-github", "env": {"T": "1"}})
    assert state["servers"]["gh"]["args"] == ["-y", "server-github"]
    assert state["servers"]["fromenv"]["source"] == "env"
    stored = json.loads(mcp_mod.mcp_config_path().read_text(encoding="utf-8"))
    assert list(stored["servers"]) == ["gh"]                     # env entries are not copied into the file
    state = settings_api.save_mcp_server("github", {**state["servers"]["gh"], "enabled": False}, old_name="gh")
    assert "gh" not in state["servers"] and state["servers"]["github"]["enabled"] is False
    from hub.tools.mcp_client import enabled_servers
    assert list(enabled_servers()) == ["fromenv"]
    for bad in [("x y", {"command": "a"}), ("ok", {}), ("ok", {"command": "a", "url": "http://b"}),
                ("ok", {"url": "ftp://b"})]:
        with pytest.raises(ValueError):
            settings_api.save_mcp_server(*bad)
    assert "fromenv" in settings_api.delete_mcp_server("github")["servers"]


def test_import_from_claude_desktop(tmp_path, monkeypatch):
    appdata = tmp_path / "appdata"
    (appdata / "Claude").mkdir(parents=True)
    (appdata / "Claude" / "claude_desktop_config.json").write_text(json.dumps({"mcpServers": {
        "fs": {"command": "npx", "args": ["-y", "server-filesystem"]}, "agent-hub": {"command": "python"}}}))
    monkeypatch.setenv("APPDATA", str(appdata))
    assert "Claude Desktop" in settings_api.mcp_state()["imports"]
    state = settings_api.import_mcp("Claude Desktop")
    assert state["added"] == ["fs"] and state["servers"]["fs"]["enabled"] is False


def test_probe_stdio_lists_tools(tmp_path):
    script = tmp_path / "fake_mcp.py"
    script.write_text(FAKE_MCP, encoding="utf-8")
    result = probe({"command": sys.executable, "args": [str(script)]}, timeout=20)
    assert result["ok"], result["error"]
    assert result["server"] == "fake 1.0" and result["tools"] == [{"name": "echo", "description": "Echo text"}]


def test_probe_reports_failures(tmp_path):
    missing = probe({"command": "definitely-not-a-command-xyz", "args": []}, timeout=5)
    assert not missing["ok"] and "definitely-not-a-command-xyz" in missing["error"]
    script = tmp_path / "dies.py"
    script.write_text("import sys; print('boom', file=sys.stderr); sys.exit(1)", encoding="utf-8")
    died = probe({"command": sys.executable, "args": [str(script)]}, timeout=10)
    assert not died["ok"] and "boom" in died["error"]
    http = probe({"url": "http://127.0.0.1:9/mcp"}, timeout=3)
    assert not http["ok"]


def test_server_answers_settings_methods(envdir):
    from hub.interfaces.vscode.server import Server
    out = io.StringIO()
    Server(out, session=object()).serve([
        json.dumps({"id": 1, "method": "settings.get"}),
        json.dumps({"id": 2, "method": "settings.saveEnv", "params": {"values": {"PATH": "x"}}}),
        json.dumps({"id": 3, "method": "settings.report", "params": {"name": "usage"}}),
    ])
    events = [json.loads(line) for line in out.getvalue().splitlines()][1:]
    by_id = {}
    for e in events:
        by_id.setdefault(e["id"], []).append(e)
    assert by_id[1][0]["type"] == "result" and "overview" in by_id[1][0]
    assert by_id[2][0]["type"] == "error"
    assert by_id[3][0]["type"] == "result" and "Lượng dùng" in by_id[3][0]["text"]
    assert all(v[-1]["type"] == "done" for v in by_id.values())
    assert "SECRETVALUE" not in out.getvalue()
