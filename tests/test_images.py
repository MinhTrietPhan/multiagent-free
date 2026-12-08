"""Images in the terminal: dragged paths, /paste, /doc <ảnh>, vision answers and the gateway log."""
import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from hub import images as im
from hub import usage
from hub.cli import image_turn, take_images
from hub.documents import ask_file
from hub.model_router import ModelRouter, UsageTracker

PIL = pytest.importorskip("PIL.Image")
AGENTS = ["qa", "code", "research", "search", "context"]


def png(path, size=(40, 20), color=(255, 0, 0)):
    path.parent.mkdir(parents=True, exist_ok=True)
    PIL.new("RGB", size, color).save(path, format="PNG")
    return path


class VisionLLM:
    """Records the messages it gets; answers with a fixed text."""

    def __init__(self, reply="trả lời"):
        self.reply, self.sent, self.agents = reply, [], []

    def __call__(self, agent):
        self.agents.append(agent)
        return self

    def invoke(self, data, **kwargs):
        self.sent.append(data)
        return AIMessage(content=self.reply)


def blocks(message):
    return {b["type"] for b in message.content}


# ----------------------------------------------------------------------------- finding images in a message
def test_split_image_paths_quoted_unquoted_and_missing(tmp_path):
    spaced = png(tmp_path / "Ảnh chụp" / "lỗi 1.png")
    plain = png(tmp_path / "b.jpg")
    text = f'"{spaced}" lỗi này là gì {plain} còn file khác.png thì không có'
    paths, rest = im.split_image_paths(text)
    assert paths == [spaced, plain]
    assert rest == "lỗi này là gì còn file khác.png thì không có"           # missing file stays as text
    assert im.split_image_paths("sửa hàm parse trong src/app.py") == ([], "sửa hàm parse trong src/app.py")


def test_powershell_style_drag_and_single_quotes(tmp_path):
    shot = png(tmp_path / "my shot.png")
    paths, rest = im.split_image_paths(f"& '{shot}' giải thích sơ đồ")
    assert paths == [shot] and rest == "giải thích sơ đồ"


# ----------------------------------------------------------------------------- loading
def test_load_image_downscales_and_refuses_secrets_and_big_files(tmp_path, monkeypatch):
    big = im.load_image(png(tmp_path / "big.png", size=(4000, 1000)))
    with PIL.open(__import__("io").BytesIO(big.data)) as img:
        assert max(img.size) == im.MAX_SIDE and big.mime == "image/png"
    small = png(tmp_path / "s.png")
    assert im.load_image(small).data == small.read_bytes()                   # small PNG is sent as-is
    with pytest.raises(im.ImageError, match="bí mật"):
        im.load_image(png(tmp_path / ".ssh" / "id_rsa.png"))
    monkeypatch.setenv("HUB_IMAGE_MAX_MB", "0.1")
    noise = tmp_path / "noise.png"
    noise.write_bytes(b"\x89PNG" + b"x" * 200_000)                          # 0.2 MB > 0.1 MB limit
    with pytest.raises(im.ImageError, match="HUB_IMAGE_MAX_MB"):
        im.load_image(noise)
    monkeypatch.setenv("HUB_IMAGES", "false")
    with pytest.raises(im.ImageError, match="HUB_IMAGES=false"):
        im.load_image(small)


def test_paste_saves_clipboard_image(tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    from PIL import ImageGrab
    monkeypatch.setattr(ImageGrab, "grabclipboard", lambda: PIL.new("RGB", (10, 10)))
    text, paths = take_images("/paste /code sửa lỗi này", AGENTS)
    assert text == "/code sửa lỗi này" and len(paths) == 1
    assert paths[0].parent == tmp_path / "data" / "uploads" / "cli" and paths[0].suffix == ".png"
    monkeypatch.setattr(ImageGrab, "grabclipboard", lambda: None)
    with pytest.raises(im.ImageError, match="Win\\+Shift\\+S"):
        take_images("/paste", AGENTS)


def test_images_with_other_commands_are_refused_and_doc_keeps_its_path(tmp_path):
    shot = png(tmp_path / "a.png")
    with pytest.raises(im.ImageError, match="/review"):
        take_images(f"/review {shot}", AGENTS)
    assert take_images(f"/doc {shot} | gì đây", AGENTS) == (f"/doc {shot} | gì đây", [])


# ----------------------------------------------------------------------------- answering
def test_no_agent_prefix_answers_directly_with_one_vision_call(tmp_path):
    shot = png(tmp_path / "err.png")
    llm = VisionLLM("Lỗi KeyError ở dòng 3")
    answer, routed = image_turn("lỗi gì vậy", [shot], AGENTS, llm_factory=llm)
    assert routed == "" and "Lỗi KeyError" in answer and "err.png" in answer and "KHÔNG được che" in answer
    assert len(llm.sent) == 1 and llm.agents == ["vision"]
    assert blocks(llm.sent[0]) == {"text", "image_url"} and "lỗi gì vậy" in llm.sent[0].content[0]["text"]


def test_agent_prefix_gets_the_image_as_text(tmp_path):
    shot = png(tmp_path / "trace.png")
    llm = VisionLLM("```\nTraceback ... KeyError: 'x'\n```")
    answer, routed = image_turn("/code sửa lỗi này", [shot], AGENTS, llm_factory=llm)
    assert answer is None and routed.startswith("/code sửa lỗi này\n\n[Nội dung ảnh đính kèm (trace.png)")
    assert "KeyError: 'x'" in routed and "chép NGUYÊN VĂN" in llm.sent[0].content[0]["text"]


def test_doc_command_accepts_images(tmp_path):
    llm = VisionLLM("một biểu đồ")
    assert "một biểu đồ" in ask_file(png(tmp_path / "chart.webp"), "", llm_factory=llm)
    assert ask_file(tmp_path / "none.png", "").startswith("Không đọc được ảnh")


# ----------------------------------------------------------------------------- gateway
class EchoModel:
    model = "gemini-test"

    def __init__(self):
        self.sent = []

    def invoke(self, data, **kwargs):
        self.sent.append(data)
        return AIMessage(content="ok", usage_metadata={"input_tokens": 300, "output_tokens": 5, "total_tokens": 305})


def test_gateway_logs_image_hash_not_bytes_and_keeps_image(monkeypatch, tmp_path):
    monkeypatch.setenv("HUB_EGRESS_LOG_FULL", "true")
    image = im.load_image(png(tmp_path / "x.png"))
    model = EchoModel()
    ModelRouter([model], tracker=UsageTracker(), agent="vision").invoke(
        HumanMessage(content=[{"type": "text", "text": "hỏi"}, image.block()]))
    sent = model.sent[0]
    assert sent.content[1]["image_url"]["url"].startswith("data:image/png;base64,")   # image reaches Gemini
    entry = usage.read_egress()[-1]
    assert "[ảnh image/png sha256:" in entry["prompt"] and "base64" not in json.dumps(entry)


# ----------------------------------------------------------------------------- Telegram
def telegram_hub(monkeypatch, vision):
    from hub import build_hub
    from hub.agents.base import AgentSpec
    from hub.interfaces.telegram.bot import TelegramHub, TelegramSessionStore
    from hub.memory import MemoryStore

    def echo(state):
        last = state["messages"][-1].content
        return {"messages": [AIMessage(content=f"QA nhận: {last}", name="qa")]}

    monkeypatch.setattr(im, "_default_llm", vision)
    app = build_hub([AgentSpec("qa", "echo", echo)],
                    llm_factory=lambda: (_ for _ in ()).throw(AssertionError("supervisor LLM called")))
    store = MemoryStore()
    return TelegramHub(app, store, TelegramSessionStore(store.directory)), store


def test_telegram_photo_without_command_answers_directly(tmp_path, monkeypatch):
    vision = VisionLLM("Ảnh là một traceback KeyError")
    bot, store = telegram_hub(monkeypatch, vision)
    reply = bot.run_image(1, 1, png(tmp_path / "photo-1.jpg"), "lỗi gì?")
    assert "traceback KeyError" in reply and "KHÔNG được che" in reply and len(vision.sent) == 1
    history = store.load_history(bot.sessions.get_thread("1:1"))
    assert history[0]["content"] == "[ảnh photo-1.jpg] lỗi gì?" and history[1]["agent"] == "vision"


def test_telegram_photo_with_agent_caption_routes_image_text_to_agent(tmp_path, monkeypatch):
    vision = VisionLLM("```\nKeyError: 'lr'\n```")
    bot, _ = telegram_hub(monkeypatch, vision)
    reply = bot.run_image(1, 1, png(tmp_path / "trace.png"), "/qa vì sao lỗi")
    assert reply.startswith("QA nhận: vì sao lỗi") and "KeyError: 'lr'" in reply and "KHÔNG được che" in reply
    assert len(vision.sent) == 1


def test_telegram_photo_rejects_other_commands_and_disabled_images(tmp_path, monkeypatch):
    vision = VisionLLM()
    bot, _ = telegram_hub(monkeypatch, vision)
    shot = png(tmp_path / "a.png")
    assert "Caption của ảnh chỉ nhận" in bot.run_image(1, 1, shot, "/review")
    monkeypatch.setenv("HUB_IMAGES", "false")
    assert "HUB_IMAGES=false" in bot.run_image(1, 1, shot, "")
    assert vision.sent == []


def test_doc_follow_up_on_an_uploaded_image(tmp_path, monkeypatch):
    from hub.interfaces.telegram.bot import document_answer
    monkeypatch.setattr(im, "_default_llm", VisionLLM("biểu đồ doanh thu"))
    assert "biểu đồ doanh thu" in document_answer(png(tmp_path / "chart.png"), "số liệu?")
