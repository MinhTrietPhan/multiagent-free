"""For people who make YouTube videos: the retention file of Studio, videos far above the usual of their channel (no network, no model)."""
import json
import os
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage

from hub import find_files, guard, outliers, quick, retention, video
from hub.outliers import Clip

LINK = "https://youtu.be/aircAruvnKk"
PAGE = "Video YouTube: Mạng nơ-ron là gì\nKênh: Kênh Toán\nĐộ dài: 10:00\n\nMô tả:\nBài đầu tiên"
HEAD = "Video position (%),Absolute audience retention (%),Relative audience retention (%)"


def watching(x: float) -> float:
    """100 % → 70 % in the first 5 %, then slowly down; 8 points lost at 40-42 %, 3 won at 70 %."""
    value = 100 - 6 * x if x <= 5 else 70 - 0.2 * (x - 5)
    return value - (min(8, 4 * (x - 40)) if x > 40 else 0) + (3 if x >= 70 else 0)


def studio(path: Path, head: str = HEAD, sep: str = ",", number=lambda v: f"{v:.2f}", x=lambda i: i) -> Path:
    rows = [head] + [sep.join([str(x(i)), number(watching(i)), "50"]) for i in range(101)]
    path.write_text("\n".join(rows), encoding="utf-8-sig")
    return path


class Watcher:
    def __init__(self, reply="- [4:00–4:12] đang đọc quảng cáo."):
        self.reply, self.sent = reply, []

    def __call__(self, _agent):
        return self

    def invoke(self, data, **_kwargs):
        self.sent.append(data)
        if isinstance(self.reply, Exception):
            raise self.reply
        return AIMessage(content=self.reply)

    @property
    def prompt(self):
        return self.sent[-1][0].content[1]["text"]


@pytest.fixture(autouse=True)
def place(tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "data").mkdir()
    folder = tmp_path / "Downloads"
    folder.mkdir()
    monkeypatch.setattr(find_files, "roots", lambda: {"Downloads": [folder]})
    return folder


@pytest.fixture
def ctx():
    return quick.Context("telegram", 7, 7)


# --------------------------------------------------------------------------- reading the file
@pytest.mark.parametrize("change", [
    {},
    {"head": "Vị trí trong video (%);Tỷ lệ giữ chân người xem tuyệt đối (%);Tỷ lệ giữ chân tương đối (%)", "sep": ";", "number": lambda v: f"{v:.2f}".replace(".", ",")},
    {"head": "elapsedVideoTimeRatio time,audienceWatchRatio,relativeRetentionPerformance", "number": lambda v: f"{v / 100:.4f}", "x": lambda i: i / 100},
    {"number": lambda v: f"{v:.1f}%"},
])
def test_the_ways_the_file_is_written(place, change):
    path = studio(place / "a.csv", **change)
    curve = retention.read_curve(path)
    assert curve.percent and len(curve.points) == 101 and curve.points[-1][0] == 100
    assert curve.points[0][1] == pytest.approx(100, abs=0.2) and curve.points[50][1] == pytest.approx(53, abs=0.2)
    assert retention.looks_like(path)


def test_a_position_in_time_is_seconds(place):
    path = studio(place / "a.csv", "Time,Audience retention (%),x", x=lambda i: f"{i * 6 // 60}:{i * 6 % 60:02d}")
    curve = retention.read_curve(path)
    assert not curve.percent and curve.points[-1][0] == 600


def test_a_short_in_seconds_is_not_percent(place):
    path = place / "short.csv"
    path.write_text("position,retention\n" + "\n".join(f"{i},{100 - i}" for i in range(58)), encoding="utf-8")
    assert retention.read_curve(path).percent and not retention.read_curve(path, 57).percent


def test_the_zip_of_studio(place):
    inner = studio(place / "a.csv").read_bytes()
    with zipfile.ZipFile(place / "Video.zip", "w") as archive:
        archive.writestr("Totals.csv", "Date,Views\n2026-12-01,5")
        archive.writestr("../../Chart data.csv", inner)
    assert retention.looks_like(place / "Video.zip") and not (place.parent.parent / "Chart data.csv").exists()


@pytest.mark.parametrize("text", ["Ngày,Doanh thu\n" + "\n".join(f"{i},{i * 3}" for i in range(20)), "", "a,b\n1,2", "Time,Price\n" + "\n".join(f"{i},{i}" for i in range(20))])
def test_other_tables_are_left_to_the_data_agent(place, text):
    (place / "b.csv").write_text(text, encoding="utf-8")
    assert not retention.looks_like(place / "b.csv")


def test_a_broken_zip_is_no_retention_file(place):
    (place / "b.zip").write_bytes(b"PK nothing")
    assert not retention.looks_like(place / "b.zip")


# --------------------------------------------------------------------------- what it says
def test_the_drop_the_replay_and_the_intro_are_found(place):
    found = retention.study(retention.read_curve(studio(place / "a.csv")), 600)
    assert found.intro == pytest.approx(70, abs=0.5) and found.length == 600
    assert [(round(d.start), round(d.end)) for d in found.drops] == [(40, 42)] and found.drops[0].lost == pytest.approx(8.4, abs=0.1)
    assert [round(r.end) for r in found.rises] == [70] and found.slide == pytest.approx(1.7, abs=0.6)


def test_a_calm_video_has_no_drops(place):
    path = place / "c.csv"
    path.write_text("Video position (%),Audience retention (%)\n" + "\n".join(f"{i},{100 - i * 0.6}" for i in range(101)), encoding="utf-8")
    found = retention.study(retention.read_curve(path), 600)
    assert not found.drops and not found.rises and found.slide == pytest.approx(6, abs=0.1)
    assert "nhịp phần giữa" in retention.render(retention.read_curve(path), found, "c")


def test_a_row_each_second_does_not_hide_the_drop(place):
    path = place / "d.csv"
    path.write_text("seconds,retention\n" + "\n".join(f"{i},{watching(i / 12)}" for i in range(1201)), encoding="utf-8")
    found = retention.study(retention.read_curve(path))
    assert found.length == 1200 and any(470 <= d.start <= 490 and d.lost > 6 for d in found.drops)


def test_without_the_length_the_places_are_in_percent(place, ctx):
    reply = retention.retention_command(f'"{studio(place / "a.csv")}"', quick.Context("cli", thread="t"))
    assert "[40%–42%]" in reply and "đổi % ra phút giây" in reply
    assert "[4:00–4:12]" in retention.retention_command(f'"{place / "a.csv"}" dài 10 phút', quick.Context("cli", thread="t"))


def test_subtitles_say_what_was_said(place):
    ctx = quick.Context("cli", thread="t")
    retention.retention_command(f'"{studio(place / "a.csv")}"', ctx)
    (place / "a.srt").write_text("1\n00:00:01,000 --> 00:00:04,000\nXin chào\n\n2\n00:03:58,000 --> 00:04:05,000\n<i>Video này được tài trợ</i>\nbởi một ứng dụng\n\n3\n00:09:50,000 --> 00:10:00,000\nTạm biệt\n", encoding="utf-8")
    assert retention.as_command(f'"{place / "a.srt"}"', ctx) == f'/retention "{place / "a.srt"}"'
    reply = retention.retention_command(f'"{place / "a.srt"}"', ctx)
    assert "«Video này được tài trợ bởi một ứng dụng»" in reply and "[4:00–4:12]" in reply


# --------------------------------------------------------------------------- the video
def test_the_link_shows_what_happened_there(place):
    ctx, llm = quick.Context("cli", thread="t"), Watcher()
    retention.retention_command(f'"{studio(place / "a.csv")}"', ctx)
    assert retention.as_command(LINK, ctx) == f"/retention xem {LINK}"
    reply = retention.retention_command(f"xem {LINK}", ctx, llm, fetch=lambda _u: (PAGE, _u, None))
    assert "đang đọc quảng cáo" in reply and "Mạng nơ-ron là gì" in reply and "[4:00–4:12] mất 8,4%" in llm.prompt and "[0:00–0:30]" in llm.prompt
    assert retention.as_command(LINK, ctx) is None and video.as_command(LINK, ctx) == f"/video {LINK}"          # the next bare link is a video again
    assert retention.as_command("lúc đó video nói gì", ctx) == "/retention xem"
    assert "đang đọc quảng cáo" in retention.retention_command("xem", ctx, llm, fetch=lambda _u: (PAGE, _u, None))


def test_a_private_video_keeps_the_numbers(place):
    ctx = quick.Context("cli", thread="t")
    retention.retention_command(f'"{studio(place / "a.csv")}"', ctx)
    reply = retention.retention_command(f"xem {LINK} dài 10:00", ctx, Watcher(RuntimeError("403")), fetch=lambda _u: (_ for _ in ()).throw(OSError("no")))
    assert "[4:00–4:12]" in reply and "Chưa xem được video" in reply and ".srt" in reply and not reply.ok


def test_a_link_without_a_length_asks_for_it(place):
    ctx, llm = quick.Context("cli", thread="t"), Watcher()
    retention.retention_command(f'"{studio(place / "a.csv")}"', ctx)
    assert "dài 10:32" in retention.retention_command(f"xem {LINK}", ctx, llm, fetch=lambda _u: ("", _u, None)) and not llm.sent


# --------------------------------------------------------------------------- the sentences, whose file it is
def test_the_newest_file_in_downloads(place, monkeypatch):
    ctx = quick.Context("cli", thread="t")
    studio(place / "Giữ chân.csv")
    (place / "luong.csv").write_text("Tên,Lương\nA,5", encoding="utf-8")
    assert retention.as_command("phân tích giữ chân giúp tôi", ctx) == "/retention"
    assert "Giữ chân người xem: Giữ chân" in retention.retention_command("", ctx)
    old = time.time() - 30 * 86400
    os.utime(place / "Giữ chân.csv", (old, old))
    assert "Cách lấy file" in retention.retention_command("", quick.Context("cli", thread="other"))


def test_files_of_the_computer_need_the_pin_and_sent_ones_do_not(place, ctx, monkeypatch):
    monkeypatch.setattr(guard, "blocks", lambda _c: True)
    path = studio(place / "a.csv")
    assert isinstance(retention.retention_command("", ctx), guard.Ask) and isinstance(retention.retention_command(f'"{path}"', ctx), guard.Ask)
    sent = place.parent / "data" / "uploads" / "7"
    sent.mkdir(parents=True)
    assert "Giữ chân người xem" in retention.retention_command(f'"{studio(sent / "b.csv")}"', ctx)


def test_sentences(place, ctx):
    assert retention.as_command("người xem bỏ đi ở đâu", ctx) is None                 # no report yet: nothing to answer from
    retention._remember(ctx, retention.read_curve(studio(place / "a.csv")), "a", 600, "")
    assert retention.as_command("người xem bỏ đi ở đâu", ctx) == "/retention lai"
    assert "[4:00–4:12]" in retention.retention_command("lai", ctx)
    for text in ("cách giữ chân người xem", "làm sao để giữ chân khách hàng", "phân tích doanh thu", "mọi người đi đâu rồi", "xem video này https://example.com/a", "hôm nay ăn gì"):
        assert retention.as_command(text, ctx) is None, text


def test_the_command_for_a_sent_file():
    assert retention.command_for("C:\\a.csv") == '/retention "C:\\a.csv"'
    assert retention.command_for("C:\\a.csv", LINK) == f'/retention xem "C:\\a.csv" {LINK}'
    command, _arg = quick.find("/retention xem a")
    assert command.uses_llm("xem a") and not command.uses_llm('"C:\\a.csv"')


@pytest.mark.parametrize("name, caption, starts", [("Retention.csv", "", '/retention "'), ("Retention.csv", LINK, '/retention xem "'), ("Video.zip", "", '/retention "'), ("luong.csv", "tổng lương", '/data "')])
def test_the_file_sent_to_the_bot(place, tmp_path, monkeypatch, name, caption, starts):
    import asyncio

    from hub.interfaces.telegram import bot
    source = studio(place / "src.csv") if name != "luong.csv" else place / "src.csv"
    if name == "luong.csv":
        source.write_text("Tên,Lương\nA,5", encoding="utf-8")
    if name.endswith(".zip"):
        with zipfile.ZipFile(place / "src.zip", "w") as archive:
            archive.write(source, "Chart data.csv")
        source = place / "src.zip"
    asked = []
    hub = SimpleNamespace(run_message=lambda _u, _c, text, on_progress=None: asked.append(text) or "ok", quick_context=lambda u, c: quick.Context("telegram", c, u))
    handlers = bot.BotHandlers.__new__(bot.BotHandlers)
    handlers.hub, handlers.store = hub, SimpleNamespace(path=tmp_path / "hub.sqlite3")
    monkeypatch.setattr(bot, "uploads_dir", lambda _s, chat: tmp_path / "up" / str(chat))

    async def yes(_update):
        return True

    async def answer(_update, work):
        work(None)

    async def get_file():
        async def download_to_drive(custom_path):
            Path(custom_path).write_bytes(source.read_bytes())
        return SimpleNamespace(download_to_drive=download_to_drive)
    monkeypatch.setattr(handlers, "authorized", yes, raising=False)
    monkeypatch.setattr(handlers, "answer_with_status", answer, raising=False)
    document = SimpleNamespace(file_name=name, file_size=source.stat().st_size, mime_type="", get_file=get_file)
    message = SimpleNamespace(document=document, caption=caption)
    asyncio.run(handlers.document_message(SimpleNamespace(effective_message=message, effective_chat=SimpleNamespace(id=7), effective_user=SimpleNamespace(id=7)), None))
    assert len(asked) == 1 and asked[0].startswith(starts)


# =========================================================================== videos above the usual
def card(number: int, views: str, age: str = "2 months ago", title: str = "") -> dict:
    return {"lockupViewModel": {"contentId": f"video{number:06d}", "contentType": "LOCKUP_CONTENT_TYPE_VIDEO",
            "contentImage": {"thumbnailBadgeViewModel": {"text": "10:05"}},
            "metadata": {"lockupMetadataViewModel": {"title": {"content": title or f"Video {number}"}, "metadata": {"contentMetadataViewModel": {"metadataRows": [
                {"metadataParts": [{"text": {"content": views}}, {"text": {"content": age}}]}]}}}}}}


def channel(name: str, views: list[str], **more) -> dict:
    return {"metadata": {"channelMetadataRenderer": {"title": name}}, "items": [card(i, v, **more) for i, v in enumerate(views)]}


def result(address: str) -> dict:
    return {"videoRenderer": {"ownerText": {"runs": [{"navigationEndpoint": {"browseEndpoint": {"canonicalBaseUrl": address}}}]}}}


@pytest.mark.parametrize("text, number", [("1.1M", 1_100_000), ("228,666 views", 228_666), ("1,2 Tr lượt xem", 1_200_000), ("12 N lượt xem", 12_000), ("5.7K views", 5700), ("532", 532),
                                          ("228.666 lượt xem", 228_666), ("8d ago", None), ("No views", None), ("Scheduled for 1/2/27", None), ("", None)])
def test_view_counts(text, number):
    assert outliers.views_of(text) == number


@pytest.mark.parametrize("text, days", [("8d ago", 8), ("1mo ago", 30), ("2 tháng trước", 60), ("Streamed 3 weeks ago", 21), ("2y ago", 730), ("1 năm trước", 365), ("5 ngày trước", 5), ("12 giây trước", 0), ("1.1M", None)])
def test_ages(text, days):
    assert outliers.days_of(text) == days
    assert outliers.days_of("12h ago") == 0.5 and outliers.days_of("36 phút trước") == pytest.approx(0.025)


def test_a_video_is_compared_with_its_own_channel():
    big = channel("Lớn", ["1M"] * 9 + ["1.5M"])
    small = channel("Nhỏ", ["2K"] * 9 + ["40K"])
    pages = {"/@lon/videos": big, "/@nho/videos": small}
    reply = outliers.viral_command("@lon @nho", quick.Context("telegram", 7, 7), fetch=lambda url: pages[url.removeprefix(outliers.SITE)])
    assert "Gấp 20 lần" in reply and "kênh Nhỏ, thường 2 nghìn" in reply and "1,5 triệu" not in reply
    assert reply.buttons == [[("🎬 Phân tích: Video 9", "/viral xem video000009")]]


def test_too_few_too_new_too_small():
    assert outliers.usual_views([Clip("a", "t", 10, 30)] * 5) == 0
    fresh = [Clip(str(i), "t", 100, 1) for i in range(9)] + [Clip(f"o{i}", "t", 5000, 30) for i in range(6)]
    assert outliers.usual_views(fresh) == 5000                                         # videos of yesterday still collect views
    tiny = [Clip(str(i), "t", 20, 30) for i in range(9)] + [Clip("x", "t", 400, 30)]
    assert outliers.rank([("a", tiny)]) == []
    old = [Clip(str(i), "t", 1000, 800) for i in range(9)] + [Clip("x", "t", 90_000, 800)]
    assert len(outliers.rank([("a", old)])) == 1 and outliers.rank([("a", old), ("b", [])]) == []      # a topic: what works now


def test_live_and_coming_videos_and_playlists_are_left_out():
    data = {"items": [card(1, "1.2K watching", ""), card(2, "Scheduled for 1/2/27"), card(3, "5K"), {"lockupViewModel": {**card(4, "5K")["lockupViewModel"], "contentType": "LOCKUP_CONTENT_TYPE_PLAYLIST"}}]}
    assert [c.id for c in outliers.clips_in(data)] == ["video000003"]


def test_shorts():
    short = {"shortsLockupViewModel": {"onTap": {"innertubeCommand": {"reelWatchEndpoint": {"videoId": "FRxrnyYaNuc"}}},
             "overlayMetadata": {"primaryText": {"content": "Kiến"}, "secondRow": {"metadataParts": [{"text": {"content": "386K views · 1mo ago"}}]}}}}
    assert [(c.id, c.title, c.views) for c in outliers.clips_in({"a": short})] == [("FRxrnyYaNuc", "Kiến", 386_000)]
    asked = []
    outliers.viral_command("@abc shorts", None, fetch=lambda url: asked.append(url) or {})
    assert asked == [f"{outliers.SITE}/@abc/shorts"]


def test_a_topic_and_a_channel_name():
    asked = []

    def fetch(url):
        asked.append(url)
        if "/results" not in url:
            return channel("K", ["2K"] * 9 + ["40K"])
        return {"channelRenderer": {"navigationEndpoint": {"browseEndpoint": {"canonicalBaseUrl": "/@chip"}}}} if "EgIQAg" in url else {"r": [result("/@a"), result("/@b"), result("/@a")]}
    reply = outliers.viral_command("tìm video vượt trội ngách nấu ăn cho bé", None, fetch)
    assert "nấu ăn cho bé" in reply and len(asked) == 3 and "n%E1%BA%A5u+%C4%83n+cho+b%C3%A9" in asked[0] and "ngoài chủ đề" in reply
    asked.clear()
    outliers.viral_command("kênh chíp siêu năng video nào viral", None, fetch)
    assert "EgIQAg" in asked[0] and asked[1].endswith("/@chip/videos")


def test_a_channel_that_does_not_open_does_not_stop_the_others():
    def fetch(url):
        if "@hong" in url:
            raise OSError("404")
        return channel("K", ["2K"] * 9 + ["40K"])
    assert "1 kênh không mở được" in outliers.viral_command("@hong @tot", None, fetch)
    assert not outliers.viral_command("@hong", None, fetch).ok


def test_a_title_with_signs_is_still_a_link_in_telegram():
    from hub.interfaces.telegram.text import render_telegram_html
    page = channel("K", ["2K"] * 9 + ["40K"], title="Nếu [A] *Ra* Sao? | Chíp_x <b>")
    shown = render_telegram_html(outliers.viral_command("@kenh", None, fetch=lambda _u: page))
    assert '<a href="https://youtu.be/video000009">Nếu (A) Ra Sao? – Chíp_x ‹b›</a>' in shown and "\\" not in shown


def test_only_youtube_is_opened():
    asked = []
    reply = outliers.viral_command("https://example.com/@abc", None, fetch=lambda url: asked.append(url) or {})
    assert not reply.ok and not asked and outliers.address_in("https://youtube.com.evil.io/@a") == "" and outliers.address_in("https://www.youtube.com/@a/videos?x=1") == "/@a"


def test_why_so_many_watched_it(ctx, monkeypatch):
    from hub.agents.research import link
    asked = []
    monkeypatch.setattr(link, "summarize_link", lambda text, **_k: asked.append(text) or "vì mở đầu hay")
    outliers.remember(ctx, [Clip("aircAruvnKk", "Một", 99_000, 30, "10:00", "K", 11_000, 9.0)])
    assert outliers.as_command("vì sao video số 1 nhiều người xem?", ctx) == "/viral xem 1"
    assert outliers.viral_command("xem 1", ctx) == "vì mở đầu hay" and "gấp 9.0 lần" in asked[0] and video.recent(ctx).endswith("aircAruvnKk")
    assert video.part_of(asked[0], 1200) == (0, 0)                                    # the numbers in the question are no times
    assert not outliers.viral_command("xem 5", ctx).ok and len(asked) == 1


@pytest.mark.parametrize("text", ["tìm video viral", "mở video viral trên youtube", "video này viral không", "cách làm video viral", "ngách nào dễ kiếm tiền", "phân tích số 2", "viết kịch bản viral cho kênh nấu ăn",
                                  "phát nhạc kênh abc", "vì sao video số 1 nhiều người xem"])
def test_sentences_about_something_else(ctx, text):
    assert outliers.as_command(text, ctx) is None


@pytest.mark.parametrize("text", ["kênh @abc video nào vượt trội", "tìm video vượt trội ngách nấu ăn", "https://www.youtube.com/@abc có video nào viral", "video nào nổi bật trong chủ đề khoa học", "kênh chíp siêu năng có video nào nhiều view bất thường"])
def test_sentences_that_ask_for_it(ctx, text):
    command, _arg = quick.find(quick.as_command(text, ctx))
    assert command.name == "viral"


def test_the_old_list_is_forgotten(ctx):
    outliers.remember(ctx, [Clip("aircAruvnKk", "Một", 1)])
    saved = json.loads(outliers._memory().read_text(encoding="utf-8"))
    saved["telegram:7"]["at"] -= 2 * 86400
    outliers._memory().write_text(json.dumps(saved), encoding="utf-8")
    assert outliers.recent(ctx) == []


# =========================================================================== is there room in a niche
TOI = "https://www.youtube.com/@TOI-Histoire"


def page(name: str, views: list[str], people: str = "7 nghìn người đăng ký, 53 video", tag: str = "", **more) -> dict:
    data = channel(name, views, **more)
    data["header"] = {"pageHeaderViewModel": {"metadata": {"rows": [{"metadataParts": [{"text": {"content": "7 N53"}, "accessibilityLabel": people}]}]}}}
    for item in data["items"]:
        item["lockupViewModel"]["contentId"] = (tag or name)[:5].ljust(5, "x") + item["lockupViewModel"]["contentId"][-6:]
    return data


def hit(address: str, title: str, age: str = "2 ngày trước") -> dict:
    found = result(address)
    found["videoRenderer"] |= {"title": {"runs": [{"text": title}]}, "publishedTimeText": {"simpleText": age}}
    return found


class Judge:
    """Stands for the model: the search words first, then the answer."""

    def __init__(self, plan='{"niche": "Hoạt hình ngôi bạn", "queries": ["Nếu bạn bay được thì sao"]}', answer="KENH: 1, 2\n\n**Còn làm được.**\n- MinHee thường 32 nghìn."):
        self.replies, self.prompts = [plan, answer], []

    def __call__(self, _agent):
        return self

    def invoke(self, prompt, **_kwargs):
        self.prompts.append(prompt)
        reply = self.replies[len(self.prompts) - 1]
        if isinstance(reply, Exception):
            raise reply
        return AIMessage(content=reply)


def youtube(url: str) -> dict:
    if "/results" in url:
        return {"r": [hit("/@la", "Phim bộ tập 5"), hit("/@minhee", "Nếu bạn bay được thì sao nhỉ"), hit("/@cu", "Nếu bạn bay được thì sao", "4 năm trước"), hit("/@TOI-Histoire", "Nếu bạn bay")]}
    return {"@TOI": page("TOI", ["2M"] * 9 + ["40M"], "418 nghìn người đăng ký, 35 video"), "@min": page("MinHee", ["32K"] * 10), "@la/": page("Phim", ["1K"] * 10)}[url.removeprefix(outliers.SITE + "/")[:4]]


def test_the_question_that_was_not_understood(place):
    """25/12/2026: a channel link and "ngách kênh này còn làm tốt không" was answered with "trang không có nội dung chữ"."""
    from hub import niche
    web, judge = quick.Context("web", thread="t"), Judge()
    command, arg = quick.find(quick.as_command(f"{TOI}\nngách kênh này còn làm tốt không", web))
    assert command.name == "niche" and command.uses_llm(arg)
    reply = niche.niche_command(arg, web, youtube, judge)
    assert "**Còn làm được.**" in reply and "KENH" not in reply and "Hoạt hình ngôi bạn" in reply
    assert "[MinHee](https://www.youtube.com/@minhee): 7 nghìn người đăng ký · 53 video · thường 32 nghìn" in reply and "Phim" not in reply
    assert "1/1 kênh dưới 10 nghìn người đăng ký" in reply and "418 nghìn người đăng ký" in judge.prompts[1] and "@cu" not in reply
    assert quick.as_command("ngách này cạnh tranh không", web) == f"/niche {TOI} ngách này cạnh tranh không"
    assert reply.buttons == [[("🎬 Phân tích: Video 9", "/viral xem TOIxx000009")]] and outliers.recent(web)[0].views == 40_000_000


def test_a_channel_link_alone_shows_the_channel(place):
    web = quick.Context("web", thread="t")
    command, arg = quick.find(quick.as_command(TOI, web))
    assert command.name == "viral" and not command.uses_llm(arg)
    reply = outliers.viral_command(arg, web, youtube)
    assert "418 nghìn người đăng ký · 35 video" in reply and reply.buttons[-1] == [("🔎 Nghiên cứu ngách này", f"/niche {TOI}")]
    assert quick.as_command("youtube.com/@TOI-Histoire", web) == "/viral https://youtube.com/@TOI-Histoire"


def test_without_a_model_the_numbers_are_shown(place):
    from hub import niche
    reply = niche.niche_command(TOI, None, youtube, Judge(RuntimeError("quota"), RuntimeError("quota")))
    assert "Model chưa trả lời được" in reply and "MinHee" in reply and "các kênh như TOI" in reply


def test_a_wrong_channel_link_is_told(place):
    from hub import niche

    def closed(_url):
        raise OSError("HTTP Error 404")
    judge = Judge()
    assert not niche.niche_command("https://www.youtube.com/@khongco", None, closed, judge).ok and not judge.prompts
    assert not niche.niche_command("https://example.com/a", None, closed, judge).ok and not niche.niche_command("", None).ok


@pytest.mark.parametrize("answer, kept, left", [("KENH: 1, 3\n\n**Còn.**", [1, 3], "**Còn.**"), ("KEN\nH: 1, 2, 12\n\n**Còn**", [1, 2, 12], "**Còn**"), ("KENH: 1,\n 4, 5\n**Còn.** x", [1, 4, 5], "**Còn.** x"),
                                                ("KENH: 1, 9 và 4\nCòn 3 kênh", [1, 9, 4], "Còn 3 kênh"), ("KENH: 1, 2\n\n3 kênh Việt đang lên", [1, 2], "3 kênh Việt đang lên"), ("Còn làm", list(range(1, 13)), "Còn làm")])
def test_the_line_with_the_channels(answer, kept, left):
    from hub import niche
    assert niche._split(answer, 12) == (kept, left)


def test_going_up_and_down():
    def clips(new, old, age=30):
        return [Clip(str(i), "t", new, age + i) for i in range(6)] + [Clip(f"o{i}", "t", old, age + 30 + i) for i in range(6)]
    assert outliers.trend(clips(9000, 1000)).word == "đang lên" and outliers.trend(clips(1000, 9000)).word == "đang xuống" and outliers.trend(clips(1000, 1100)).word == "ổn định"
    assert outliers.trend(clips(1000, 9000, 4)) is None and outliers.trend(clips(1, 1)[:5]) is None          # new videos still collect views
    assert outliers.pace(clips(1, 1)) == "5 video/tháng" or "video" in outliers.pace(clips(1, 1))


@pytest.mark.parametrize("text", ["ngách nấu ăn cho bé còn làm được không", "nghiên cứu ngách what if đời thường", "@TOI-Histoire kênh này còn làm tốt không", f"{TOI}/videos kênh này nói về gì",
                                  f"phân tích ngách của kênh này {LINK}", "đánh giá ngách youtube truyện ma"])
def test_questions_about_a_niche(ctx, text):
    assert quick.as_command(text, ctx).startswith("/niche ")


@pytest.mark.parametrize("text", ["ngách này còn làm tốt không", "ngách nào dễ kiếm tiền", "nghiên cứu ngách kinh doanh cà phê", f"mở {TOI}", "tìm hiểu kênh bán hàng", "phân tích kênh phân phối", "nhà trong ngách nhỏ có nên mua không"])
def test_sentences_that_are_not_about_a_niche(ctx, text):
    assert not (quick.as_command(text, ctx) or "").startswith("/niche")


def test_a_button_names_its_video_and_keeps_meaning_it(ctx, monkeypatch):
    from hub.agents.research import link
    asked = []
    monkeypatch.setattr(link, "summarize_link", lambda text, **_k: asked.append(text) or "ok")
    old = Clip("aircAruvnKk", "Nếu Bạn Bị Mắc Kẹt Bên Trong Cơ Thể Của Crush Suốt Một Ngày? | Lỡ Mà Thật", 99_000, times=9.0)
    [[(label, command)]] = outliers.buttons([old])
    assert label == "🎬 Phân tích: Nếu Bạn Bị Mắc Kẹt Bên Trong Cơ Thể Của…" and len(command.encode()) <= 64
    outliers.remember(ctx, [old])
    outliers.viral_command(command.removeprefix("/viral "), ctx)
    outliers.remember(ctx, [Clip("bbbbbbbbbbb", "Danh sách mới", 5000, times=3.0)])
    outliers.viral_command(command.removeprefix("/viral "), ctx)
    assert "gấp 9.0 lần" in asked[0] and all("watch?v=aircAruvnKk" in a for a in asked) and "Danh sách mới" not in asked[1]
    assert quick.find(command)[0].uses_llm(quick.find(command)[1])


# =========================================================================== "kênh tôi"
MY = "https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv"
ASKED = f"{MY}\nlà kênh của tôi và hiện tại chưa có video nào bùng nổ view có phải là do ngách của tôi bão hòa rồi phải không, nên thay đổi nội dung như nào để bùng nổ view"


@pytest.fixture
def store(place):
    from hub.memory.store import MemoryStore
    return MemoryStore()


def web(store, thread="web-1"):
    return quick.Context("web", thread=thread, store=store)


def small_niche(url: str) -> dict:
    """The user's channel (27 views), two small ones people watch, two nobody does."""
    if "/results" in url:
        return {"r": [hit(f"/@{n}", "Nếu bạn bay được thì sao nhỉ") for n in ("aaaa", "bbbb", "cccc", "dddd")]}
    name, views = {"/channel/": ("Dark", "27"), "/@aaaa/vi": ("Anna", "5K"), "/@bbbb/vi": ("Bona", "40"), "/@cccc/vi": ("Cara", "30"), "/@dddd/vi": ("Dora", "20")}[url.removeprefix(outliers.SITE)[:9]]
    return page(name, [views] * 10, "211 người đăng ký, 67 video")


ADVICE = "KENH: K1, K2, K3, K4, K5\n\nChào bạn, ngách chưa bão hòa.\n\n**Điểm khác nhau thấy được:**\n- K2 đặt tiêu đề rõ hơn.\n\nNgách này không bão hòa đâu."


def test_the_channel_is_remembered_in_every_later_chat(store):
    """25/12/2026: "… là kênh của tôi … có phải do ngách bão hòa" got a list of videos, and "ngách hiện tại kênh tôi" was searched for as a topic."""
    from hub import niche
    command, arg = quick.find(quick.as_command(ASKED, web(store)))
    judge = Judge(answer=ADVICE)
    reply = niche.niche_command(arg, web(store), small_niche, judge)
    assert command.name == "niche" and "Đã nhớ **Dark** là kênh của bạn" in reply and "nên thay đổi nội dung" in judge.prompts[1]
    assert store.read_user_memory().strip() == f"- Kênh YouTube của tôi: Dark {MY}"
    later = quick.as_command("vậy bạn đánh giá ngách hiện tại kênh tôi như thế nào", web(store, "web-2"))
    assert later == f"/niche {MY} vậy bạn đánh giá ngách hiện tại kênh tôi như thế nào"
    again = niche.niche_command(later.removeprefix("/niche "), web(store, "web-2"), small_niche, Judge(answer=ADVICE))
    assert "Đã nhớ" not in again and "kênh CỦA NGƯỜI DÙNG" in judge.prompts[1]
    assert quick.as_command("xem kênh tôi", web(store, "web-3")) == f"/viral {MY}" == quick.as_command("kênh tôi video nào nổi bật nhất", web(store))


def test_the_owner_is_told_the_count_not_the_mood_of_the_model(store):
    from hub import niche
    reply = niche.niche_command(quick.find(quick.as_command(ASKED, web(store)))[1], web(store), small_niche, Judge(answer=ADVICE))
    assert "Ngách này khó với kênh nhỏ, nhưng chưa hết cửa" in reply and "1/4 kênh nhỏ khác" in reply and "đứng thứ 4/5" in reply
    assert "- Anna đặt tiêu đề rõ hơn." in reply and "K2" not in reply and "không bão hòa đâu" not in reply and "Chào bạn" not in reply


def test_the_channels_found_before_are_looked_at_again(store):
    from hub import niche
    niche.niche_command(f"{MY} ngách này sao rồi", web(store), small_niche, Judge(answer=ADVICE))
    assert niche.known_same("/channel/UCabcdefghijklmnopqrstuv") == ["/@aaaa", "/@bbbb", "/@cccc", "/@dddd"]
    nothing = niche.niche_command(f"{MY} ngách này sao rồi", web(store), lambda u: {} if "/results" in u else small_niche(u), Judge(answer=ADVICE))
    assert "Anna" in nothing and "5 kênh cùng ngách" in nothing


def test_forgetting_and_changing_the_channel(store):
    from hub.memory.about import memory_command
    said, [[(_label, undo)]] = outliers.keep_mine(web(store), "Dark", "/channel/UCabcdefghijklmnopqrstuv")
    store.append_user_memory("Tôi thích trả lời ngắn")
    assert "Đã nhớ" in said and outliers.keep_mine(web(store), "Dark", "/channel/UCabcdefghijklmnopqrstuv") == ("", [])
    outliers.keep_mine(web(store), "Mới", "/@moi")
    assert outliers.my_channel(web(store)) == "/@moi" and "Dark" not in store.read_user_memory() and "trả lời ngắn" in store.read_user_memory()
    memory_command("quên " + outliers.keep_mine(web(store), "Dark", "/@dark")[1][0][0][1].removeprefix("/memory quên "), web(store))
    assert outliers.my_channel(web(store)) == "" and undo.startswith("/memory quên #")
    assert outliers.my_channel(quick.Context("telegram", chat_id=-5, user_id=7, store=store)) == "" == outliers.keep_mine(quick.Context("telegram", chat_id=-5, user_id=7, store=store), "X", "/@x")[0]


def test_an_unknown_channel_is_asked_for(store):
    from hub import niche
    for command, run in (("đánh giá kênh của mình", niche.niche_command), ("kênh tôi video nào nổi bật nhất", outliers.viral_command)):
        arg = quick.find(quick.as_command(command, web(store)))[1]
        reply = run(arg, web(store), lambda u: pytest.fail("no page is needed"))
        assert "chưa biết kênh của bạn" in reply and not reply.ok


@pytest.mark.parametrize("text", [f"{MY} là kênh của tôi", f"kênh của tôi {MY}", f"đây là kênh mình: {MY}", f"nhớ kênh của tôi là {MY}", f"{MY} đây là kênh youtube của mình nha"])
def test_only_saying_whose_channel_it_is_costs_nothing(store, text):
    command, arg = quick.find(quick.as_command(text, web(store)))
    assert command.name == "viral" and not command.uses_llm(arg)
    assert "Đã nhớ **Dark**" in outliers.viral_command(arg, web(store), small_niche) and outliers.my_channel(web(store))


@pytest.mark.parametrize("text", [f"{MY} khác kênh tôi thế nào", f"so kênh của tôi với {MY}", f"{MY} kênh này còn làm tốt không", f"kênh tôi vừa gửi {MY}", f"{MY} {TOI} là kênh của tôi"])
def test_channels_of_others_are_not_taken_for_mine(text):
    assert not outliers.without_declaration(text)[0]


@pytest.mark.parametrize("text", ["kênh Minh Anh Story có hay không", "kênh bán hàng của tôi có vấn đề gì", "kênh này giúp tôi học tiếng Anh", "ngách hiện tại thế nào"])
def test_sentences_that_are_not_about_my_channel(store, text):
    outliers.keep_mine(web(store), "Dark", "/@dark")
    assert "@dark" not in (quick.as_command(text, web(store)) or "")
