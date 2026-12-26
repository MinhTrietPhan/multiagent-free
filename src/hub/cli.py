
"""Chat loop. Handles agent questions (interrupts) transparently.

Chọn agent thẳng:  /qa <câu hỏi>   /context <yêu cầu>   -> bỏ qua bước LLM điều phối (đỡ tốn request).
Lệnh:              /help  /agents  /models  /reset  /review  /undo  /doc  /doctor  /paste
Ảnh:               kéo file ảnh vào terminal hoặc /paste (ảnh trong clipboard); xem hub.images.
"""
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.types import Command
import os
import re
import shutil
import sys
import textwrap
import threading
import time
from pathlib import Path
from .agents.code.undo import undo_command
from . import act, cancel, learn, menu, projects, quick
from .checkpoint import compact_thread, delete_thread, drop_pending, has_state, pending_interrupt
from .doctor import run_doctor
from .documents import ask_file
from .faults import swallowed
from .graph import build_hub
from .images import PRIVACY_NOTE, ImageError
from .model_router import TRACKER
from .progress import listening
from .registry import AGENTS
from .review import run_review
from .memory import MemoryStore
from .memory.store import recall_report
from .skills import SkillRegistry
from .tools.builtin import register_builtin_tools
from .tools.mcp import has_mcp_servers, load_mcp_tools
from .usage import privacy_report, record_turn, usage_report



_ANSI = {
    "reset": "\033[0m",
    "bold": "\033[1m",
    "cyan": "\033[96m",
    "green": "\033[92m",
    "yellow": "\033[93m",
    "red": "\033[91m",
    "dim": "\033[2m",
    "blue": "\033[94m",
}


def _color_enabled(stream=None) -> bool:
    """Enable ANSI only for interactive terminals; respect NO_COLOR/FORCE_COLOR."""
    if os.getenv("NO_COLOR") is not None:
        return False
    if os.getenv("FORCE_COLOR"):
        return True
    stream = stream or sys.stdout
    try:
        return bool(stream.isatty())
    except (AttributeError, OSError):
        return False


def _paint(text: str, color: str, enabled: bool = True, *, bold: bool = False) -> str:
    if not enabled:
        return text
    prefix = (_ANSI["bold"] if bold else "") + _ANSI[color]
    return f"{prefix}{text}{_ANSI['reset']}"


def spinner_enabled() -> bool:
    return os.getenv("HUB_SPINNER", "true").strip().lower() not in {"0", "false", "no", "off"}


class Spinner:
    """"Đang trả lời… <bước> · 12s" while a turn runs, so the CLI never looks frozen.

    Interactive terminals get one self-updating line on stderr (cleared before anything else is
    printed); pipes and logs get one plain line per new step instead. Steps come from
    ``hub.progress.report`` (agents) and ``hub.progress.detail`` (LLM gateway).
    """

    FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
    ASCII_FRAMES = "|/-\\"

    def __init__(self, stream=None, enabled: bool | None = None, interval: float = 0.1,
                 label: str = "Đang trả lời…"):
        self.stream = stream or sys.stderr
        self.enabled = spinner_enabled() if enabled is None else enabled
        try:
            self.tty = bool(self.stream.isatty())
        except (AttributeError, OSError):
            self.tty = False
        self.interval = interval
        self.label = label
        self.stage = ""
        self._printed = ""
        self._width = 0
        self._frames = self.FRAMES
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._started = 0.0
        self.running = False

    def _write(self, text: str) -> None:
        try:
            self.stream.write(text)
        except UnicodeEncodeError:            # legacy code page: keep the line readable
            self._frames = self.ASCII_FRAMES
            encoding = getattr(self.stream, "encoding", None) or "ascii"
            self.stream.write(text.encode(encoding, "replace").decode(encoding, "replace"))
        self.stream.flush()

    def update(self, stage: str) -> None:
        """Progress listener: remember the step; non-TTY streams print each new step once."""
        with self._lock:
            self.stage = stage
            if not (self.running and self.enabled and not self.tty) or stage == self._printed:
                return
            self._printed = stage
        self._write(f"  … {stage}\n")

    def line(self, tick: int = 0) -> str:
        elapsed = int(time.monotonic() - self._started) if self._started else 0
        with self._lock:
            stage = self.stage
        frame = self._frames[tick % len(self._frames)]
        text = f"{frame} {self.label}" + (f" {stage}" if stage else "") + f" · {elapsed}s"
        width = max(20, shutil.get_terminal_size((100, 24)).columns - 1)
        return text if len(text) <= width else text[: width - 1] + "…"

    def _loop(self) -> None:
        tick = 0
        while not self._stop.wait(self.interval):
            text = self.line(tick)
            pad = max(0, self._width - len(text))
            self._width = len(text)
            self._write("\r" + _paint(text, "dim", _color_enabled(self.stream)) + " " * pad)
            tick += 1

    def start(self) -> "Spinner":
        if not self.enabled or self.running:
            return self
        self._started = time.monotonic()
        self._stop.clear()
        self.running = True
        if self.tty:
            first = self.line()
            self._write(_paint(first, "dim", _color_enabled(self.stream)))
            self._width = len(first)
            self._thread = threading.Thread(target=self._loop, name="hub-spinner", daemon=True)
            self._thread.start()
        return self

    def stop(self) -> None:
        if not self.running:
            return
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1)
            self._thread = None
        if self.tty:
            self._write("\r" + " " * self._width + "\r")
        self.running = False
        self._printed = ""

    def __enter__(self) -> "Spinner":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()


def call_with_progress(fn, *args, spinner: Spinner | None = None, **kwargs):
    """Run ``fn`` with the "đang trả lời" line; it is cleared before the caller prints anything."""
    spinner = spinner or Spinner()
    with listening(spinner.update), spinner, cancel.turn():
        if threading.current_thread() is threading.main_thread():
            return cancel.interruptible(fn, *args, **kwargs)      # Ctrl+C stops this turn, not the program
        return fn(*args, **kwargs)


def _text_or_stopped(fn, *args, **kwargs) -> str:
    """call_with_progress for a command that returns text; Ctrl+C gives the "stopped" line."""
    try:
        return call_with_progress(fn, *args, **kwargs)
    except cancel.Stopped:
        return cancel.stopped_text()


def invoke_with_progress(app, payload, config, spinner: Spinner | None = None):
    return call_with_progress(app.invoke, payload, config, spinner=spinner)


DOC_USAGE = ("Cách dùng: /doc <đường dẫn> | <câu hỏi>   (bỏ câu hỏi để tóm tắt)\n"
             "  Ví dụ: /doc D:/tai-lieu/hop-dong.pdf | thời hạn thanh toán là bao lâu?\n"
             "  Đường dẫn có dấu cách: /doc \"D:/Tài liệu/báo cáo.docx\" tóm tắt số liệu chính")


def parse_doc_args(raw: str) -> tuple[str, str]:
    """'<path> | <question>', '"<path with spaces>" <question>' or '<path>' -> (path, question)."""
    value = raw.strip()
    if not value:
        return "", ""
    if value[0] in "\"'":
        end = value.find(value[0], 1)
        if end > 0:
            return value[1:end].strip(), value[end + 1:].strip().lstrip("|").strip()
    if "|" in value:
        path, _, question = value.partition("|")
        return path.strip().strip("\"'"), question.strip()
    if Path(value).expanduser().exists():
        return value, ""
    path, _, question = value.partition(" ")
    return path, question.strip()


IMAGE_USAGE = ("Ảnh trong terminal: kéo file ảnh vào cửa sổ (đường dẫn được dán vào), hoặc chụp Win+Shift+S rồi gõ "
               "/paste [câu hỏi]. Thêm /code, /qa... để agent đó dùng nội dung ảnh, ví dụ: /paste /code sửa lỗi này")


def take_images(text: str, agent_names: list[str]) -> tuple[str, list[Path]]:
    """'/paste <rest>' -> clipboard image + rest; image paths dragged into the message are pulled out.

    /doc keeps its own path argument. Raises ImageError (clipboard empty, images used with a command
    that cannot take them)."""
    from .images import ImageError, grab_clipboard, split_image_paths
    paths: list[Path] = []
    head = text.split()[0].lower() if text.split() else ""
    if head == "/paste":
        paths.append(grab_clipboard())
        text = text[len("/paste"):].strip()
        head = text.split()[0].lower() if text.split() else ""
    if head == "/doc":
        return text, paths
    found, rest = split_image_paths(text)
    if found:
        paths += found
        text = rest
        head = text.split()[0].lower() if text.split() else ""
    if paths and head.startswith("/") and head[1:] not in agent_names:
        raise ImageError(f"Ảnh không dùng được với {head}. " + IMAGE_USAGE)
    return text, paths


def image_turn(text: str, paths: list[Path], agent_names: list[str], llm_factory=None) -> tuple[str | None, str]:
    """Images + message -> (direct answer, '') when no agent is named, else (None, agent request with
    the image content as text). One vision request either way."""
    from .images import answer_images, describe_images, load_all, with_image_text
    kwargs = {"llm_factory": llm_factory} if llm_factory else {}
    images = load_all(paths)
    forced, body = parse_route(text, agent_names)
    if forced is None:
        return call_with_progress(answer_images, images, text, **kwargs), ""
    description = call_with_progress(describe_images, images, body, **kwargs)
    return None, f"/{forced} " + with_image_text(body or "Xem nội dung ảnh đính kèm và xử lý.", images, description)


def input_prompt(label: str = "Bạn") -> str:
    """Distinct prompt so user input is visually separated from agent output."""
    color = _color_enabled()
    label_text = _paint(label.upper(), "cyan", color, bold=True)
    arrow = _paint("❯", "cyan", color, bold=True)
    return f"{label_text} {arrow} "


def _wrap_reply(reply: str, width: int | None = None) -> list[str]:
    """Wrap paragraphs while preserving blank lines, bullets and code indentation."""
    width = width or shutil.get_terminal_size((100, 24)).columns
    width = max(40, width - 4)  # reserve space for the left quote bar
    output: list[str] = []
    in_fence = False
    for raw in str(reply).replace("\r\n", "\n").split("\n"):
        stripped = raw.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            output.append(raw)
            continue
        if not stripped:
            output.append("")
            continue
        indent = raw[:len(raw) - len(raw.lstrip())]
        if in_fence:
            output.extend(textwrap.wrap(raw, width=width, subsequent_indent=indent + "    ",
                                        replace_whitespace=False, drop_whitespace=False) or [raw])
            continue
        prefix = ""
        content = raw.lstrip()
        for marker in ("- ", "* ", "• "):
            if content.startswith(marker):
                prefix, content = marker, content[len(marker):]
                break
        numbered = __import__("re").match(r"(\d+[.)]\s+)(.*)", content)
        if numbered:
            prefix, content = numbered.group(1), numbered.group(2)
        first_indent = indent + prefix
        subsequent = indent + " " * len(prefix)
        output.extend(textwrap.wrap(
            content, width=max(20, width - len(first_indent)),
            initial_indent=first_indent, subsequent_indent=subsequent,
            break_long_words=False, break_on_hyphens=False,
        ) or [raw])
    return output


def _terminal_markdown(reply: str, enabled: bool) -> str:
    """Render common Markdown constructs without requiring a terminal UI dependency."""
    output: list[str] = []
    in_code = False
    for raw in str(reply).replace("\r\n", "\n").split("\n"):
        line = raw.rstrip()
        if line.strip().startswith("```"):
            in_code = not in_code
            if line.strip() == "```":
                output.append(_paint("  ── code ──", "dim", enabled))
            continue
        if in_code:
            output.append(_paint("  " + line, "blue", enabled))
            continue
        if re.match(r"^\s*\|?\s*:?-{3,}", line):
            continue  # Markdown table separator
        if "|" in line and line.strip().startswith("|"):
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            output.append("  " + "  │  ".join(cells))
            continue
        heading = re.match(r"^(#{1,6})\s+(.*)$", line)
        if heading:
            output.append(_paint(heading.group(2), "cyan", enabled, bold=True))
            continue
        line = re.sub(r"`([^`]+)`", lambda m: _paint(m.group(1), "yellow", enabled), line)
        line = re.sub(r"\*\*(.+?)\*\*", lambda m: _paint(m.group(1), "bold", enabled, bold=True), line)
        line = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"\1", line)
        output.append(line)
    return "\n".join(output)


def print_agent_reply(agent: str, reply: str, *, model: str | None = None, stream=None) -> None:
    """Render a readable, boxed assistant response with a stable agent label."""
    stream = stream or sys.stdout
    color = _color_enabled(stream)
    width = max(48, min(120, shutil.get_terminal_size((100, 24)).columns))
    label = (agent or "hub").replace("_", "-").upper()
    title = f" AGENT · {label} "
    if model:
        title += f"· {model} "
    rule = "─" * max(4, width - len(title) - 2)
    print(_paint(f"╭─{title}{rule}", "green", color, bold=True), file=stream)
    for line in _wrap_reply(_terminal_markdown(reply, color), width):
        print(_paint("│", "green", color) + (f" {line}" if line else ""), file=stream)
    print(_paint("╰" + "─" * (width - 1), "green", color), file=stream)

def parse_route(text: str, names: list[str]) -> tuple[str | None, str]:
    """'/qa hàm nào train?' -> ('qa', 'hàm nào train?'). Không có prefix agent hợp lệ -> (None, text)."""
    if not text.startswith('/'):
        return (None, text)
    head, _, rest = text[1:].partition(' ')
    if head.lower() in names:
        return (head.lower(), rest.strip())
    return (None, text)


PASTE_GAP = 0.08          # seconds: lines arriving faster than this after Enter were pasted together


def _more_pending(timeout: float = PASTE_GAP) -> bool:
    """More pasted lines are already waiting in the console (an interactive terminal only)."""
    try:
        if not sys.stdin.isatty():
            return False
        if os.name == "nt":
            import msvcrt
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                if msvcrt.kbhit():
                    return True
                time.sleep(0.01)
            return False
        import select
        return bool(select.select([sys.stdin], [], [], timeout)[0])
    except (OSError, ValueError, ImportError):
        return False


def read_message(prompt: str, more=_more_pending, read=input, max_lines: int = 500) -> str:
    """One message, even when several lines were pasted at once: the terminal hands them over one line
    per input() call, which used to make every pasted line its own turn (and its own Gemini request)."""
    lines = [read(prompt)]
    while len(lines) < max_lines and more():
        lines.append(read(""))
    if len(lines) > 1:
        print(_paint(f"(đã gộp {len(lines)} dòng dán vào một tin nhắn)", "dim", _color_enabled()))
    return "\n".join(lines)


def _chat_input(_prompt: str = "") -> str:
    if _prompt:
        print(_paint(_prompt, "yellow", _color_enabled()))
    return input(input_prompt("Lựa chọn" if _prompt else "Bạn"))


def _turn(app, text: str, config: dict, ask, say, forced: str | None, project: str | None = None) -> tuple[str, str | None]:
    """One agent turn, answering its questions with ``ask``."""
    payload = {'messages': [HumanMessage(text)], 'forced': forced, **({'active_project_root': project} if project else {})}
    result = invoke_with_progress(app, payload, config)
    while '__interrupt__' in result:
        say(result['__interrupt__'][0].value)
        result = invoke_with_progress(app, Command(resume=ask('')), config)
    last = result['messages'][-1]
    return act.with_paths(last), result.get('handoff') or result.get('next') or getattr(last, 'name', None)


def run_turn(app, text: str, config: dict, ask=input, say=print, forced: str | None=None) -> str:
    return _turn(app, text, config, ask, say, forced)[0]


def help_text() -> str:
    lines = ['Chọn agent thẳng (không tốn request điều phối):']
    for a in AGENTS:
        lines.append(f"  /{a.name} <nội dung>   {a.description.split(':')[0]}")
    lines += ['Không có prefix -> Python định tuyến theo từ khoá; chỉ câu mơ hồ mới tốn 1 request LLM điều phối.',
              '/research deep <câu hỏi> -> research sâu: thêm vòng tìm, trang đọc và bước đọc-ghi chú (≤6 request).',
              'Câu có link https://… -> tóm tắt/trả lời theo trang đó (1 request).',
              '/doc <đường dẫn> | <câu hỏi> -> hỏi file PDF/DOCX/TXT/MD/code hoặc ảnh (1 request; bỏ câu hỏi để tóm tắt).',
              'Ảnh: kéo file ảnh vào terminal, hoặc Win+Shift+S rồi /paste [câu hỏi] (1 request). '
              'Kèm /code, /qa... (vd /paste /code sửa lỗi này) để agent dùng nội dung ảnh (+1 request).',
              '/review [đường dẫn] -> review thay đổi chưa commit của project (1 request) · /review pr <số> [gửi] -> review PR GitHub qua gh, gửi để đăng góp ý lên PR · /code sửa theo review -> sửa theo góp ý.',
              '/git [diff | branch <tên> | commit ["msg"] | commit push | push | pr | merge [nhánh]] -> git của project, mọi lệnh ghi đều hỏi trước (commit/PR không có message: 1 request).',
              '/code plan <yêu cầu> -> việc lớn: lập kế hoạch nhiều bước (1 request), duyệt một lần, làm từng bước trên nhánh hub/… · /code tiếp · /code plan [huỷ | bỏ qua].',
              '/run [test | build | install | <lệnh>] -> chạy lệnh trong project và xem output (0 request); cài đặt/lệnh lạ hỏi trước, shell/xoá file bị chặn.',
              '/browse <url> [mobile] [bấm "nút"] [| câu hỏi] -> mở trang/web app localhost: lỗi console, request hỏng, ảnh chụp (0 request; có câu hỏi: 1).',
              '/web <việc cần làm trên web> -> bấm nút, chọn mục, điền form giúp bạn; hỏi trước khi gửi, không nhập mật khẩu hay vượt CAPTCHA '
              '(mỗi lượt đọc trang: 1 request) · /web lưu <tên> · /web chạy <tên>.',
              '/data <file csv/xlsx/json> [| câu hỏi] -> tổng quan cột, tổng/TB/đếm theo nhóm, top, biểu đồ SVG (thường 0 request; câu có điều kiện: 1 request, Gemini chỉ thấy tên cột).',
              '/undo · /undo list · /undo <id> · /undo yes <id> -> xem/hoàn tác lần sửa code của /code (0 request).',
              '/doctor [ping] -> kiểm tra cài đặt; ping gọi thử Gemini 1 request (không in giá trị key).',
              '/allow [thư mục | bỏ <số>] -> xem/cho phép/bỏ thư mục agent được làm việc (thư mục mới cũng được hỏi khi bạn nhắc tới).',
              '/schedule <khi nào> <lệnh> -> lịch bằng lời: "mỗi thứ 2 lúc 8h /research tin AI", "mỗi 2 tiếng /run test" · list · del <id>. '
              'Chạy khi bot Telegram hoặc khung chat VS Code đang mở; kết quả gửi về cả hai.',
              '/model [agent] [số | tên | reset] -> đổi model ngay (vd /model groq:llama-3.3-70b-versatile, /model code gemini-2.5-flash).',
              '/compress [ai] [giữ N] -> nén các lượt cũ của hội thoại dài thành 1 bản tóm tắt (0 request; ai: 1 request).',
              '/open <trang | link> -> mở trang trên máy này (0 request). '
              'Nói tự nhiên cũng được: "mở youtube hoạt hình cho bé", "mở gmail".',
              'Ctrl+C khi agent đang chạy -> dừng lượt đó, không thoát chương trình.',
              *['/' + line[1:].replace(' — ', ' -> ', 1) for line in quick.help_lines() if not line.startswith('/stop')],
              'Lệnh: /open · /youtube · /compress · /model · /models · /usage · /privacy · /allow · /doctor · /agents · /skills · /tools · /tool <name> <JSON> · /history · '
              '/recall <từ khoá> · /memory · /remember · /review · /undo · /doc · /schedule · /reset · /help · exit']
    return '\n'.join(lines)


def models_report() -> str:
    from .providers import missing_key
    from .model_router import pool_for
    pool = pool_for(None)
    nxt = TRACKER.next_model(pool)
    lines = ['Model pool (ưu tiên từ trên xuống, ▶ = model sẽ được gọi tiếp theo):']
    for m in pool:
        left = TRACKER.cooldown_left(m)
        status = f'   ✗ đang nghỉ, còn ~{left // 60 + 1} phút' if left else ''
        if need := missing_key(m):
            status = f'   ✗ bỏ qua: thiếu {need}'
        lines.append(f"  {'▶' if m == nxt and not need else ' '} {m:<28}{TRACKER.calls.get(m, 0):>4} request{status}")
    lines.append('(Số request tính từ lúc mở chương trình; nhà cung cấp không trả quota còn lại.)')
    return '\n'.join(lines)


def _print_turn_notes():
    color = _color_enabled()
    summary = TRACKER.turn_summary()
    if summary:
        print(_paint(f"  {summary}", "dim", color))
    for ev in TRACKER.turn_events:
        print(_paint(f"  ⚠ {ev}", "yellow", color))
    if TRACKER.route_models:
        print(_paint(
            f"  ↳ Điều phối: {' → '.join(TRACKER.route_models)} (gõ /qa hoặc /context để bỏ bước này)",
            "dim", color,
        ))


def _current_project(app, config: dict) -> str | None:
    """The chosen project of this session, else the one the graph worked on last (None before any)."""
    if chosen := projects.project_of(MemoryStore(), config["configurable"]["thread_id"]):
        return chosen
    try:
        return app.get_state(config).values.get("active_project_root")
    except Exception:
        swallowed()
        return None


def _restore_messages(store: MemoryStore, thread_id: str):
    messages = []
    for item in store.load_history(thread_id):
        if item["role"] == "user":
            messages.append(HumanMessage(content=item["content"]))
        else:
            messages.append(AIMessage(content=item["content"], name=item.get("agent")))
    return messages


def _current_thread_file(store: MemoryStore):
    return store.directory / "current_thread.txt"


def _new_thread_id(store: MemoryStore):
    import uuid
    thread_id = f"cli-{uuid.uuid4().hex[:12]}"
    _current_thread_file(store).write_text(thread_id, encoding="utf-8")
    return thread_id


def _desk(store: MemoryStore) -> projects.Desk:
    file = _current_thread_file(store)
    return projects.Desk("cli", store, lambda: file.read_text(encoding="utf-8").strip(), lambda thread: file.write_text(thread, encoding="utf-8"))


def _resume_pending_at_start(app, config: dict, store: MemoryStore, thread_id: str) -> None:
    """A question asked before the last exit (patch approval, project choice) can be answered now."""
    question = pending_interrupt(app, config)
    if not question:
        return
    color = _color_enabled()
    print(_paint("CÓ YÊU CẦU ĐANG CHỜ TỪ LẦN TRƯỚC", "yellow", color, bold=True))
    print(question)
    try:
        answer = input(input_prompt("Trả lời (Enter để bỏ qua)")).strip()
    except (EOFError, KeyboardInterrupt):
        return
    if not answer:
        print(_paint("Đã bỏ qua: yêu cầu này sẽ bị bỏ khi bạn gửi câu mới.", "dim", color))
        return
    TRACKER.begin_turn()
    try:
        result = invoke_with_progress(app, Command(resume=answer), config)
        while "__interrupt__" in result:
            print(_paint("\nCẦN BẠN CHỌN", "yellow", color, bold=True))
            print(str(result["__interrupt__"][0].value))
            result = invoke_with_progress(app, Command(resume=input(input_prompt("Lựa chọn"))), config)
    except cancel.Stopped:
        drop_pending(app, config)
        print(cancel.stopped_text())
        return
    except Exception as exc:
        _print_turn_notes()
        print(_paint(f"\nLỖI · {type(exc).__name__}: {exc}", "red", color, bold=True))
        return
    _print_turn_notes()
    last = result["messages"][-1]
    agent = result.get("handoff") or result.get("next") or getattr(last, "name", None)
    print_agent_reply(agent or "hub", last.content, model=" → ".join(TRACKER.turn_models) or None)
    store.save_turn(thread_id, f"(trả lời yêu cầu đang chờ) {answer}", last.content, agent)
    record_turn(answer, agent, "cli")
    compact_thread(app.checkpointer, thread_id)


def _quick_turn(found, text: str, ctx: quick.Context) -> bool:
    """Run a quick command, or a plain sentence one of them understands; False = not for them."""
    if found is None:
        reply = quick.natural(text, ctx)
        if not reply:
            return False
    else:
        command, arg = found
        if command.uses_llm(arg):
            TRACKER.begin_turn()
        try:
            reply = call_with_progress(command.run, arg, ctx)
        except cancel.Stopped:
            print(cancel.stopped_text())
            return True
        except Exception as exc:
            print(_paint(f"\nLỖI · /{command.name}: {type(exc).__name__}: {exc}", "red", _color_enabled(), bold=True))
            return True
        if command.uses_llm(arg):
            _print_turn_notes()
            ctx.store.save_turn(ctx.thread, text, str(reply), command.name)
            record_turn(text, command.name, "cli", source="command")
    print(_terminal_markdown(str(reply), _color_enabled()))
    for path in getattr(reply, "files", []):
        if str(path) not in reply:
            print(f"  📎 {path}")
    return True


def offer_memory(body: str, store: MemoryStore, root: str | None, ask=input, say=print) -> None:
    """Agent proposes, user decides: one sentence of the message worth keeping, saved only on 'c'."""
    from .memory.suggest import decide, offer, offer_text
    try:
        item = offer(body, store, root)
    except Exception:            # a suggestion must never break the chat
        swallowed()
        return
    if item is None:
        return
    say(_paint(offer_text(item), "dim", _color_enabled()))
    try:
        answer = ask("Lưu? (c = lưu / Enter = bỏ qua) ").strip().lower()
    except EOFError:
        answer = ""
    say(decide(item["id"], answer in {"c", "co", "có", "y", "yes", "luu", "lưu"}, store))


class Repl:
    """The conversation in the terminal: the thread that is open, and what one line of the user does."""

    def __init__(self, app, store: MemoryStore):
        self.app, self.store, self.names = app, store, [a.name for a in AGENTS]
        thread_file = _current_thread_file(store)
        thread = thread_file.read_text(encoding="utf-8").strip() if thread_file.exists() else ""
        self.open_thread(thread or _new_thread_id(store))
        self.commands = {
            "/help": self.show_help, "/agents": self.show_help, "/skills": self.show_skills, "/tools": self.show_tools,
            "/tool": self.run_tool, "/remember": self.remember, "/doctor": self.doctor, "/review": self.ask_directly,
            "/doc": self.ask_directly, "/reset": self.reset, "/history": self.show_history, "/pin": self.pin,
        }

    def open_thread(self, thread_id: str) -> None:
        self.thread_id, self.config = thread_id, {"configurable": {"thread_id": thread_id}}
        # With the durable checkpointer the thread is still there: replaying SQLite history would duplicate it.
        self.restore_pending = not has_state(self.app, self.config)

    def root(self) -> str | None:
        return _current_project(self.app, self.config) or self.store.get_active_project(self.thread_id)

    def welcome(self) -> None:
        print("Agent Hub · /help để xem lệnh · exit để thoát")
        print(_paint("─" * min(72, shutil.get_terminal_size((100, 24)).columns), "dim", _color_enabled()))
        remembered = self.root()
        if remembered and Path(remembered).is_dir():
            print(_paint(f"📂 Dự án đang chọn: {remembered}  (/project để đổi · /reset để bắt đầu lại)",
                         "dim", _color_enabled()))
        elif projects._is_project_dir(Path.cwd()):
            print(_paint(f"Thư mục này là dự án {projects.label(Path.cwd())}: gõ /project . để làm việc với nó", "dim", _color_enabled()))
        _resume_pending_at_start(self.app, self.config, self.store, self.thread_id)

    def run(self) -> None:
        self.welcome()
        while True:
            try:
                text = read_message(input_prompt()).strip()
            except (EOFError, KeyboardInterrupt):
                break
            if text.lower() in {"exit", "quit"}:
                break
            text = self.read_images(text) if text else ""
            if text:
                self.handle(text)

    def read_images(self, text: str) -> str:
        """The message with what its pictures say; "" when it is answered already."""
        try:
            text, image_paths = take_images(text, self.names)
            if not image_paths:
                return text
            print(_paint(f"  🖼 {', '.join(p.name for p in image_paths)} · {PRIVACY_NOTE}", "dim", _color_enabled()))
            TRACKER.begin_turn()
            answer, routed = image_turn(text, image_paths, self.names)
            if answer is None:
                print(_paint("  ↳ Đã đọc nội dung ảnh, chuyển cho agent", "dim", _color_enabled()))
                return routed
            _print_turn_notes()
            print_agent_reply("vision", answer, model=" → ".join(TRACKER.turn_models) or None)
            self.store.save_turn(self.thread_id, f"[ảnh {', '.join(p.name for p in image_paths)}] {text}", answer, "vision")
            record_turn(text, "vision", "cli", source="command")
        except cancel.Stopped:
            print(cancel.stopped_text())
        except ImageError as exc:
            print(_paint(f"Ảnh: {exc}", "yellow", _color_enabled()))
        except Exception as exc:
            _print_turn_notes()
            print(_paint(f"\nLỖI · đọc ảnh: {type(exc).__name__}: {exc}", "red", _color_enabled(), bold=True))
        return ""

    def handle(self, text: str) -> None:
        cmd = text.split()[0].lower()
        arg = text[len(cmd):].strip()
        if cmd in self.commands:
            self.commands[cmd](cmd, arg)
        elif (reply := self.short_command(cmd, arg)) is not None:
            print(reply)
        elif not self.by_code(text):
            self.ask_agents(text, cmd)

    # ---- commands ----------------------------------------------------------------------------
    def short_command(self, cmd: str, arg: str) -> str | None:
        """Commands whose answer is one text."""
        if cmd == "/models":
            return models_report()
        if cmd == "/usage":
            return usage_report(arg)
        if cmd == "/privacy":
            return privacy_report()
        if cmd == "/allow":
            from .workspace import allow_command
            return allow_command(arg)
        if cmd == "/hint":
            from .agents.code.hints import add_hint
            return add_hint(arg)
        if cmd == "/recall":
            return recall_report(self.store, arg)
        if cmd == "/memory":
            from .memory.about import memory_command
            return memory_command(arg, quick.Context("cli", store=self.store))
        if cmd == "/open":
            from .opener import open_command
            return _text_or_stopped(open_command, arg)
        if cmd == "/compress":
            from .compress import compress_thread
            TRACKER.begin_turn()
            return _text_or_stopped(compress_thread, self.app, self.config, arg)
        if cmd == "/model":
            from .model_choice import model_command
            return model_command(arg)
        if cmd == "/schedule":
            from .schedules import schedule_reply
            return schedule_reply(arg)
        if cmd == "/undo":
            return undo_command(arg, self.root())
        return None

    def show_help(self, cmd: str, arg: str) -> None:
        print(help_text() if cmd == "/agents" or menu.wants_all(arg) else menu.short_help() + " · exit để thoát")
        if cmd == "/agents":
            for agent in AGENTS:
                print(f"  {agent.name}: {agent.description}")

    def pin(self, _cmd: str, arg: str) -> None:             # asks for the digits here: not under the progress line
        from .guard import pin_command
        print(pin_command(arg, quick.Context("cli")))

    def show_skills(self, _cmd: str, _arg: str) -> None:
        skills = SkillRegistry().load_all()
        print("Skills:" if skills else "Chưa có skill. Tạo skills/<tên>/SKILL.md hoặc ~/.agent-hub/skills/<tên>/SKILL.md")
        for skill in skills:
            print(f"  {skill.name}: {skill.description}")

    def show_tools(self, _cmd: str, _arg: str) -> None:
        for tool in register_builtin_tools().list():
            print(f"  {tool.name} [{tool.source}]{' [confirmation required]' if tool.requires_confirmation else ''}: {tool.description}")

    def run_tool(self, _cmd: str, arg: str) -> None:
        import json
        name, _, rest = arg.partition(" ")
        if not name:
            print("Cách dùng: /tool <name> <JSON arguments>")
            return
        try:
            arguments = json.loads(rest) if rest else {}
            tool = register_builtin_tools().get(name)
            confirmed = False
            if tool.requires_confirmation:
                confirmed = input(f"Tool '{name}' yêu cầu xác nhận. Thực thi? [y/N] ").strip().lower() == "y"
                if not confirmed:
                    print("Đã hủy tool call.")
                    return
            print(register_builtin_tools().execute(name, confirmed=confirmed, **arguments))
        except Exception as exc:
            print(f"Tool error: {type(exc).__name__}: {exc}")

    def show_history(self, _cmd: str, _arg: str) -> None:
        for item in self.store.load_history(self.thread_id, limit=20):
            print(f"{item['role']}: {item['content'][:300]}")

    def remember(self, _cmd: str, note: str) -> None:
        if not note:
            print("Cách dùng: /remember <ghi chú> — lưu vào .hub/project_memory.md của project đang làm việc.")
            return
        root = self.root()
        if not root or not Path(root).is_dir():
            print("Chưa có project đang làm việc. Hỏi /qa hoặc /code một câu trước rồi dùng lại /remember.")
            return
        print(f"Đã lưu vào {MemoryStore.append_project_memory(root, note)}")

    def doctor(self, _cmd: str, arg: str) -> None:
        if "ping" not in arg.lower().split():
            print(run_doctor())
            return
        TRACKER.begin_turn()
        report = _text_or_stopped(run_doctor, ping=True)
        _print_turn_notes()
        print(report)

    def ask_directly(self, cmd: str, arg: str) -> None:
        """/review and /doc: one agent function, outside the graph."""
        if cmd == "/doc":
            doc_path, question = parse_doc_args(arg)
            if not doc_path:
                print(DOC_USAGE)
                return
            agent, asked = "docs", f"[tài liệu {Path(doc_path).name}] {question or 'tóm tắt'}"
            work = lambda: ask_file(doc_path, question)  # noqa: E731
        else:
            root = self.root()
            agent, asked = "review", f"{cmd} {arg}".strip()
            work = lambda: run_review(arg, root)  # noqa: E731
        TRACKER.begin_turn()
        try:
            reply = call_with_progress(work)
        except cancel.Stopped:
            print(cancel.stopped_text())
            return
        except Exception as exc:
            self.failed(f"{type(exc).__name__}: {exc}")
            return
        _print_turn_notes()
        print_agent_reply(agent, reply, model=" → ".join(TRACKER.turn_models) or None)
        self.store.save_turn(self.thread_id, asked, reply, agent)
        record_turn(asked, agent, "cli", source="command")

    def reset(self, _cmd: str, _arg: str) -> None:
        desk = _desk(self.store)
        project = desk.project or ""
        self.store.keep_session(self.thread_id, desk.owner, project)
        delete_thread(self.app.checkpointer, self.thread_id)       # readable history stays in MemoryStore
        self.open_thread(_new_thread_id(self.store))
        desk.open(self.thread_id, project)
        self.restore_pending = True
        print("Đã bắt đầu thread mới. Lịch sử cũ vẫn được lưu trong SQLite.")

    # ---- a message -----------------------------------------------------------------------------
    def context(self) -> quick.Context:
        return quick.Context("cli", project=self.root(), store=self.store, thread=self.thread_id,
                             extra={"desk": _desk(self.store), "bound": projects.project_of(self.store, self.thread_id)})

    def by_code(self, text: str) -> bool:
        """"mở youtube …", "nhắc tôi …": done by code, usually 0 requests."""
        ctx, found = self.context(), quick.find(text)
        if not found and (text.startswith("/") or pending_interrupt(self.app, self.config) is not None):
            return False
        if not _quick_turn(found or quick.find(quick.as_command(text, ctx) or ""), text, ctx):
            return False
        if (opened := ctx.extra["desk"].current()) != self.thread_id:          # /project, /new, /sessions
            self.open_thread(opened)
            _resume_pending_at_start(self.app, self.config, self.store, self.thread_id)
        return True

    def ask_agents(self, text: str, cmd: str) -> None:
        forced, body = parse_route(text, self.names)
        if text.startswith("/") and forced is None:
            print(f'Không có lệnh/agent "{cmd}". Gõ /help.')
            return
        if forced and not body:
            from .registry import default_request
            body = default_request(forced)
        if forced and not body:
            print(f"Thêm nội dung sau /{forced}. Ví dụ: /{forced} ...")
            return
        TRACKER.begin_turn()
        ctx = self.context()
        try:
            with act.acting(ctx):
                if self.restore_pending and not has_state(self.app, self.config):      # a first turn that failed has put the history there
                    reply, agent = self.first_turn(body, forced)
                else:
                    reply, agent = _turn(self.app, body, self.config, _chat_input, print, forced, ctx.extra["bound"])
        except cancel.Stopped:
            drop_pending(self.app, self.config)
            _print_turn_notes()
            print(cancel.stopped_text())
            return
        except RuntimeError as exc:
            self.failed(str(exc))
            print(_paint("Gõ /models để xem trạng thái model.", "dim", _color_enabled()))
            return
        except Exception as exc:
            self.failed(f"{type(exc).__name__}: {exc}")
            return
        _print_turn_notes()
        print_agent_reply(forced or agent or "hub", reply, model=" → ".join(TRACKER.turn_models) or None)
        self.store.save_turn(self.thread_id, body, reply, agent or forced)
        record_turn(body, agent or forced, "cli")
        learn.note_turn(ctx, body, reply)
        if project_root := _current_project(self.app, self.config):
            self.store.set_active_project(self.thread_id, project_root)
        compact_thread(self.app.checkpointer, self.thread_id)
        offer_memory(body, self.store, project_root or self.store.get_active_project(self.thread_id))

    def first_turn(self, body: str, forced: str | None) -> tuple[str, str | None]:
        """The thread has no checkpoint: it starts with the history kept in SQLite."""
        seed = {"messages": _restore_messages(self.store, self.thread_id) + [HumanMessage(body)], "forced": forced}
        saved_root = self.store.get_active_project(self.thread_id)
        if saved_root and Path(saved_root).is_dir():
            seed["active_project_root"] = saved_root
        result = invoke_with_progress(self.app, seed, self.config)
        while "__interrupt__" in result:
            print(_paint("\nCẦN BẠN CHỌN", "yellow", _color_enabled(), bold=True))
            print(str(result["__interrupt__"][0].value))
            answer = input(input_prompt("Lựa chọn"))
            result = invoke_with_progress(self.app, Command(resume=answer), self.config)
        self.restore_pending = False
        last = result["messages"][-1]
        return act.with_paths(last), result.get("handoff") or result.get("next") or getattr(last, "name", None)

    def failed(self, why: str) -> None:
        _print_turn_notes()
        print(_paint(f"\nLỖI · {why}", "red", _color_enabled(), bold=True))


def main():
    if sys.argv[1:2] == ["update"]:       # `hub update [--check]`: no hub, no LLM, just git/pip/npm
        from .updater import main as update_main
        raise SystemExit(update_main(sys.argv[2:]))
    if sys.argv[1:2] == ["web"]:          # `hub web`: the chat window (Agent Hub.bat)
        from .interfaces.web.launch import main as web_main
        raise SystemExit(web_main(sys.argv[2:]))
    if sys.argv[1:2] == ["telegram"]:     # `hub telegram start|stop|status|autostart on|off`: the bot in the background
        from .interfaces.telegram.service import main as telegram_main
        raise SystemExit(telegram_main(sys.argv[2:]))
    if sys.argv[1:2] == ["pin"]:          # `hub pin set|off|unlock|lock`: the PIN of the Telegram bot
        from .guard import main as pin_main
        raise SystemExit(pin_main(sys.argv[2:]))
    app = build_hub()
    registry = register_builtin_tools()
    if has_mcp_servers():
        import asyncio
        try:
            asyncio.run(load_mcp_tools(registry))
        except Exception as exc:
            print(f"MCP warning: {type(exc).__name__}: {exc}")
    Repl(app, MemoryStore()).run()


if __name__ == "__main__":
    main()
