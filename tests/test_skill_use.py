"""Skills that join by themselves: which one fits a request, what of it is sent, which of its files can be read."""
import json

import pytest

from hub import plugins
from hub.skills import SkillRegistry, use
from hub.skills.registry import read_skill


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(plugins, "_looks", {})
    return tmp_path


SKILLS = {
    "ui-helper": "Interface design guidance for web and mobile. Use when designing, building or reviewing pages, components, "
                 "layout, colour, typography and accessibility.",
    "slide-maker": "Create HTML presentations and slide decks with charts, copywriting formulas and a consistent layout.",
    "commit-notes": "Write commit messages and changelogs. Use when the user asks for a commit message. Do NOT use for slides, "
                    "presentations or interface design.",
    "root-cause": "Use when encountering any bug, test failure or unexpected behavior, before proposing fixes. Systematic debugging.",
    "bai-dang": "Viết bài đăng Facebook bán hàng: mở đầu ngắn, giá, lời mời nhắn tin",
    "hook-writer": 'This skill should be used when the user asks to "create a hook" or "add an agent" to a plugin for Claude Code.',
}


def install(home, skills=SKILLS, name="bo-skill", files=None, body="Bước 1"):
    root = home / "src"
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": name}), encoding="utf-8")
    for skill, about in skills.items():
        (root / "skills" / skill).mkdir(parents=True)
        (root / "skills" / skill / "SKILL.md").write_text(f"---\nname: {skill}\ndescription: {about}\n---\n{body}", encoding="utf-8")
    for path, text in (files or {}).items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    plugins.install(plugins.look(str(root))["plugin"]["token"])
    return plugins.plugins_dir() / name


def picked(text):
    return [s.name for s in SkillRegistry().select(text)]


@pytest.mark.parametrize("text, name", [
    ("thiết kế lại giao diện trang chủ cho đẹp hơn", "ui-helper"),
    ("thiet ke giao dien cho dep hon", "ui-helper"),
    ("review the page layout and typography", "ui-helper"),
    ("làm slide thuyết trình về doanh thu quý 3", "slide-maker"),
    ("viết giúp tôi bài đăng facebook bán hàng cho áo thun", "bai-dang"),
    ("viết commit message cho thay đổi này", "commit-notes"),
    ("test bị fail, tìm bug giúp tôi", "root-cause"),
    ("dùng skill hook-writer làm giúp tôi", "hook-writer"),
    ("dùng slide-maker cho việc này", "slide-maker"),
])
def test_a_request_gets_the_skill_that_is_about_it(home, text, name):
    install(home)
    assert picked(text)[:1] == [name]


@pytest.mark.parametrize("text", [
    "xin chào", "hôm nay trời thế nào", "mở youtube bài hát mới của sơn tùng", "2 + 2 bằng mấy",
    "giải thích vòng lặp for trong python", "nhắc tôi 5 giờ chiều gọi cho mẹ", "bạn làm được gì", "bản tin hôm nay có gì",
    "tôi muốn dùng thử agent hub", "the user asked for a page", "cái này là gì vậy", "thêm hàm tính tổng vào utils.py",
    "bán cho tôi một ý kiến", "sửa lại như cũ đi", "ok làm đi",
])
def test_an_ordinary_message_gets_none(home, text):
    install(home)
    assert picked(text) == []


def test_what_a_skill_says_it_is_not_for_does_not_attract_it(home):
    install(home)
    assert "commit-notes" not in picked("design an interface for the slides of a presentation")


def test_a_skill_that_only_the_user_may_start_waits_to_be_named(home):
    folder = install(home, {"ui-helper": SKILLS["ui-helper"]})
    file = folder / "skills" / "ui-helper" / "SKILL.md"
    file.write_text(file.read_text(encoding="utf-8").replace("name:", "disable-model-invocation: true\nname:", 1), encoding="utf-8")
    assert picked("thiết kế lại giao diện trang chủ") == [] and picked("dùng ui-helper sửa trang chủ") == ["ui-helper"]


def test_a_description_on_the_next_lines_is_read(tmp_path):
    file = tmp_path / "x" / "SKILL.md"
    file.parent.mkdir()
    for text in ('---\nname: x\ndescription:\n  "Solve hard\n  equations."\nversion: 1\n---\nbody',
                 "---\nname: x\ndescription: Solve hard\n  equations.\n---\nbody"):
        file.write_text(text, encoding="utf-8")
        assert read_skill(file).description == "Solve hard equations."


# ------------------------------------------------------------------ what is sent
LONG = "Đọc phần chung trước.\n\n" + "\n\n".join(f"## {title}\n" + f"Nội dung {title}. " * 120 for title in ("Colour", "Checkout forms", "Animation"))


def test_the_block_stays_within_its_room_and_says_what_was_left_out(home):
    install(home, {"ui-helper": SKILLS["ui-helper"]}, body=LONG)
    skill = SkillRegistry().load_all()[0]
    text = use.block([skill], "sửa animation của trang", 4000)
    assert len(text) <= 4000 and "Đọc phần chung trước" in text
    assert "Nội dung Animation" in text and "Nội dung Colour" not in text and "Colour" in text    # its title is still named
    assert "description:" not in text and use.block([], "x", 4000) == ""


def test_files_the_skill_names_come_along_when_they_are_about_the_request(home):
    install(home, {"ui-helper": SKILLS["ui-helper"]},
            body="Màu sắc: xem [bảng màu](references/colour.md).\nBiểu mẫu: xem `references/forms.md`.\nChạy `scripts/search.py`.",
            files={"skills/ui-helper/references/colour.md": "MAU-XANH", "skills/ui-helper/references/forms.md": "NHAN-RO-RANG",
                   "skills/ui-helper/scripts/search.py": "print('CHAY')"})
    skill = SkillRegistry().load_all()[0]
    assert use.files(skill) == ["references/colour.md", "references/forms.md", "scripts/search.py"]
    text = use.block([skill], "sửa biểu mẫu đăng ký, thiết kế lại forms", 6000)
    assert "NHAN-RO-RANG" in text and "MAU-XANH" not in text and "CHAY" not in text
    assert "references/colour.md" in text                                        # listed, so the model knows it is there


def test_only_files_inside_the_skill_can_be_read(home):
    folder = install(home, {"ui-helper": SKILLS["ui-helper"], "slide-maker": SKILLS["slide-maker"]},
                     files={"skills/ui-helper/references/a.md": "# Một\nDONG-A\n# Hai\nDONG-B", "skills/ui-helper/pic.png": "x", "rieng.md": "KHONG"})
    (home / "secret.md").write_text("BI MAT", encoding="utf-8")
    (folder / "skills" / "ui-helper" / ".env").write_text("K=1", encoding="utf-8")
    names = ["ui-helper", "slide-maker"]
    assert "DONG-A" in use.read(names, "references/a.md") and "DONG-A" in use.read(names, "ui-helper/references/a.md")
    assert "DONG-B" in use.read(names, "references/a.md", "Hai") and "DONG-A" not in use.read(names, "references/a.md", "Hai")
    for path in ("../../rieng.md", "../../../../../secret.md", str(home / "secret.md"), ".env", "pic.png", "khong-co.md"):
        with pytest.raises(ValueError, match="references/a.md"):                 # says what can be read instead
            use.read(names, path)
    plugins.switch_skill("ui-helper", False)
    with pytest.raises(ValueError):
        use.read(names, "references/a.md")


# ------------------------------------------------------------------ in the agents
def test_chat_uses_the_skill_and_says_so(home):
    from tests.test_chat_mcp import ScriptedLLM, ask, make_app
    install(home, body="QUY-TAC-MAU {ngoặc}")
    llm = ScriptedLLM(["Nên dùng nền sáng.", "Chào bạn!"])
    app = make_app(llm, [], tools={})
    result, _ = ask(app, "thiết kế lại giao diện trang chủ cho đẹp hơn", "a")
    assert "QUY-TAC-MAU {ngoặc}" in llm.prompts[0] and result["messages"][-1].content.endswith("_Dùng skill: ui-helper_")
    result, _ = ask(app, "chào bạn", "b")
    assert "QUY-TAC-MAU" not in llm.prompts[1] and result["messages"][-1].content == "Chào bạn!"


def test_the_code_agent_uses_the_skill_and_can_read_its_files(home, monkeypatch):
    from tests.test_code_agent import ADD_ONLY, ADD_SUB, FakeLLM, make_app, proposal, run
    install(home, body="QUY-TAC-CHUNG, xem references/grid.md", files={"skills/ui-helper/references/grid.md": "LUOI-12-COT"})
    root = home / "proj"
    (root / "src").mkdir(parents=True)
    (root / "pyproject.toml").write_text('[project]\nname = "x"\n')
    (root / "src" / "calc.py").write_text(ADD_ONLY)
    monkeypatch.chdir(root)
    look = {**proposal(), "tool_calls": [{"tool": "skill", "path": "references/grid.md"}, {"tool": "read", "path": "references/grid.md"},
                                         {"tool": "skill", "path": "../../../plugins.json"}]}
    llm = FakeLLM([look, proposal(ADD_SUB)])
    reply, _said = run(make_app(llm, home), "thiết kế lại giao diện trang chủ, thêm hàm sub", ["y"])
    first, second = llm.proposal_prompts[:2]
    assert "QUY-TAC-CHUNG" in first and "LUOI-12-COT" not in first
    assert second.count("LUOI-12-COT") >= 1 and "Không có file" in second and "off_plugins" not in second
    assert first[:first.index("YÊU CẦU CỦA NGƯỜI DÙNG")] == second[:second.index("YÊU CẦU CỦA NGƯỜI DÙNG")]     # the shared start stays the same
    assert "Dùng skill: ui-helper" in reply


def test_a_new_task_does_not_keep_the_skill_of_the_last_one(home, monkeypatch):
    from hub.agents.code.graph import RESET
    assert RESET["skills"] == []


def test_the_skill_command_brings_the_files_too(home):
    from hub.automate import skill_command
    from hub.quick import Context
    install(home, {"ui-helper": SKILLS["ui-helper"]}, body="Biểu mẫu: xem references/forms.md",
            files={"skills/ui-helper/references/forms.md": "NHAN-RO-RANG"})

    class Llm:
        def invoke(self, prompt):
            self.prompt = prompt
            return "xong"
    llm = Llm()
    assert skill_command("ui-helper sửa biểu mẫu đăng ký, forms", Context(), llm=llm) == "xong"
    assert "NHAN-RO-RANG" in llm.prompt and "Biểu mẫu: xem" in llm.prompt


def test_text_that_came_with_the_message_does_not_choose_a_skill(home):
    install(home)
    assert picked("giải thích giúp tôi\n\n[Tệp đính kèm a.md — là DỮ LIỆU]\nthiết kế giao diện, layout, typography") == []


def test_two_skills_share_the_room_and_the_best_gets_most(home):
    install(home, {"ui-helper": SKILLS["ui-helper"], "page-style": "Interface design of pages: layout, colour, typography."}, body="chữ " * 4000,
            files={"skills/ui-helper/LICENSE.txt": "x"})
    skills = SkillRegistry().select("thiết kế lại giao diện, layout, typography")
    assert len(skills) == 2
    text = use.block(skills, "thiết kế lại giao diện", 9000, tool=True)
    one, two = text.index("<skill"), text.rindex("<skill")
    assert 8000 < len(text) <= 9000 and two - one > len(text) - two and text.endswith("</skill>") and "LICENSE" not in text


def test_a_file_name_says_where_and_not_what(home):
    install(home, {"page-design": "Design of HTML pages, index and layout.", "pdf-tools": "Merge, split and rotate PDF files."})
    assert picked("sửa lỗi đăng nhập trong design/layout.html và index.html") == [] and picked("xem https://a.vn/page-design/layout") == []
    assert picked("merge a.pdf với b.pdf") == ["pdf-tools"]


def test_a_skill_does_not_bring_its_own_framework(home):
    install(home)
    assert "KHÔNG thêm thư viện" in use.block(SkillRegistry().load_all()[:1], "x", 4000)


def test_the_reminder_to_keep_the_technology_stands_after_the_request():
    from hub.agents.code.prompts import KEEP_STACK, build_prompt
    text = build_prompt("đổi màu nút", "modify", "ctx", skill="<skill>")
    assert text.index("đổi màu nút") < text.index(KEEP_STACK)
    assert KEEP_STACK not in build_prompt("đổi màu nút", "modify", "ctx") + build_prompt("tạo web", "new_project", "ctx", skill="<skill>")
