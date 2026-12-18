"""Project sessions: choosing a folder, separate conversations and memory, staying in the project, coming back to a question."""
from pathlib import Path

import pytest
from hub import act, projects, quick, workspace
from hub.agents.chat.graph import build_chat_graph
from hub.agents.code.tools import ToolBudget, build_context
from hub.agents.qa.project import resolve_project
from hub.interfaces.telegram.bot import TelegramHub, TelegramSessionStore
from hub.memory.store import MemoryStore, recall_text
from hub.supervisor import keyword_route
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import interrupt
from typing_extensions import Annotated, TypedDict


@pytest.fixture
def disk(tmp_path, monkeypatch):
    """work/alpha-shop, work/beta_tool (allowed) and other/PMT Studio/app (not allowed yet)."""
    for store in (projects._paths, projects._listed, projects._browsed):
        store.clear()
    for folder, readme in (("work/alpha-shop", "Cửa hàng alpha"), ("work/beta_tool", "Công cụ beta"), ("other/PMT Studio/app", "Làm video kể chuyện")):
        root = tmp_path / folder
        root.mkdir(parents=True)
        (root / "README.md").write_text(f"# {readme}\n", encoding="utf-8")
        (root / "requirements.txt").write_text("x\n", encoding="utf-8")
        (root / "main.py").write_text("def chay():\n    return 1\n", encoding="utf-8")
    monkeypatch.setenv("HUB_WORKSPACE_ROOTS", str(tmp_path / "work"))
    monkeypatch.setattr(projects, "starts", lambda: [tmp_path])
    return tmp_path


class State(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    forced: str | None
    active_project_root: str


@pytest.fixture
def bot(disk, tmp_path):
    """The real Telegram adapter over a small graph: answers with the project it works in, "hỏi" waits for an answer."""
    def node(state):
        text = state["messages"][-1].content
        if "hỏi" in text:
            text = f"bạn chọn {interrupt('Chọn màu nào?')}"
        if text == "chọn chỗ":
            picked = interrupt("Lưu ở đâu?\n\n1. Desktop — C:\\d\n2. Documents — C:\\e\n\nNhập số; 0 để huỷ.")
            text = "đã huỷ" if picked == "0" else f"lưu ở {picked}"
        root, _why = resolve_project(state, text)
        return {"messages": [AIMessage(f"{text} @ {projects.label(root)} · {len(state['messages'])}")], "active_project_root": str(root)}
    graph = StateGraph(State)
    graph.add_node("work", node)
    graph.add_edge(START, "work")
    graph.add_edge("work", END)
    store = MemoryStore(tmp_path / "data" / "hub.sqlite3")
    hub = TelegramHub(graph.compile(checkpointer=MemorySaver()), store, TelegramSessionStore(store.directory))
    hub.say = lambda text: hub.run_message(5, 5, text)
    return hub


def test_a_new_request_under_a_choice_is_not_its_answer(bot):
    bot.say("/project alpha-shop")
    assert "Lưu ở đâu?" in bot.say("chọn chỗ")
    assert bot.say("viết giúp tôi trang html về GAF").startswith("viết giúp tôi trang html về GAF @ ")     # not "Không hiểu"
    bot.say("chọn chỗ")
    assert bot.say("desktop nhé").startswith("lưu ở desktop nhé")
    bot.say("chọn chỗ")
    assert bot.say("2").startswith("lưu ở 2")


def buttons(reply):
    return {label: command for row in reply.buttons for label, command in row}


# --------------------------------------------------------------------------- choosing
def test_each_project_has_its_own_conversation(bot):
    listed = bot.say("/project")
    assert "chat chung" in listed and {"📂 alpha-shop", "📂 beta_tool", "📁 Chọn thư mục khác"} <= set(buttons(listed))
    opened = bot.say(buttons(listed)["📂 alpha-shop"])
    assert "Hội thoại mới" in opened and "📖 Đọc và ghi nhớ" in buttons(opened)
    assert bot.say("việc một").startswith("việc một @ alpha-shop · 1")
    assert "📂 alpha-shop" in bot.say("việc hai")                                          # shown under every answer
    bot.say("/project beta")
    assert bot.say("việc khác").startswith("việc khác @ beta_tool · 1")                    # nothing of alpha is in view
    back = bot.say("/project alpha-shop")
    assert "Làm tiếp hội thoại trước" in back and "việc hai" in back
    assert bot.say("việc ba").startswith("việc ba @ alpha-shop · 5")
    assert "chat chung" in bot.say("/project chung") and bot.desk(5, 5).project is None


def test_sentences(bot):
    assert "alpha-shop" in bot.say("chuyển sang dự án alpha shop") and bot.active_project(5, 5).endswith("alpha-shop")
    assert "Đang làm: **alpha-shop**" in bot.say("đang ở dự án nào?")
    assert "beta_tool" in bot.say("đổi qua beta tool đi") and "chat chung" in bot.say("thoát dự án")
    ctx = bot.quick_context(5, 5)
    for other in ("mở youtube", "mở zalo", "vào dự án alpha-shop sửa lỗi đăng nhập", "làm cho tôi dự án game rắn", "chuyển sang video tiếp theo",
                  "mở dự án này lên xem có gì", "dự án alpha-shop làm gì?"):
        assert projects.natural(other, ctx) is None, other
    assert projects.natural("chuyển sang dự án alpha shop", quick.Context("schedule", 5, 5)) is None


def test_a_folder_not_used_yet(bot, disk):
    root = disk / "other" / "PMT Studio" / "app"
    offered = bot.say("chuyển sang dự án PMT Studio")
    assert not workspace.allowed(root) and bot.desk(5, 5).project is None                  # nothing before the user chooses
    opened = bot.say(next(c for c in buttons(offered).values() if c.startswith("/project @")))
    assert "**PMT Studio**" in opened and "vừa cho phép" in opened and workspace.allowed(root)
    assert bot.desk(5, 5).project == str(root.resolve())                                   # the one project inside the folder
    assert "**PMT Studio**" in bot.say("/project pmt studio")


def test_browsing(bot, disk):
    top = bot.say("/project duyệt")
    inside = bot.say(buttons(top)[f"📁 {disk.name[:26]}"])
    work = bot.say(buttons(inside)["📁 work"])
    assert {"⭐ alpha-shop", "⭐ beta_tool", "⬆ Lên"} <= set(buttons(work)) and all(len(f"q|{c}".encode()) <= 64 for c in buttons(work).values())
    both = bot.say(buttons(work)["✅ Chọn thư mục này"])
    assert "chứa 2 dự án" in both and bot.desk(5, 5).project is None
    bot.say(buttons(both)["✅ Cả thư mục này"])
    assert bot.desk(5, 5).project == str((disk / "work").resolve())
    assert "đã đổi" in bot.say("/project @00000000") and "Không thấy dự án" in bot.say("/project khongcodau")
    broad = projects.enter(bot.desk(5, 5), Path(Path.home().anchor), whole=True)
    assert "gốc ổ đĩa" in broad and not broad.ok


def test_sessions_of_a_project(bot):
    bot.say("/project alpha-shop")
    bot.store.save_turn(bot.desk(5, 5).current(), "/project đọc", "đã đọc")                # not the title of the session
    bot.say("sửa giỏ hàng")
    bot.say("/new")
    assert bot.say("/new") and bot.say("thêm khuyến mãi").startswith("thêm khuyến mãi @ alpha-shop · 1")
    listed = bot.say("/sessions")
    assert "sửa giỏ hàng (2 lượt" in listed and "thêm khuyến mãi (1 lượt" in listed and "◀" in listed
    assert "sửa giỏ hàng" in bot.say(buttons(listed)["sửa giỏ hàng"])
    assert bot.say("nữa").startswith("nữa @ alpha-shop · 5")
    bot.reset(5, 5)
    assert bot.desk(5, 5).project.endswith("alpha-shop") and bot.say("mới").startswith("mới @ alpha-shop · 1")
    assert "Không có phiên" in bot.say("/sessions 99")


def test_a_waiting_question_stays_in_its_session(bot):
    bot.say("/project alpha-shop")
    assert "Chọn màu nào?" in bot.say("hỏi màu")
    assert "đang chờ" not in bot.say("/project beta")
    assert bot.say("đỏ").startswith("đỏ @ beta_tool")                                      # not an answer to alpha's question
    back = bot.say("/project alpha-shop")
    assert projects.NEW_TALK not in back and "đang chờ bạn trả lời" in back and "Chọn màu nào?" in back
    assert "bạn chọn xanh @ alpha-shop" in bot.say("xanh")
    bot.say("hỏi nữa")
    bot.say("/new")
    assert bot.say("việc mới").startswith("việc mới @ alpha-shop · 1")                     # a new session owes no answer


def test_group_chats_are_refused(bot):
    assert "chat riêng" in bot.run_message(5, -100, "/project") and "chat riêng" in bot.run_message(5, -100, "/project alpha")


# --------------------------------------------------------------------------- staying in the project
def bound(root):
    return act.acting(quick.Context("telegram", 5, 5, extra={"bound": str(root)}))


def test_names_do_not_move_a_bound_session(disk):
    alpha, beta = (disk / "work" / n for n in ("alpha-shop", "beta_tool"))
    with bound(alpha):
        assert resolve_project({}, "thêm kết nối với beta tool") == (alpha, "active")
        assert resolve_project({"active_project_root": str(beta)}, "sửa lỗi này") == (alpha, "active")
        assert resolve_project({}, f'xem "{alpha / "src"}" có gì')[0] == alpha
        assert resolve_project({}, "làm giống dự án beta tool", allow_interrupt=False)[0] == alpha
        assert resolve_project({}, f'sửa trong "{beta}"') == (beta.resolve(), "path")          # typed out: meant
    assert resolve_project({}, "beta tool làm gì")[0] == beta                                  # the general chat as before


def test_one_turn_elsewhere_does_not_move_the_session(bot, disk):
    bot.say("/project alpha-shop")
    said = bot.say(f'xem "{disk / "work" / "beta_tool"}"')
    assert "@ beta_tool" in said and "lượt này làm ở beta_tool" in said
    assert "@ alpha-shop" in bot.say("tiếp việc cũ")


def test_routing_inside_a_project():
    names = ["qa", "code", "research", "run", "pc", "chat"]
    for text, general, inside in (("viết hàm đảo ngược chuỗi", "chat", "code"), ("hàm là gì", "chat", "qa"), ("chào bạn", "chat", "chat")):
        assert (keyword_route(text, names), keyword_route(text, names, in_project=True)) == (general, inside), text


# --------------------------------------------------------------------------- what it knows
def test_reading_a_project_is_remembered_by_every_agent(disk, bot):
    alpha, asked = (disk / "work" / "alpha-shop").resolve(), []
    said = projects.learn(alpha, lambda agent, prompt: asked.append(prompt) or "**Là gì:** cửa hàng bán trà")
    long = projects.learn(disk / "work" / "beta_tool", lambda *_: "một dòng dài\n" * 400)
    assert "dòng dà\n" not in long and len(projects.note(disk / "work" / "beta_tool")) < 3100
    projects._note_path(disk / "work" / "beta_tool").unlink()
    assert "ghi nhớ" in said and "Cửa hàng alpha" in asked[0] and "def chay" in asked[0]
    assert "bán trà" in projects.note(alpha) and not (alpha / ".hub").exists()                # nothing written into the project
    assert "bán trà" in projects.facts(alpha) and "bán trà" in build_context(alpha, "sửa hàm chay", [], 20000, ToolBudget(50))[0]
    assert "Công cụ beta" in projects.facts(disk / "work" / "beta_tool")                      # not read yet: its README
    opened = bot.say("/project alpha-shop")
    assert "📖 Đọc và ghi nhớ" not in buttons(opened)
    assert "Đã lưu" in bot.say("/project nhớ luôn dùng pnpm")
    assert "bán trà" in bot.say("/project nhớ") and "pnpm" in bot.say("/project nhớ")
    assert quick.find("/project đọc")[0].uses_llm("đọc") and not quick.find("/project")[0].uses_llm("alpha")


def test_chat_agent_knows_the_project(disk):
    seen = []
    class Model:
        def invoke(self, messages):
            seen.append("\n".join(str(m.content) for m in messages))
            return AIMessage("xong")
    graph = build_chat_graph(lambda _agent: Model(), lambda: {})
    state = {"messages": [HumanMessage("nó dùng để làm gì")], "handoff_targets": ["qa", "code"]}
    with bound(disk / "work" / "alpha-shop"):
        graph.invoke(state)
    graph.invoke(state)
    assert "Cửa hàng alpha" in seen[0] and "PHIÊN NÀY THUỘC MỘT DỰ ÁN" in seen[0] and "Cửa hàng alpha" not in seen[1]


def test_recall_stays_in_the_project(disk, bot):
    bot.say("/project alpha-shop")
    bot.say("mật mã kho là chuối")
    alpha = bot.desk(5, 5).project
    bot.say("/project beta")
    bot.say("kho dùng cam")
    with bound(alpha):
        found = recall_text(bot.store, "kho", threads=projects.bound_threads(bot.store))
    assert "chuối" in found and "cam" not in found


def test_labels():
    assert [projects.label(p) for p in ("/x/PMT Studio/app", "/x/shop/backend", "/x/agent-hub")] == ["PMT Studio", "shop/backend", "agent-hub"]


def test_the_terminal_has_its_own_sessions(disk, tmp_path):
    from hub import cli
    store = MemoryStore(tmp_path / "data" / "hub.sqlite3")
    first = cli._new_thread_id(store)
    desk = cli._desk(store)
    ctx = quick.Context("cli", store=store, thread=first, extra={"desk": desk})
    projects.project_command("alpha-shop", ctx)
    assert desk.current() != first and desk.project.endswith("alpha-shop")
    projects.project_command("chung", ctx)
    assert desk.current() == first
    assert "Open Folder" in projects.project_command("", quick.Context("vscode", store=store))
