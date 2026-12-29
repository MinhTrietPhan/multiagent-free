"""Quick commands: everyday tasks done by code (no agent, usually 0 requests), the same in every interface.

One list (``COMMANDS``) and one chain of plain-sentence readers (``NATURAL``). CLI, Telegram and VS Code ask
``find(text)`` for a ``/command`` and ``natural(text, ctx)`` for an ordinary message before the agents see it.
To add one: write ``handler(arg, ctx) -> str | Reply`` in its own module and append it here.

Order of ``NATURAL`` matters: "45 phút nữa tắt video" is a timer, not "tắt video"; "nhắc tôi mở youtube lúc 8h" is a
reminder, not "mở youtube". A reader returns None for a sentence that is not clearly its own.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from importlib import import_module
from pathlib import Path
from typing import Any

from . import activity

LOGGER = logging.getLogger("agent_hub.quick")


class Reply(str):
    """Reply text plus files to send and buttons (rows of (label, command)) for interfaces that can show them."""

    files: list[Path]
    buttons: list[list[tuple[str, str]]]

    def __new__(cls, text: str, files=(), buttons=(), ok: bool = True):
        self = super().__new__(cls, text)
        self.files = [Path(f) for f in files]
        self.buttons = [list(row) for row in buttons]
        self.ok = ok                     # False: it did not work; the chat agent may try another way
        return self

    def with_text(self, text: str) -> "Reply":
        return Reply(text, self.files, self.buttons, self.ok)


class Busy(Exception):
    """This has to wait until the running agent is done (moving to another session, a new conversation)."""


@dataclass
class Context:
    """Who asks, from where."""

    interface: str = "cli"               # cli | telegram | vscode | web | schedule
    chat_id: int = 0
    user_id: int = 0
    project: str | None = None
    store: Any = None                    # MemoryStore
    thread: str = ""
    extra: dict = field(default_factory=dict)

    @property
    def shows_buttons(self) -> bool:
        return self.interface in {"telegram", "web"}

    @property
    def at_computer(self) -> bool:
        """The user sits in front of the computer the hub runs on."""
        return self.interface in {"cli", "vscode", "web"}

    @property
    def in_group(self) -> bool:
        """A Telegram group: its id differs from the user's (a private chat has the user's own id)."""
        return bool(self.interface in {"telegram", "schedule"} and self.chat_id and self.user_id and self.chat_id != self.user_id)


@dataclass(frozen=True)
class Quick:
    name: str
    usage: str
    description: str                     # one line: /help, the "/" menu of Telegram and VS Code
    handler: str                         # "module:function" inside hub (imported when used)
    llm: bool | str = False              # may call a model (a word: only "/name <word> …"): turn lock, progress, cost
    private: bool = False                # shows things of this computer's owner: refused in a Telegram group

    def uses_llm(self, arg: str) -> bool:
        return self.llm if isinstance(self.llm, bool) else (arg or "").split(" ")[0].casefold() == self.llm

    def run(self, arg: str, ctx: Context) -> str:
        if self.private and ctx.in_group:
            return "🔒 Lệnh này chỉ dùng trong chat riêng với bot, không dùng trong nhóm."
        reply = _load(self.handler)(arg, ctx)
        if self.name in activity.COMMANDS:
            activity.record(ctx, f"/{self.name} {arg}", reply)
        return reply


COMMANDS: list[Quick] = [
    Quick("project", "[tên | đường dẫn | duyệt | đọc | nhớ <…> | chung]", "Chọn dự án để làm việc: mỗi dự án một hội thoại và bộ nhớ riêng",
          "projects:project_command", llm="đọc", private=True),
    Quick("new", "", "Phiên mới trong dự án đang làm", "projects:new_command", private=True),
    Quick("sessions", "[số]", "Các phiên cũ của dự án đang làm, mở lại để làm tiếp", "projects:sessions_command", private=True),
    Quick("stop", "", "Dừng việc đang chạy", "quick:stop_command"),
    Quick("lock", "", "Khoá bot Telegram ngay, dừng việc đang chạy", "guard:lock_command"),
    Quick("pin", "", "Nhập mã PIN; đặt mã, mở khoá bot: gõ trên máy tính", "guard:pin_command", private=True),
    Quick("remind", "<khi nào> <việc> | xoá <id>", "Nhắc việc: 30 phút nữa cho bé uống sữa", "reminders:remind_command"),
    Quick("timer", "<khi nào> <tắt video | tắt máy | khoá máy…>", "Hẹn giờ tắt video, tắt máy, khoá máy",
          "reminders:timer_command"),
    Quick("may", "ngủ | khoá | tắt | khởi động lại | huỷ", "Cho máy tính ngủ, khoá, tắt, khởi động lại (hẹn giờ: /timer)", "pc:power_command", private=True),
    Quick("screen", "", "Chụp màn hình máy tính, gửi vào đây", "desktop:screen_command", private=True),
    Quick("look", "<câu hỏi>", "Nhìn màn hình máy tính rồi trả lời (gửi ảnh màn hình lên Gemini)", "desktop:look_command",
          llm=True, private=True),
    Quick("status", "[tên ứng dụng]", "Máy tính đang thế nào, mở những gì, ứng dụng nào đang chạy", "status:status_command",
          private=True),
    Quick("app", "<tên>", "Mở ứng dụng trên máy tính: word, zalo…", "desktop:app_command"),
    Quick("show", "<tên ứng dụng>", "Đưa cửa sổ đang mở lên trước", "window_control:show_command"),
    Quick("close", "<tên ứng dụng> | hiện tại", "Đóng cửa sổ đang mở (như bấm nút X)", "window_control:close_command", private=True),
    Quick("media", "pause | next | prev | full | show | close | up | down | status", "Điều khiển video đang phát (full: toàn màn hình, show: hiện lên trước)", "desktop:media_command"),
    Quick("loa", "[tên loa]", "Xem các loa của máy, chuyển sang loa khác", "speakers:speaker_command", private=True),
    Quick("set", "độ sáng 50 | mic tắt | giao diện tối | bluetooth bật | không ngủ 2h | tiếng chrome 30…", "Chỉnh máy tính: độ sáng, micro, tiếng từng ứng dụng, giao diện, Bluetooth",
          "controls:set_command", private=True),
    Quick("info", "mạng | tốc độ mạng | cpu", "Mạng của máy, tốc độ mạng, chương trình nào đang tốn CPU", "controls:info_command", private=True),
    Quick("win", "desktop | to/nhỏ/trái/phải/kia <ứng dụng> | đôi <a>, <b>", "Xếp cửa sổ: thu nhỏ hết, phóng to, chia đôi, sang màn hình kia", "controls:win_command", private=True),
    Quick("clip", "[chữ]", "Đọc clipboard của máy, hoặc chép chữ vào đó", "controls:clip_command", private=True),
    Quick("key", "enter | ctrl+s | gõ <chữ>", "Nhấn phím hoặc gõ chữ vào cửa sổ đang ở trước (từ Telegram)", "controls:key_command", private=True),
    Quick("viet", "notepad | <chữ> (hoặc word | <chữ>)", "Ghi chữ vào trang mới của Notepad, Word; không đụng file đang mở", "write_into:command", private=True),
    Quick("tab", "mới [| chữ] | full [trang] | thoát", "Trình duyệt trên máy: mở tab mới, gõ chữ, phóng một trang ra toàn màn hình", "browser_tab:command", private=True),
    Quick("record", "[giây]", "Quay video màn hình, gửi vào đây", "controls:record_command", private=True),
    Quick("kill", "<tên ứng dụng>", "Tắt hẳn một ứng dụng bị treo", "controls:kill_command", private=True),
    Quick("canh", "[<việc> xong thì báo tôi | bo <số>]", "Canh ứng dụng, server chạy nền, repo GitHub, file đang tải, video, giá coin; có gì thì báo", "when_done:canh_command", private=True),
    Quick("lich", "[mỗi sáng 7h gửi tôi … | bo <tên>]", "Lịch tự chạy, lời nhắc và việc đang canh", "routine:lich_command", private=True),
    Quick("script", "[file | bo <tên>]", "Script chạy theo lịch: «mỗi ngày 8h chạy sao_luu.py»; gõ tên file để chạy ngay", "script_jobs:script_command", private=True),
    Quick("fact", "<câu hỏi>", "Tỷ giá, giá coin, âm lịch, đếm ngày, số request đã dùng", "facts:fact_command"),
    Quick("folder", "<việc>", "Thư mục và file: xem có gì, tạo, đổi tên, chuyển, đọc, bỏ vào thùng rác", "folders:folder_command", private=True),
    Quick("file", "<việc>", "Gộp, tách PDF · đổi, giảm dung lượng ảnh · nén, giải nén · cắt video, tách nhạc · tìm file nặng", "filework:file_command", private=True),
    Quick("video", "<link YouTube | file> <câu hỏi>", "Xem video rồi tóm tắt, trả lời: link YouTube, file trên máy, video vừa gửi", "video:video_command", llm=True, private=True),
    Quick("retention", "[file | xem <link YouTube>] [dài 10:32]", "Người xem bỏ video ở đâu: đọc file giữ chân của YouTube Studio; «xem»: Gemini xem lúc đó video nói gì",
          "retention:retention_command", llm="xem", private=True),
    Quick("viral", "<kênh | chủ đề> | xem <số>", "Video vượt trội: so với mức thường của chính kênh đó; «xem»: vì sao nhiều người xem",
          "outliers:viral_command", llm="xem"),
    Quick("niche", "<link kênh | ngách> [câu hỏi]", "Ngách YouTube còn làm được không: so các kênh cùng ngách rồi trả lời", "niche:niche_command", llm=True),
    Quick("youtube", "<từ khoá> | tìm <từ khoá>", "Phát video YouTube trên máy tính; «tìm»: hiện 5 video để chọn",
          "opener:youtube_quick"),
    Quick("save", "[desktop | documents | downloads] [tên file] | mở", "Lưu đoạn code vừa viết thành file trên máy",
          "save_file:save_command", private=True),
    Quick("find", "<tên file> [trong downloads…]", "Tìm file trên máy và gửi vào đây", "find_files:find_command",
          private=True),
    Quick("docs", "<thư mục> | <câu hỏi>", "Hỏi trên mọi tài liệu trong một thư mục: hợp đồng nào hết hạn năm nay?",
          "library:docs_command", llm=True, private=True),
    Quick("auto", "<việc nhiều bước>", "Lập kế hoạch nhiều bước, bạn duyệt rồi máy tự chạy", "automate:auto_command", llm=True,
          private=True),
    Quick("skill", "<tên> [yêu cầu] | lưu <tên> | xoá <tên>", "Skill của bạn: chạy, lưu, xoá", "automate:skill_command", llm=True,
          private=True),
    Quick("hoc", "[ngay | xem/bo/ghim <tên> | tat | bat]", "Những cách làm hub đã tự học từ việc bạn giao: xem, bỏ, giữ lại", "learn:learn_command", llm="ngay",
          private=True),
    Quick("plugin", "[link GitHub | thư mục] | bật/tắt/gỡ <tên>", "Bộ skill cài thêm: xem, cài, bật tắt, gỡ", "plugin_command:plugin_command", private=True),
    Quick("brief", "[ai] | nơi <tỉnh> | chủ đề <…>", "Bản tin sáng: thời tiết, việc hôm nay, tin tức", "brief:brief_command",
          llm="ai", private=True),
    Quick("weather", "[nơi]", "Thời tiết 3 ngày", "brief:weather_command"),
    Quick("alerts", "[bật | tắt <loại>] | im 22h-7h", "Chủ động báo: pin yếu, ổ đĩa sắp đầy",
          "alerts:alerts_command", private=True),
    Quick("backup", "[xem | gửi | khôi phục <số>]", "Sao lưu lịch nhắc, bộ nhớ, skill của hub",
          "backup:backup_command", private=True),
    Quick("sources", "", "Nguồn của lần research gần nhất: từng trang, link", "agents.research.sources:sources_command"),
    Quick("memory", "[thêm <…> | quên <số>]", "Điều hub đang nhớ về bạn (nói «nhớ là …» để thêm)", "memory.about:memory_command", private=True),
    Quick("say", "<chữ>", "Đọc thành tiếng (để trống: đọc câu trả lời gần nhất)", "speak:say_command"),
    Quick("voice", "on | auto | off", "Trả lời bằng giọng nói trong Telegram", "speak:voice_command"),
]

NATURAL: list[str] = [
    "script_jobs:natural",
    "limits:natural",
    "write_into:natural",
    "tv_words:natural",
    "when_done:natural",
    "routine:natural",
    "whole:natural",
    "projects:natural",
    "save_file:natural",
    "alerts:natural",
    "backup:natural",
    "reminders:natural",
    "memory.about:natural",
    "brief:natural",
    "brief:natural_weather",
    "controls:natural",
    "folders:natural",
    "filework:natural",
    "facts:natural",
    "status:natural",
    "desktop:natural_screen",
    "opener:natural_choice",
    "speakers:natural",
    "understand:natural",
    "window_control:natural",
    "find_files:natural",
    "desktop:natural_app",
    "quick:natural_open",
]
AS_WRITTEN = {"write_into:natural"}                             # "mở tab mới trong chrome": the browser's name matters
PRIVATE_READERS = {"script_jobs:natural", "write_into:natural", "whole:natural", "when_done:natural", "routine:natural", "folders:natural", "controls:natural", "filework:natural", "speakers:natural", "understand:natural", "memory.about:natural", "projects:natural", "save_file:natural", "window_control:natural", "status:natural", "desktop:natural_screen", "find_files:natural",
                   "brief:natural", "alerts:natural", "backup:natural"}                                      # not in a Telegram group


def _load(path: str):
    module, _, name = path.partition(":")
    return getattr(import_module(f"hub.{module}"), name)


def find(text: str) -> tuple[Quick, str] | None:
    """(command, argument) when the message is one of COMMANDS ("/name …" or Telegram's "/name@bot …")."""
    text = (text or "").strip()
    if not text.startswith("/"):
        return None
    head = text.split(None, 1)
    name = head[0][1:].split("@", 1)[0].lower()
    command = next((c for c in COMMANDS if c.name == name), None)
    return (command, head[1].strip() if len(head) > 1 else "") if command else None


_SERIOUS = re.compile(r"/(?:may (?!huy)|timer\b|close\b|kill\b|key\b|set don thung rac|media (?:lock|close)\b|backup dong-y|auto chay|plugin (?:cai [0-9a-f]|go-luon)|undo yes|script (?!bo )|canh chay)")


def is_serious(command: str) -> bool:
    """Tapped by accident on a message of last week, this would shut down the computer, close a window, run a plan…"""
    from .schedules import fold
    return bool(_SERIOUS.match(fold(command)))


# Sentences for a command that calls a model: they become "/name …" so the interface runs it like a typed command
# (turn lock, progress, cost line).
REWRITES: list[str] = ["desktop:as_command", "automate:as_command", "library:as_command", "plugin_command:as_command"]
CHAT_REWRITES: list[str] = ["retention:as_command", "niche:as_command", "outliers:as_command", "video:as_command"]      # these also need to know the chat (text, ctx)


def _several_kinds(text: str) -> bool:
    """"tra giá vàng, lưu ra file rồi nhắc tôi 5h xem lại": one command would do a third of it and drop the rest."""
    from .agents.manager.words import wants_manager
    return wants_manager(text)


def as_command(text: str, ctx: Context) -> str | None:
    """"màn hình đang báo lỗi gì" → "/look …", or None."""
    if not (text or "").strip() or text.lstrip().startswith("/") or _several_kinds(text):
        return None
    for path in REWRITES + CHAT_REWRITES:
        try:
            command = _load(path)(text, ctx) if path in CHAT_REWRITES else _load(path)(text)
        except Exception:
            LOGGER.exception("Quick rewrite %s failed", path)
            continue
        if command and find(command) and not (ctx.in_group and find(command)[0].private):
            return command
    return None


def natural(text: str, ctx: Context) -> str | None:
    """Reply when a plain sentence clearly asks for something code can do right away, else None."""
    if not (text or "").strip() or text.lstrip().startswith("/") or _several_kinds(text):
        return None
    from .opener import without_browser
    asked = without_browser(text)                                 # "mở chrome bật youtube" → "mở youtube"
    for path in NATURAL:
        if ctx.in_group and path in PRIVATE_READERS:
            continue
        try:
            reply = _load(path)(text if path in AS_WRITTEN else asked, ctx)
        except Busy:
            raise
        except Exception:                     # a reader that breaks must not cost the user their message
            LOGGER.exception("Quick reader %s failed", path)
            continue
        if reply:
            if path in activity.READERS:
                activity.record(ctx, text, reply)
            return reply
    return None


def help_lines() -> list[str]:
    return [f"/{c.name}{' ' + c.usage if c.usage else ''} — {c.description}" for c in COMMANDS]


def stop_command(_arg: str, _ctx: Context) -> str:
    from .cancel import stop_reply
    return stop_reply()


def natural_open(text: str, ctx: Context) -> str | None:
    from .opener import chat_key, natural_reply
    return natural_reply(text, key=chat_key(ctx))
