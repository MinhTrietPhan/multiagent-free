"""Plugins: looking at a folder or a GitHub repository, installing, switching off, removing; skills that are off."""
import io
import json
import zipfile

import pytest

from hub import plugins
from hub.skills import SkillRegistry
from hub.tools.mcp import load_mcp_servers, save_mcp_servers
from hub.tools.mcp_client import enabled_servers


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(plugins, "_looks", {})
    return tmp_path


def make(root, name="viet-bai", skills=("tom-tat",), servers=None, **manifest):
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": name, "description": "Viết bài", **manifest}), encoding="utf-8")
    for skill in skills:
        (root / "skills" / skill).mkdir(parents=True)
        (root / "skills" / skill / "SKILL.md").write_text(f"---\nname: {skill}\ndescription: Dùng cho {skill} văn bản dài\n---\nBước 1", encoding="utf-8")
    if servers:
        (root / ".mcp.json").write_text(json.dumps(servers), encoding="utf-8")
    return root


def zipped(root, top="repo-main", extra=()):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for path in root.rglob("*"):
            if path.is_file():
                archive.write(path, f"{top}/{path.relative_to(root).as_posix()}")
        for name, text in extra:
            archive.writestr(name, text)
    return out.getvalue()


def names():
    return [s.name for s in SkillRegistry().load_all()]


def test_a_folder_is_shown_first_then_installed_switched_and_removed(home):
    source = make(home / "src", servers={"mcpServers": {
        "docs": {"type": "http", "url": "https://example.com/mcp", "headers": {"Authorization": "Bearer ${DOCS_TOKEN}"}},
        "local": {"command": "node", "args": ["${CLAUDE_PLUGIN_ROOT}/server.js"]}}})
    (source / "hooks").mkdir()
    (source / ".env").write_text("SECRET=1")
    seen = plugins.look(str(source))["plugin"]
    assert seen["name"] == "viet-bai" and [s["name"] for s in seen["skills"]] == ["tom-tat"] and seen["unused"] == ["hook"]
    assert {s["name"]: s["local"] for s in seen["servers"]} == {"docs": False, "local": True}
    assert not names() and not load_mcp_servers()                      # looking changes nothing

    assert plugins.install(seen["token"]) == "viet-bai"
    folder = plugins.plugins_dir() / "viet-bai"
    assert names() == ["tom-tat"] and not (folder / ".env").exists()
    servers = load_mcp_servers()
    assert not any(s["enabled"] for s in servers.values()) and {s["plugin"] for s in servers.values()} == {"viet-bai"}
    assert servers["docs"]["headers"] == {"Authorization": ""}         # never filled in from this computer
    assert servers["local"]["args"] == [f"{folder.as_posix()}/server.js"]

    servers["docs"] = {**servers["docs"], "enabled": True, "headers": {"Authorization": "Bearer x"}}
    save_mcp_servers(servers)
    assert list(enabled_servers()) == ["docs"]
    plugins.switch_plugin("viet-bai", False)
    assert not names() and not enabled_servers() and plugins.state()[0]["on"] is False
    plugins.install(plugins.look(str(source))["plugin"]["token"])      # again: what the user filled in stays
    assert names() == ["tom-tat"] and load_mcp_servers()["docs"]["headers"] == {"Authorization": "Bearer x"}

    save_mcp_servers({**load_mcp_servers(), "mine": {"url": "https://example.org/mcp"}})
    plugins.remove("viet-bai")
    assert not folder.exists() and list(load_mcp_servers()) == ["mine"] and source.is_dir() and not plugins.state()
    with pytest.raises(plugins.PluginError):
        plugins.remove("../data")


def test_a_github_repository_and_a_list_of_plugins(home):
    asked = []

    def download(owner, repo, branch):
        asked.append((owner, repo, branch))
        return data
    data = zipped(make(home / "one"), extra=[("repo-main/../../evil.txt", "x"), ("/abs.txt", "x"), ("repo-main/a:b.txt", "x")])
    for link in ("https://github.com/ai/kho", "github.com/ai/kho.git", "ai/kho", "https://github.com/ai/kho/tree/dev"):
        assert plugins.look(link, download)["plugin"]["name"] == "viet-bai", link
    assert asked[0] == ("ai", "kho", "") and asked[3] == ("ai", "kho", "dev")
    assert not list(home.rglob("evil.txt"))

    shop = home / "shop"
    make(shop / "plugins" / "viet-bai")
    (shop / ".claude-plugin").mkdir()
    (shop / ".claude-plugin" / "marketplace.json").write_text(json.dumps({"plugins": [
        {"name": "viet-bai", "source": "./plugins/viet-bai", "description": "d"}, {"name": "xa", "source": {"source": "github", "repo": "ai/xa"}},
        {"name": "ngoai", "source": "../../x"}, {"name": "npm", "source": {"source": "npm", "package": "p"}}]}))
    data = zipped(shop)
    listed = plugins.look("ai/shop", download)
    assert [(c["name"], c["inside"], c["link"]) for c in listed["choices"]] == [("viet-bai", "plugins/viet-bai", ""), ("xa", "", "ai/xa")]
    one = plugins.look_inside(listed["token"], "plugins/viet-bai")["plugin"]
    assert plugins.install(one["token"]) == "viet-bai" and names() == ["tom-tat"]
    assert one["source"] == "https://github.com/ai/shop/tree/HEAD/plugins/viet-bai"
    assert plugins.look(one["source"], download)["plugin"]["installed"] is True and asked[-1] == ("ai", "shop", "HEAD")
    with pytest.raises(plugins.PluginError):
        plugins.look_inside(listed["token"], "../..")


def test_only_skills_without_a_manifest(home):
    (home / "bare").mkdir()
    (home / "bare" / "SKILL.md").write_text("---\ndescription: >\n  Kiểm tra\n  hợp đồng\n---\nx", encoding="utf-8")
    data = zipped(home / "bare", top="kiem-tra-main")
    seen = plugins.look("ai/kiem-tra", lambda *_: data)["plugin"]
    assert seen["name"] == "kiem-tra" and seen["skills"] == [{"name": "kiem-tra", "description": "Kiểm tra hợp đồng"}]
    plugins.install(seen["token"])
    assert names() == ["kiem-tra"]


def test_what_cannot_be_installed_says_why(home, monkeypatch):
    (home / "empty" / "hooks").mkdir(parents=True)
    for source, why in ((str(home / "empty"), "hook"), (str(home / "nope"), "Không có thư mục"), ("ftp://x", "GitHub"), ("", "Dán link")):
        with pytest.raises(plugins.PluginError, match=why):
            plugins.look(source)
    with pytest.raises(plugins.PluginError, match="hỏng"):
        plugins.look("a/b", lambda *_: b"not a zip")
    seen = plugins.look(str(make(home / "big")))["plugin"]
    monkeypatch.setattr(plugins, "MAX_FILES", 1)
    with pytest.raises(plugins.PluginError, match="quá lớn"):
        plugins.install(seen["token"])
    assert not names() and not list(plugins.plugins_dir().glob("*"))    # nothing half copied
    with pytest.raises(plugins.PluginError, match="chính dữ liệu"):
        make(home / "data" / "x")
        monkeypatch.setattr(plugins, "MAX_FILES", 99)
        (home / "data" / "skills" / "a").mkdir(parents=True)
        (home / "data" / "skills" / "a" / "SKILL.md").write_text("x")
        plugins.install(plugins.look(str(home / "data"))["plugin"]["token"])


def test_skills_of_plugins_wait_for_a_question_about_them_and_the_users_own_wins(home):
    plugins.install(plugins.look(str(make(home / "src", skills=("tom-tat", "rieng"))))["plugin"]["token"])
    assert not SkillRegistry().select("bước này chạy ra sao")
    assert SkillRegistry().select("tom-tat văn bản này")[0].name == "tom-tat"
    mine = home / "data" / "skills" / "rieng" / "SKILL.md"
    mine.parent.mkdir(parents=True)
    mine.write_text("---\ndescription: của tôi\n---\nx", encoding="utf-8")
    assert {s.name: s.plugin for s in SkillRegistry().load_all()} == {"rieng": "", "tom-tat": "viet-bai"}
    plugins.switch_skill("rieng", False)
    assert names() == ["tom-tat"] and len(SkillRegistry().load_all(everything=True)) == 2
