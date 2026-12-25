"""Watching videos: YouTube links, videos sent to the bot, files of the computer (no network, no model)."""
import asyncio
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage

from hub import act, filework, find_files, guard, quick, video
from hub.agents.research.collectors.fetch import FetchError
from hub.agents.research.link import summarize_link
from hub.documents import ask_file
from hub.model_router import ModelRouter, UsageTracker, answer_timeout, input_text
from hub.providers import has_audio

LINK = "https://youtu.be/aircAruvnKk"
PAGE = "Video YouTube: Mạng nơ-ron là gì\nKênh: Kênh Toán\nĐộ dài: 18:40\n\nMô tả:\nBài đầu tiên\n\n(Không có lời thoại: video có phụ đề nhưng YouTube không cho tải bằng HTTP thường. Nội dung dựa trên tiêu đề và mô tả.)"
needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg is not installed")


class Watcher:
    """Stands for Gemini: keeps what it was sent."""

    def __init__(self, reply="Nói về giá ở [2:05]."):
        self.reply, self.sent, self.agents = reply, [], []

    def __call__(self, agent):
        self.agents.append(agent)
        return self

    def invoke(self, data, **_kwargs):
        self.sent.append(data)
        if isinstance(self.reply, Exception):
            raise self.reply
        return AIMessage(content=self.reply)

    @property
    def block(self):
        return self.sent[-1][0].content[0]

    @property
    def prompt(self):
        return self.sent[-1][0].content[1]["text"]


@pytest.fixture
def ctx():
    return quick.Context("cli", thread="t1")


@pytest.fixture
def folder(tmp_path, monkeypatch):
    place = tmp_path / "Downloads"
    place.mkdir()
    monkeypatch.setattr(find_files, "roots", lambda: {"Downloads": [place]})
    monkeypatch.setattr(video, "length_of", lambda _p: 60)
    return place


def clip(path: Path, size: int = 2000) -> Path:
    path.write_bytes(b"\0" * size)
    return path


# ----------------------------------------------------------------------------- how much is watched
def test_long_videos_get_fewer_pictures_and_stay_inside_the_free_tokens():
    assert video.pictures_a_second(0) == video.pictures_a_second(600) == 1
    for seconds in (1200, 1800, 3600):
        fps = video.pictures_a_second(seconds)
        assert video.LEAST_FPS <= fps < 1 and seconds * (video.SOUND + fps * video.PICTURE) <= 140_000


@pytest.mark.parametrize("question, length, part", [
    ("tóm tắt", 1120, (0, 0)), ("tóm tắt", 0, (0, 0)), ("tóm tắt", 7200, (0, 3600)),
    ("tóm tắt từ phút 60", 7200, (3600, 0)), ("tóm tắt từ phút 60 đến 90", 7200, (3600, 5400)), ("từ phút 60 đến phút 90 nói gì", 7200, (3600, 5400)),
    ("từ 1:30 đến 2:45 có gì", 600, (90, 165)), ("từ 1:00:00 - 1:10:00", 7200, (3600, 4200)), ("từ phút 5", 14400, (300, 3900)),
    ("phút 95 nói gì", 7200, (95 * 60 - 120, 95 * 60 + 300)), ("phút 5 nói gì", 600, (0, 0)), ("rút ra từ 2 đến 3 ý", 600, (0, 0))])
def test_which_part_is_watched(question, length, part):
    assert video.part_of(question, length) == part


def test_a_part_that_is_not_there():
    with pytest.raises(video.VideoError, match="chỉ dài 10:00"):
        video.part_of("tóm tắt từ phút 20", 600)
    with pytest.raises(video.VideoError, match="sau lúc bắt đầu"):
        video.part_of("từ 3:00 đến 2:00", 600)


def test_times_of_a_cut_copy_become_times_of_the_original():
    assert video.shifted("Mở đầu [0:05], kết [1:00 - 2:10], lúc 8:30 sáng.", 3600) == "Mở đầu [1:00:05], kết [1:01:00 - 1:02:10], lúc 8:30 sáng."
    assert video.shifted("[0:05]", 0) == "[0:05]"


# ----------------------------------------------------------------------------- YouTube
def test_a_youtube_link_is_watched_not_only_read():
    llm = Watcher()
    reply = summarize_link(f"video này nói gì về giá {LINK}", fetcher=lambda u: (PAGE, u, "2017-10-05"), llm_factory=llm, enabled=True, validator=lambda u: u)
    assert "Nói về giá ở [2:05]" in reply and "Mạng nơ-ron là gì" in reply and "🎬" in reply and llm.agents == ["video"]
    assert llm.block == {"type": "media", "mime_type": "video/mp4", "file_uri": "https://www.youtube.com/watch?v=aircAruvnKk", "video_metadata": {"fps": 0.7}}
    assert "nói gì về giá" in llm.prompt and "Kênh Toán" in llm.prompt and "Không có lời thoại" not in llm.prompt


def test_a_video_that_cannot_be_watched_falls_back_to_the_page_and_says_so():
    calls = []

    class Broken(Watcher):
        def invoke(self, data, **kwargs):
            calls.append(self.agents[-1])
            if self.agents[-1] == "video":
                raise RuntimeError("403 PERMISSION_DENIED")
            return AIMessage(content="Bài về mạng nơ-ron.")
    reply = summarize_link(LINK, fetcher=lambda u: (PAGE, u, None), llm_factory=Broken(), enabled=True, validator=lambda u: u)
    assert "Bài về mạng nơ-ron." in reply and "Chưa xem được video" in reply and "tiêu đề và mô tả" in reply and calls == ["video", "research"]
    assert "403" not in reply


def test_a_missing_video_costs_no_request_and_a_blocked_page_does_not_stop_it():
    def gone(_url):
        raise FetchError("YouTube: video không tồn tại", category="not_found")

    def blocked(_url):
        raise FetchError("bị chặn", category="blocked")
    llm = Watcher()
    assert "đã bị xoá" in summarize_link(LINK, fetcher=gone, llm_factory=llm, enabled=True, validator=lambda u: u)
    assert llm.sent == []
    assert "Nói về giá" in summarize_link(LINK, fetcher=blocked, llm_factory=llm, enabled=True, validator=lambda u: u)


def test_video_off(monkeypatch, tmp_path):
    monkeypatch.setenv("HUB_VIDEO", "false")
    llm = Watcher("theo mô tả")
    assert "theo mô tả" in summarize_link(LINK, fetcher=lambda u: (PAGE, u, None), llm_factory=llm, enabled=True, validator=lambda u: u)
    assert llm.agents == ["research"]
    assert "HUB_VIDEO=false" in ask_file(clip(tmp_path / "a.mp4"), "", llm) and len(llm.sent) == 1


def test_a_long_youtube_video_says_what_was_left_out():
    llm = Watcher()
    reply = video.watch_youtube(LINK, "tóm tắt", PAGE.replace("18:40", "2:00:00"), llm)
    assert llm.block["video_metadata"]["end_offset"] == "3600s" and llm.block["video_metadata"]["fps"] < 1
    assert "Video dài 2:00:00, tôi xem đoạn 0:00–1:00:00" in reply and "từ phút 60" in reply
    video.watch_youtube(LINK, "tóm tắt video đó từ phút 60", PAGE.replace("18:40", "2:00:00"), llm)
    assert llm.block["video_metadata"]["start_offset"] == "3600s" and "end_offset" not in llm.block["video_metadata"]


# ----------------------------------------------------------------------------- the gateway
def test_only_gemini_gets_videos_and_two_links_are_two_questions():
    one, two = ({"type": "media", "mime_type": "video/mp4", "file_uri": f"https://www.youtube.com/watch?v={v}"} for v in ("a" * 11, "b" * 11))
    part = {**one, "video_metadata": {"start_offset": "60s"}}
    from langchain_core.messages import HumanMessage
    texts = [input_text([HumanMessage(content=[block, {"type": "text", "text": "tóm tắt"}])]) for block in (one, two, part)]
    assert len(set(texts)) == 3 and all("[video video/mp4 sha256:" in t for t in texts)
    assert has_audio([HumanMessage(content=[one])]) and answer_timeout("video") == 240 and answer_timeout("vision") == 90

    class Model:
        def __init__(self, name):
            self.model, self.calls = name, 0

        def invoke(self, _data, **_kwargs):
            self.calls += 1
            return AIMessage(content=f"trả lời {self.calls}")
    other, gemini = Model("groq:x"), Model("gemini-test")
    router = ModelRouter([other, gemini], tracker=UsageTracker(), agent="video")
    answers = [router.invoke([HumanMessage(content=[b, {"type": "text", "text": "tóm tắt"}])]).content for b in (one, two, one)]
    assert answers == ["trả lời 1", "trả lời 2", "trả lời 1"] and other.calls == 0            # the same question again: from the cache


# ----------------------------------------------------------------------------- files
def test_a_small_file_is_sent_as_it_is(tmp_path, monkeypatch):
    monkeypatch.setattr(video, "length_of", lambda _p: 60)
    monkeypatch.setattr(video, "smaller", lambda *a: pytest.fail("no need"))
    llm = Watcher()
    reply = video.watch_file(clip(tmp_path / "buổi 3.mp4"), "nói gì về giá?", llm_factory=llm)
    assert "buổi 3.mp4" in reply and "[2:05]" in reply and "gửi nguyên trạng lên Gemini" in reply
    assert llm.block["mime_type"] == "video/mp4" and "video_metadata" not in llm.block


def test_refused_files(tmp_path):
    llm = Watcher()
    for path in (clip(tmp_path / "id_rsa.mp4"), tmp_path / "không có.mp4", clip(tmp_path / "rỗng.mp4", 0)):
        assert ask_file(path, "", llm).startswith("🎬 ")
    assert llm.sent == []


def test_no_ffmpeg(tmp_path, monkeypatch):
    monkeypatch.setattr(video.shutil, "which", lambda _n: None)
    llm = Watcher()
    assert "ffmpeg" in ask_file(clip(tmp_path / "a.mkv"), "", llm) and not llm.sent
    assert "[2:05]" in ask_file(clip(tmp_path / "a.mp4"), "", llm)


@needs_ffmpeg
def test_a_long_or_odd_file_is_made_small_and_cut(tmp_path, monkeypatch):
    source = tmp_path / "dài.mkv"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=1280x720:d=90:r=5", "-f", "lavfi", "-i", "sine=d=90", str(source)], check=True)
    before, llm = source.read_bytes(), Watcher("Có số ở [0:05].")
    assert video.length_of(source) == 90
    monkeypatch.setenv("HUB_VIDEO_MAX_MINUTES", "1")
    reply = video.watch_file(source, "tóm tắt", llm_factory=llm)
    assert "tôi xem đoạn 0:00–1:00" in reply and llm.block["mime_type"] == "video/mp4"
    reply = video.watch_file(source, "từ 1:00 đến 1:20 có gì", llm_factory=llm)
    assert "[1:05]" in reply and source.read_bytes() == before and [p.name for p in tmp_path.iterdir()] == ["dài.mkv"]


# ----------------------------------------------------------------------------- plain sentences
@pytest.mark.parametrize("text", [
    LINK, f"tóm tắt {LINK}", f"video này nói gì {LINK}", f"{LINK} phút thứ mấy nói về giá?", f"xem giúp tôi video này {LINK}", f"mô tả video {LINK}",
    f"tại sao trong video {LINK} anh ta khóc", f"dịch lời video này sang tiếng Việt {LINK}"])
def test_questions_about_a_link(text, ctx):
    assert quick.as_command(text, ctx) == f"/video {text}"


@pytest.mark.parametrize("text", [
    f"mở {LINK}", f"phát video này {LINK}", f"bật {LINK} lên tivi", f"tải video {LINK}", f"thêm video {LINK} vào trang web", "https://vnexpress.net/a.html nói gì",
    "tóm tắt video này", "video này nói gì", "mở video nhạc trẻ", "tắt video này", "video tiếp theo", "cắt video này từ 1:00 đến 2:00", "hết video này thì tắt máy",
    "tìm video dạy nấu ăn", "tóm tắt video về AI mới nhất", "làm sao để quay video đẹp", "phút mấy rồi", "đoạn nào hay nhất trong bài thơ", "viết kịch bản video nói về mèo"])
def test_other_sentences_are_left_alone(text, ctx, folder):
    assert not (quick.as_command(text, ctx) or "").startswith("/video")


def test_a_file_by_path_or_by_name(ctx, folder):
    path = clip(folder / "Buổi học 3.mp4")
    for text in (f'"{path}" nói gì', f"tóm tắt video {path}", "tóm tắt video buổi học 3 trong downloads", "video buổi học 3 nói gì", "tóm tắt giúp tôi video buổi học 3.mp4"):
        assert quick.as_command(text, ctx) == f"/video {text}", text
        llm = Watcher()
        reply = video.video_command(text, ctx, llm)
        assert "Buổi học 3.mp4" in reply and llm.block["type"] == "media", text
    assert not (quick.as_command("video buổi học 9 nói gì", ctx) or "").startswith("/video")


def test_several_files_with_that_name(ctx, folder):
    for name in ("học 1.mp4", "học 2.mp4"):
        clip(folder / name)
    llm = Watcher()
    assert "2 video khớp" in video.video_command("tóm tắt video học trong downloads", ctx, llm) and not llm.sent


def test_the_next_question_is_about_the_same_video(ctx, folder):
    path = clip(folder / "họp.mp4")
    video.video_command(f'"{path}" tóm tắt', ctx, Watcher())
    for text in ("video đó có nói về giá không", "video này nói gì về giá", "phút thứ mấy nói về giá?", "tóm tắt video đó từ phút 0"):
        assert quick.as_command(text, ctx) == f"/video {text}"
        llm = Watcher()
        assert "họp.mp4" in video.video_command(text, ctx, llm) and text.split(" từ")[0] in llm.prompt
    assert quick.as_command("video đó có nói về giá không", quick.Context("cli", thread="other")) is None
    path.unlink()
    assert quick.as_command("video đó có nói về giá không", ctx) is None


def test_the_next_question_about_a_link(ctx, monkeypatch):
    video.remember(ctx, LINK)
    asked = []
    monkeypatch.setattr("hub.agents.research.link.summarize_link", lambda text, **_k: asked.append(text) or "xong")
    assert video.video_command("video đó có nói về giá không", ctx) == "xong" and asked == [f"{LINK} video đó có nói về giá không"]


def test_nothing_to_watch(ctx, folder):
    assert "Chưa có video nào" in video.video_command("", ctx) and "Chưa có video nào" in video.video_command("tóm tắt video abc", ctx)


def test_files_of_the_computer_need_the_pin_but_not_links_or_sent_videos(folder, monkeypatch):
    chat = quick.Context("telegram", chat_id=5, user_id=5)
    monkeypatch.setattr(guard, "blocks", lambda _ctx: True)
    path, llm = clip(folder / "a.mp4"), Watcher()
    assert isinstance(video.video_command(f'"{path}" tóm tắt', chat, llm), guard.Ask) and not llm.sent
    from hub.memory.store import data_dir
    sent = data_dir() / "uploads" / "5"
    sent.mkdir(parents=True)
    clip(sent / "gui.mp4")
    assert "gui.mp4" in video.video_command("video này nói gì", chat, llm)


def test_the_chat_agent_may_only_watch_what_the_user_spoke_of():
    assert act.problem(f"/video {LINK} tóm tắt", f"xem {LINK} đi", look=True) == ("", False)
    assert act.problem(f"/video {LINK} tóm tắt", "video hay không")[0]
    assert act.problem('/video "D:\\riêng\\a.mp4"', "thời tiết hôm nay")[0]


# ----------------------------------------------------------------------------- Telegram
@pytest.fixture
def bot(monkeypatch):
    from hub import build_hub
    from hub.agents.base import AgentSpec
    from hub.interfaces.telegram.bot import TelegramHub, TelegramSessionStore
    from hub.memory import MemoryStore
    llm = Watcher()
    monkeypatch.setattr(video, "_default_llm", llm)
    monkeypatch.setattr(video, "length_of", lambda _p: 60)
    app = build_hub([AgentSpec("qa", "echo", lambda s: {"messages": [AIMessage(content="qa", name="qa")]})],
                    llm_factory=lambda: (_ for _ in ()).throw(AssertionError("supervisor LLM called")))
    store = MemoryStore()
    hub = TelegramHub(app, store, TelegramSessionStore(store.directory))
    hub.llm = llm
    return hub


def upload(name: str) -> Path:
    from hub.memory.store import data_dir
    place = data_dir() / "uploads" / "1"
    place.mkdir(parents=True, exist_ok=True)
    return clip(place / name)


def test_a_video_sent_to_the_bot_is_answered_and_remembered(bot):
    reply = bot.run_video(1, 1, upload("video-x.mp4"), "nói gì về giá?")
    assert "[2:05]" in reply and "nói gì về giá?" in bot.llm.prompt
    history = bot.store.load_history(bot.sessions.get_thread("1:1"))
    assert history[0]["content"] == "[video video-x.mp4] nói gì về giá?" and history[1]["agent"] == "video"
    assert "[2:05]" in bot.run_message(1, 1, "video đó có nói về giao hàng không") and "giao hàng" in bot.llm.prompt


def test_a_caption_that_is_work_with_the_file(bot, monkeypatch):
    monkeypatch.setattr(filework, "cut_video", lambda source, start, end: (source, f"{start}-{end}"))
    assert "Đã cắt" in bot.run_video(1, 1, upload("a.mp4"), "cắt video này từ 0:10 đến 0:30") and not bot.llm.sent
    assert "chỉ nhận câu hỏi" in bot.run_video(1, 1, upload("b.mp4"), "/review") and not bot.llm.sent


def receive(bot, monkeypatch, handler="video_message", **message):
    from hub.interfaces.telegram import bot as tg
    said, downloads = [], []

    async def note(_message, text, **_k):
        said.append(text)

    async def answer(_update, work):
        said.append(await asyncio.to_thread(work, None))

    async def yes(*_a, **_k):
        return True

    class File:
        file_unique_id, file_name, mime_type = "u1", None, "video/mp4"

        def __init__(self, size, name=None):
            self.file_size, self.file_name = size, name

        async def get_file(self):
            return self

        async def download_to_drive(self, custom_path):
            downloads.append(clip(Path(custom_path)))
    monkeypatch.setattr(tg, "_send_text", note)
    ui = next(c for c in vars(tg).values() if isinstance(c, type) and hasattr(c, "video_message")).__new__(
        next(c for c in vars(tg).values() if isinstance(c, type) and hasattr(c, "video_message")))
    ui.hub, ui.store, ui.authorized, ui.answer_with_status = bot, bot.store, yes, answer
    fields = {"video": None, "video_note": None, "animation": None, "document": None, "caption": None}
    fields.update({k: File(*v) if isinstance(v, tuple) else v for k, v in message.items()})
    update = SimpleNamespace(effective_message=SimpleNamespace(**fields), effective_chat=SimpleNamespace(id=1), effective_user=SimpleNamespace(id=1))
    asyncio.run(getattr(ui, handler)(update, None))
    return said, downloads


@pytest.mark.parametrize("handler, message", [
    ("video_message", {"video": (5000,), "caption": "tóm tắt"}), ("video_message", {"video_note": (5000,)}), ("video_message", {"animation": (5000, "x.gif.mp4")}),
    ("document_message", {"document": (5000, "buổi 3.mov"), "caption": "nói gì"})])
def test_every_kind_of_video_message(bot, monkeypatch, handler, message):
    said, downloads = receive(bot, monkeypatch, handler, **message)
    assert len(downloads) == 1 and "[2:05]" in said[-1]


def test_a_video_too_big_for_telegram_is_told_what_to_do(bot, monkeypatch):
    said, downloads = receive(bot, monkeypatch, video=(50 * 2**20,))
    assert not downloads and "20 MB" in said[0] and "YouTube" in said[0] and "đường dẫn" in said[0]


def test_telegram_registers_the_video_kinds():
    pytest.importorskip("telegram")
    source = Path(video.__file__).parent.joinpath("interfaces/telegram/bot.py").read_text(encoding="utf-8")
    assert "filters.VIDEO | filters.VIDEO_NOTE | filters.ANIMATION" in source
    assert source.index("self.video_message))") < source.index("filters.Document.ALL")          # a GIF is a document too
