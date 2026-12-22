"""Quick commands: everyday tasks done by code (no agent, usually 0 requests), the same in every interface.

One list (``COMMANDS``) and one chain of plain-sentence readers (``NATURAL``). CLI, Telegram and VS Code ask
``find(text)`` for a ``/command`` and ``natural(text, ctx)`` for an ordinary message before the agents see it.
To add one: write ``handler(arg, ctx) -> str | Reply`` in its own module and append it here.

Order of ``NATURAL`` matters: "45 phút nữa tắt video" is a timer, not "tắt video"; "nhắc tôi mở youtube lúc 8h" is a
reminder, not "mở youtube". A reader returns None for a sentence that is not clearly its own.
"""
from __future__ import annotations

import logging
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

    interface: str = "cli"               # cli | telegram | vscode | schedule
    chat_id: int = 0
    user_id: int = 0
    project: str | None = None
    store: Any = None                    # MemoryStore
    thread: str = ""
    extra: dict = field(default_factory=dict)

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
    Quick("may", "ngủ | khoá | tắt | huỷ", "Cho máy tính ngủ, khoá, tắt (hẹn giờ: /timer)", "pc:power_command", private=True),
    Quick("screen", "", "Chụp màn hình máy tính, gửi vào đây", "desktop:screen_command", private=True),
    Quick("look", "<câu hỏi>", "Nhìn màn hình máy tính rồi trả lời (gửi ảnh màn hình lên Gemini)", "desktop:look_command",
          llm=True, private=True),
    Quick("status", "[tên ứng dụng]", "Máy tính đang thế nào, mở những gì, ứng dụng nào đang chạy", "status:status_command",
          private=True),
    Quick("app", "<tên>", "Mở ứng dụng trên máy tính: word, zalo…", "desktop:app_command"),
    Quick("show", "<tên ứng dụng>", "Đưa cửa sổ đang mở lên trước", "window_control:show_command"),
    Quick("close", "<tên ứng dụng> | hiện tại", "Đóng cửa sổ đang mở (như bấm nút X)", "window_control:close_command", private=True),
    Quick("media", "pause | next | prev | full | show | close | up | down | status", "Điều khiển video đang phát (full: toàn màn hình, show: hiện lên trước)", "desktop:media_command"),
    Quick("youtube", "<từ khoá> | tìm <từ khoá>", "Phát video YouTube trên máy tính; «tìm»: hiện 5 video để chọn",
          "opener:youtube_quick"),
    Quick("save", "[desktop | documents | downloads] [tên file] | mở", "Lưu đoạn code vừa viết thành file trên máy",
          "save_file:save_command", private=True),
    Quick("find", "<tên file> [trong downloads…]", "Tìm file trên máy và gửi vào đây", "find_files:find_command",
          private=True),
    Quick("docs", "<thư mục> | <câu hỏi>", "Hỏi trên mọi tài liệu trong một thư mục: hợp đồng nào hết hạn năm nay?",
          "library:docs_command", llm=True, private=True),
    Quick("chi", "<món> <số tiền> | tuần này | xuất", "Ghi chi tiêu: cà phê 35k; xem tổng theo nhóm",
          "ledger:expense_command", private=True),
    Quick("note", "<nội dung> | tìm <từ>", "Ghi chú nhanh, xem và tìm lại", "ledger:note_command", private=True),
    Quick("watch", "<link> [khi giá dưới 5tr | khi có chữ …] [mỗi 2 tiếng]", "Theo dõi trang web, báo khi có thay đổi",
          "watch:watch_command"),
    Quick("collect", "<cần gì> | <link> <cột>", "Gom dữ liệu web ra Excel: 20 quán cà phê ở quận 1, kèm địa chỉ",
          "collect:collect_command", llm=True),
    Quick("auto", "<việc nhiều bước>", "Lập kế hoạch nhiều bước, bạn duyệt rồi máy tự chạy", "automate:auto_command", llm=True,
          private=True),
    Quick("skill", "<tên> [yêu cầu] | lưu <tên> | xoá <tên>", "Skill của bạn: chạy, lưu, xoá", "automate:skill_command", llm=True,
          private=True),
    Quick("brief", "[ai] | nơi <tỉnh> | chủ đề <…>", "Bản tin sáng: thời tiết, việc hôm nay, tin tức", "brief:brief_command",
          llm="ai", private=True),
    Quick("weather", "[nơi]", "Thời tiết 3 ngày", "brief:weather_command"),
    Quick("mail", "[số | tìm <từ> | ai]", "Đọc thư chưa đọc (chỉ đọc)", "mailbox:mail_command", llm="ai", private=True),
    Quick("calendar", "[hôm nay | ngày mai | tuần này]", "Xem lịch của bạn (chỉ đọc)", "calendar_feed:calendar_command",
          private=True),
    Quick("alerts", "[bật | tắt <loại>] | thư <từ> | im 22h-7h", "Chủ động báo: sắp tới giờ hẹn, thư đang chờ, pin yếu, ổ đĩa sắp đầy",
          "alerts:alerts_command", private=True),
    Quick("backup", "[xem | gửi | khôi phục <số>]", "Sao lưu ghi chú, chi tiêu, lịch nhắc, bộ nhớ, skill của hub",
          "backup:backup_command", private=True),
    Quick("video", "<chủ đề> | dừng", "Làm video bằng công cụ của bạn, xong gửi file về", "video:video_command", private=True),
    Quick("sources", "", "Nguồn của lần research gần nhất: từng trang, link", "agents.research.sources:sources_command"),
    Quick("memory", "[thêm <…> | quên <số>]", "Điều hub đang nhớ về bạn (nói «nhớ là …» để thêm)", "memory.about:memory_command", private=True),
    Quick("say", "<chữ>", "Đọc thành tiếng (để trống: đọc câu trả lời gần nhất)", "speak:say_command"),
    Quick("voice", "on | auto | off", "Trả lời bằng giọng nói trong Telegram", "speak:voice_command"),
]

NATURAL: list[str] = [
    "projects:natural",
    "save_file:natural",
    "alerts:natural",
    "backup:natural",
    "watch:natural",
    "reminders:natural",
    "memory.about:natural",
    "brief:natural",
    "brief:natural_weather",
    "mailbox:natural",
    "calendar_feed:natural",
    "status:natural",
    "desktop:natural_screen",
    "opener:natural_choice",
    "understand:natural",
    "window_control:natural",
    "find_files:natural",
    "ledger:natural_note",
    "ledger:natural_expense",
    "desktop:natural_app",
    "quick:natural_open",
]
PRIVATE_READERS = {"understand:natural", "memory.about:natural", "projects:natural", "save_file:natural", "window_control:natural", "status:natural", "desktop:natural_screen", "find_files:natural", "ledger:natural_note", "ledger:natural_expense",
                   "brief:natural", "mailbox:natural", "calendar_feed:natural", "alerts:natural", "backup:natural"}                                      # not in a Telegram group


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


# Sentences for a command that calls a model: they become "/name …" so the interface runs it like a typed command
# (turn lock, progress, cost line).
REWRITES: list[str] = ["desktop:as_command", "automate:as_command", "collect:as_command", "library:as_command"]


def as_command(text: str, ctx: Context) -> str | None:
    """"lấy 20 quán cà phê … ra excel" → "/collect …", or None."""
    if not (text or "").strip() or text.lstrip().startswith("/"):
        return None
    for path in REWRITES:
        try:
            command = _load(path)(text)
        except Exception:
            LOGGER.exception("Quick rewrite %s failed", path)
            continue
        if command and find(command) and not (ctx.in_group and find(command)[0].private):
            return command
    return None


def natural(text: str, ctx: Context) -> str | None:
    """Reply when a plain sentence clearly asks for something code can do right away, else None."""
    if not (text or "").strip() or text.lstrip().startswith("/"):
        return None
    from .opener import without_browser
    asked = without_browser(text)                                 # "mở chrome bật youtube" → "mở youtube"
    for path in NATURAL:
        if ctx.in_group and path in PRIVATE_READERS:
            continue
        try:
            reply = _load(path)(asked, ctx)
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
