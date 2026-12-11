from pathlib import Path
from unittest.mock import patch

import pytest

from hub.agents.qa.project import (
    discover_projects,
    load_project_context,
    resolve_project_root,
    workspace_roots,
)


def make_project(root: Path, name: str) -> Path:
    project = root / name
    project.mkdir(parents=True)
    (project / "pyproject.toml").write_text(
        f"[project]\nname = '{name}'\n", encoding="utf-8"
    )
    return project


def test_workspace_roots_are_scoped_to_configured_paths(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    project = make_project(workspace, "alpha")
    outside = make_project(tmp_path, "outside")
    monkeypatch.setenv("HUB_WORKSPACE_ROOTS", str(workspace))

    assert workspace_roots() == [workspace.resolve()]
    assert discover_projects() == [project.resolve()]
    assert outside.resolve() not in discover_projects()


def test_project_name_resolves_unique_match(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    project = make_project(workspace, "agent-hub")
    monkeypatch.setenv("HUB_WORKSPACE_ROOTS", str(workspace))

    result = resolve_project_root({}, "Phân tích project Agent Hub giúp tôi")
    assert result == project.resolve()


def test_ambiguous_project_prompts_for_selection(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    first = make_project(workspace, "agent-hub-one")
    second = make_project(workspace, "agent-hub-two")
    monkeypatch.setenv("HUB_WORKSPACE_ROOTS", str(workspace))

    with patch("hub.agents.qa.project.interrupt", return_value="2") as ask:
        result = resolve_project_root({}, "Phân tích project Agent Hub")

    assert result == second.resolve()
    assert "nhiều dự án" in ask.call_args.args[0].lower()
    assert first.resolve() != result


def test_missing_context_is_optional(tmp_path):
    context, path = load_project_context(tmp_path)
    assert context is None
    assert path is None


def test_context_is_loaded_only_from_selected_project(tmp_path):
    project = make_project(tmp_path, "selected")
    other = make_project(tmp_path, "other")
    (other / "PROJECT_CONTEXT_full.md").write_text("wrong project", encoding="utf-8")
    (project / "PROJECT_CONTEXT_map.md").write_text("selected project", encoding="utf-8")

    context, path = load_project_context(project)
    assert context == "selected project"
    assert path == project / "PROJECT_CONTEXT_map.md"


def test_parallel_resolution_does_not_interrupt_when_ambiguous(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    make_project(workspace, "alpha")
    make_project(workspace, "beta")
    monkeypatch.setenv("HUB_WORKSPACE_ROOTS", str(workspace))

    with pytest.raises(FileNotFoundError, match="nhiều dự án"):
        resolve_project_root({}, "giải thích code", allow_interrupt=False)


# --- the conversation that went wrong: "dự án này…", "dự án .", "agent hub nè" -----------------------------
from hub.agents.qa.project import _extract_project_hint, mentioned_projects, resolve_project  # noqa: E402


def two_projects(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    hub = make_project(workspace, "agent-hub")
    bearing = make_project(workspace, "Bearing_GAF_HybridDL")
    monkeypatch.setenv("HUB_WORKSPACE_ROOTS", str(workspace))
    return hub.resolve(), bearing.resolve()


def test_deictic_project_words_are_not_project_names():
    assert _extract_project_hint("dự án này cần thêm chức năng gì cho theo kịp xu hướng bây giờ") is None
    assert _extract_project_hint("project hiện tại có test không") is None
    assert _extract_project_hint("dự án agent hub cần thêm gì") == "agent hub"
    assert _extract_project_hint("trong dự án Bearing_GAF_HybridDL à tôi chưa nói") == "Bearing_GAF_HybridDL"


def test_a_mentioned_project_name_beats_the_remembered_one(tmp_path, monkeypatch):
    hub, bearing = two_projects(tmp_path, monkeypatch)
    state = {"active_project_root": str(bearing)}
    assert resolve_project(state, "agent hub nè") == (hub, "mention")
    assert resolve_project(state, "giải thích AgentHub") == (hub, "mention")
    assert resolve_project(state, "hàm main làm gì?") == (bearing, "active")
    assert mentioned_projects("so sánh bearing gaf hybriddl", [hub, bearing]) == [bearing]
    assert mentioned_projects("viết demo agent", [hub, bearing]) == []


def test_this_project_means_the_folder_the_hub_runs_in(tmp_path, monkeypatch):
    hub, _ = two_projects(tmp_path, monkeypatch)
    monkeypatch.chdir(hub)
    assert resolve_project({}, "dự án này cần thêm chức năng gì?") == (hub, "current")


@pytest.mark.parametrize("answer", ["dự án .", ".", "1", "agent hub", "dự án agent-hub"])
def test_project_question_understands_natural_answers(tmp_path, monkeypatch, answer):
    hub, _ = two_projects(tmp_path, monkeypatch)
    monkeypatch.chdir(hub)
    with patch("hub.agents.qa.project.interrupt", return_value=answer) as ask:
        result = resolve_project_root({}, "dự án xyz-khong-co cần thêm gì")
    assert result == hub
    prompt = ask.call_args_list[0].args[0]
    assert "Không tìm thấy dự án `xyz-khong-co`" in prompt and "1. agent-hub" in prompt


def test_a_wrong_answer_is_asked_again_not_fatal(tmp_path, monkeypatch):
    hub, bearing = two_projects(tmp_path, monkeypatch)
    answers = iter(["dự án không có thật", "2"])
    with patch("hub.agents.qa.project.interrupt", side_effect=lambda prompt: next(answers)) as ask:
        result = resolve_project_root({}, "phân tích code")
    assert result == bearing and ask.call_count == 2
    assert "Không hiểu" in ask.call_args_list[1].args[0]
    with patch("hub.agents.qa.project.interrupt", return_value="0"):
        with pytest.raises(InterruptedError):
            resolve_project_root({}, "phân tích code")


@pytest.mark.parametrize("text", ["bạn có thể code ra được 1 dự án không", "tạo một dự án mới bằng python",
                                  "dự án mới bằng python", "liệt kê các dự án", "dự án nào có test?"])
def test_a_project_in_general_is_not_a_project_name(text):
    assert _extract_project_hint(text) is None


def test_names_still_end_at_common_words():
    assert _extract_project_hint("sửa lỗi trong dự án agent-hub không chạy") == "agent-hub"
    assert _extract_project_hint("dự án todo app dùng flask") == "todo app"


def test_a_kind_of_project_falls_back_to_the_active_one(tmp_path, monkeypatch):
    hub, bearing = two_projects(tmp_path, monkeypatch)
    assert resolve_project({"active_project_root": str(bearing)}, "có thể làm dự án web không") == (bearing, "active")


def test_asking_again_keeps_the_numbered_list(tmp_path, monkeypatch):
    two_projects(tmp_path, monkeypatch)
    answers = iter(["một câu không liên quan", "1"])
    with patch("hub.agents.qa.project.interrupt", side_effect=lambda prompt: next(answers)) as ask:
        resolve_project_root({}, "phân tích code")
    again = ask.call_args_list[1].args[0]
    assert "Không hiểu" in again and "1. agent-hub" in again and "0 để huỷ" in again


def test_project_names_match_without_underscores_accents_or_the_full_name(tmp_path, monkeypatch):
    hub, bearing = two_projects(tmp_path, monkeypatch)
    snake = make_project(tmp_path / "workspace", "tro-choi-con-ran").resolve()
    state = {"active_project_root": str(hub)}
    assert resolve_project(state, "đọc dự án bearing gaf") == (bearing, "name")          # '_' separated the words
    assert resolve_project(state, "dự án bearing cần thêm gì") == (bearing, "name")       # one distinctive word
    assert resolve_project(state, "sửa trò chơi con rắn bị lag") == (snake, "mention")   # accents folded
    assert resolve_project(state, "hybrid model chạy sao") == (hub, "active")           # free text: full name only
    with patch("hub.agents.qa.project.interrupt", return_value="bearing á tự tìm đi"):
        assert resolve_project_root({}, "dự án xyz-khong-co cần thêm gì") == bearing
