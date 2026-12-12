"""`hub update`: real git repositories in tmp (an "origin" and a clone), pip and npm faked."""
import json
import shutil
import subprocess

import pytest

from hub import updater

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=cwd, check=True,
                   capture_output=True, text=True)


@pytest.fixture
def repos(tmp_path):
    origin = tmp_path / "origin"
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    (origin / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    (origin / "README.md").write_text("v1\n", encoding="utf-8")
    git(origin, "add", ".")
    git(origin, "commit", "-q", "-m", "v1")
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", str(origin), str(clone))
    return origin, clone


def commit(origin, path, text, message):
    target = origin / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    git(origin, "add", ".")
    git(origin, "commit", "-q", "-m", message)


def runner(calls):
    """Real git; pip / npm / code recorded and reported as successful."""
    def run(argv, cwd, timeout=900):
        if argv[0] == "git":
            return updater._run(argv, cwd)
        calls.append((argv, cwd))
        if argv[-2:] == ["run", "package"]:
            (cwd / "agent-hub-vscode-1.0.0.vsix").write_text("vsix", encoding="utf-8")
        return 0, "ok"
    return run


def test_up_to_date_does_nothing(repos):
    _origin, clone = repos
    said, calls = [], []
    assert updater.update(clone, run=runner(calls), say=said.append) == 0
    assert "Đã là bản mới nhất" in "\n".join(said) and not calls


def test_check_lists_new_commits_without_pulling(repos):
    origin, clone = repos
    commit(origin, "README.md", "v2\n", "Better docs")
    said = []
    assert updater.update(clone, check_only=True, run=runner([]), say=said.append) == 0
    text = "\n".join(said)
    assert "Có 1 commit mới" in text and "Better docs" in text
    assert (clone / "README.md").read_text(encoding="utf-8") == "v1\n"


def test_pull_then_pip_only_when_pyproject_changed(repos):
    origin, clone = repos
    commit(origin, "README.md", "v2\n", "docs")
    calls, said = [], []
    assert updater.update(clone, run=runner(calls), say=said.append, python="py") == 0
    assert (clone / "README.md").read_text(encoding="utf-8") == "v2\n"
    assert not calls and "bỏ qua pip" in "\n".join(said)

    (clone / updater.INSTALL_FILE).write_text(json.dumps({"extras": "research,voice"}), encoding="utf-8")
    commit(origin, "pyproject.toml", "[project]\nname='x'\nversion='2'\n", "new dependency")
    calls.clear()
    assert updater.update(clone, run=runner(calls), say=said.append, python="py") == 0
    assert calls[0][0] == ["py", "-m", "pip", "install", "--disable-pip-version-check", "-q", "-e", ".[research,voice]"]


def test_extension_is_rebuilt_and_reinstalled(repos):
    origin, clone = repos
    commit(origin, "vscode-extension/package.json", json.dumps({"version": "1.0.0"}), "ext")
    calls, said = [], []
    which = lambda name: {"git": "git", "npm": "npm", "code": "code"}.get(name)  # noqa: E731
    assert updater.update(clone, run=runner(calls), say=said.append, which=which, python="py") == 0
    commands = [argv for argv, _cwd in calls]
    assert commands[0][:2] == ["npm", "install"] and commands[1] == ["npm", "run", "package"]
    assert commands[2][:2] == ["code", "--install-extension"] and commands[2][2].endswith("agent-hub-vscode-1.0.0.vsix")
    assert "Reload Window" in "\n".join(said)


def test_local_edits_in_the_way_stop_the_update(repos):
    origin, clone = repos
    commit(origin, "README.md", "v2\n", "docs")
    (clone / "README.md").write_text("my notes\n", encoding="utf-8")
    said = []
    assert updater.update(clone, run=runner([]), say=said.append) == 1
    assert "git stash" in "\n".join(said)
    assert (clone / "README.md").read_text(encoding="utf-8") == "my notes\n"


def test_a_branch_without_upstream_is_explained(repos):
    _origin, clone = repos
    git(clone, "switch", "-q", "-c", "experiment")
    said = []
    assert updater.update(clone, run=runner([]), say=said.append) == 1
    assert "không theo dõi nhánh nào" in "\n".join(said)


def test_hub_update_runs_before_the_hub_is_built(monkeypatch):
    from hub import cli
    seen = {}
    monkeypatch.setattr(cli.sys, "argv", ["hub", "update", "--check"])
    monkeypatch.setattr(updater, "update", lambda check_only=False: seen.setdefault("check", check_only) and 0)
    monkeypatch.setattr(cli, "build_hub", lambda: pytest.fail("update must not build the hub"))
    with pytest.raises(SystemExit):
        cli.main()
    assert seen == {"check": True}


def test_from_hub_exe_only_dependencies_are_installed(repos):
    """Windows cannot replace the running hub.exe: install what pyproject declares, not the package itself."""
    origin, clone = repos
    (clone / updater.INSTALL_FILE).write_text(json.dumps({"extras": "telegram"}), encoding="utf-8")
    commit(origin, "pyproject.toml", "[project]\nname='x'\ndependencies=['requests>=2']\n"
           "[project.optional-dependencies]\ntelegram=['python-telegram-bot>=21']\nvoice=['faster-whisper']\n", "deps")
    calls, said = [], []
    assert updater.update(clone, run=runner(calls), say=said.append, python="py", exe_launch=True) == 0
    assert calls[0][0][-2:] == ["requests>=2", "python-telegram-bot>=21"]
    assert "-e" not in calls[0][0]


def test_from_hub_exe_a_new_command_asks_for_the_full_install(repos):
    origin, clone = repos
    commit(origin, "pyproject.toml", "[project]\nname='x'\n[project.scripts]\nhub-new='x:main'\n", "new command")
    calls, said = [], []
    assert updater.update(clone, run=runner(calls), say=said.append, python="py", exe_launch=True) == 1
    assert "đổi danh sách lệnh" in "\n".join(said) and 'pip install -e ".[' in "\n".join(said)
