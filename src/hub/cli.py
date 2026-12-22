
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
from . import act, cancel, projects, quick
from .checkpoint import compact_thread, delete_thread, drop_pending, has_state, pending_interrupt
from .config import MODEL_POOL
from .doctor import run_doctor
from .documents import ask_file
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
    return (act.with_paths(last), result.get('next') or getattr(last, 'name', None))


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
    nxt = TRACKER.next_model(MODEL_POOL)
    lines = ['Model pool (ưu tiên từ trên xuống, ▶ = model sẽ được gọi tiếp theo):']
    for m in MODEL_POOL:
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
        return
    if item is None:
        return
    say(_paint(offer_text(item), "dim", _color_enabled()))
    try:
        answer = ask("Lưu? (c = lưu / Enter = bỏ qua) ").strip().lower()
    except EOFError:
        answer = ""
    say(decide(item["id"], answer in {"c", "co", "có", "y", "yes", "luu", "lưu"}, store))


def main():
    if sys.argv[1:2] == ["update"]:       # `hub update [--check]`: no hub, no LLM, just git/pip/npm
        from .updater import main as update_main
        raise SystemExit(update_main(sys.argv[2:]))
    if sys.argv[1:2] == ["telegram"]:     # `hub telegram start|stop|status|autostart on|off`: the bot in the background
        from .interfaces.telegram.service import main as telegram_main
        raise SystemExit(telegram_main(sys.argv[2:]))
    if sys.argv[1:2] == ["pin"]:          # `hub pin set|off|unlock|lock`: the PIN of the Telegram bot
        from .guard import main as pin_main
        raise SystemExit(pin_main(sys.argv[2:]))
    app = build_hub()
    names = [a.name for a in AGENTS]
    store = MemoryStore()
    registry = register_builtin_tools()
    if has_mcp_servers():
        import asyncio
        try:
            asyncio.run(load_mcp_tools(registry))
        except Exception as exc:
            print(f"MCP warning: {type(exc).__name__}: {exc}")
    thread_file = _current_thread_file(store)
    thread_id = thread_file.read_text(encoding="utf-8").strip() if thread_file.exists() else ""
    if not thread_id:
        thread_id = _new_thread_id(store)
    config = {"configurable": {"thread_id": thread_id}}
    # With the durable checkpointer the thread is still there: replaying SQLite history would duplicate it.
    restore_pending = not has_state(app, config)
    print("Agent Hub · /help để xem lệnh · exit để thoát")
    print(_paint("─" * min(72, shutil.get_terminal_size((100, 24)).columns), "dim", _color_enabled()))
    remembered = _current_project(app, config) or store.get_active_project(thread_id)
    if remembered and Path(remembered).is_dir():
        print(_paint(f"📂 Dự án đang chọn: {remembered}  (/project để đổi · /reset để bắt đầu lại)",
                     "dim", _color_enabled()))
    elif projects._is_project_dir(Path.cwd()):
        print(_paint(f"Thư mục này là dự án {projects.label(Path.cwd())}: gõ /project . để làm việc với nó", "dim", _color_enabled()))
    _resume_pending_at_start(app, config, store, thread_id)
    while True:
        try:
            text = read_message(input_prompt()).strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not text:
            continue
        if text.lower() in {"exit", "quit"}:
            break
        try:
            text, image_paths = take_images(text, names)
            if image_paths:
                print(_paint(f"  🖼 {', '.join(p.name for p in image_paths)} · {PRIVACY_NOTE}", "dim", _color_enabled()))
                TRACKER.begin_turn()
                answer, routed = image_turn(text, image_paths, names)
                if answer is not None:
                    _print_turn_notes()
                    print_agent_reply("vision", answer, model=" → ".join(TRACKER.turn_models) or None)
                    store.save_turn(thread_id, f"[ảnh {', '.join(p.name for p in image_paths)}] {text}", answer, "vision")
                    record_turn(text, "vision", "cli", source="command")
                    continue
                print(_paint("  ↳ Đã đọc nội dung ảnh, chuyển cho agent", "dim", _color_enabled()))
                text = routed
        except cancel.Stopped:
            print(cancel.stopped_text())
            continue
        except ImageError as exc:
            print(_paint(f"Ảnh: {exc}", "yellow", _color_enabled()))
            continue
        except Exception as exc:
            _print_turn_notes()
            print(_paint(f"\nLỖI · đọc ảnh: {type(exc).__name__}: {exc}", "red", _color_enabled(), bold=True))
            continue
        if not text:
            continue
        cmd = text.split()[0].lower()
        if cmd in {"/help", "/agents"}:
            print(help_text())
            if cmd == "/agents":
                for agent in AGENTS:
                    print(f"  {agent.name}: {agent.description}")
            continue
        if cmd == "/models":
            print(models_report())
            continue
        if cmd == "/usage":
            print(usage_report(text[len(cmd):].strip()))
            continue
        if cmd == "/privacy":
            print(privacy_report())
            continue
        if cmd == "/allow":
            from .workspace import allow_command
            print(allow_command(text[len(cmd):].strip()))
            continue
        if cmd == "/pin":                         # asks for the digits here: not under the progress line
            from .guard import pin_command
            print(pin_command(text[len(cmd):].strip(), quick.Context("cli")))
            continue
        if cmd == "/hint":
            from .agents.code.hints import add_hint
            print(add_hint(text[len(cmd):].strip()))
            continue
        if cmd == "/skills":
            skills = SkillRegistry().load_all()
            print("Skills:" if skills else "Chưa có skill. Tạo skills/<tên>/SKILL.md hoặc ~/.agent-hub/skills/<tên>/SKILL.md")
            for skill in skills:
                print(f"  {skill.name}: {skill.description}")
            continue
        if cmd == "/tools":
            for tool in register_builtin_tools().list():
                print(f"  {tool.name} [{tool.source}]{' [confirmation required]' if tool.requires_confirmation else ''}: {tool.description}")
            continue
        if cmd == "/tool":
            import json
            parts = text.split(" ", 2)
            if len(parts) < 2:
                print("Cách dùng: /tool <name> <JSON arguments>")
                continue
            tool_name = parts[1]
            try:
                arguments = json.loads(parts[2]) if len(parts) > 2 else {}
                tool = register_builtin_tools().get(tool_name)
                confirmed = False
                if tool.requires_confirmation:
                    confirmed = input(f"Tool '{tool_name}' yêu cầu xác nhận. Thực thi? [y/N] ").strip().lower() == "y"
                    if not confirmed:
                        print("Đã hủy tool call.")
                        continue
                result = register_builtin_tools().execute(tool_name, confirmed=confirmed, **arguments)
                print(result)
            except Exception as exc:
                print(f"Tool error: {type(exc).__name__}: {exc}")
            continue
        if cmd == "/history":
            for item in store.load_history(thread_id, limit=20):
                print(f"{item['role']}: {item['content'][:300]}")
            continue
        if cmd == "/recall":
            print(recall_report(store, text[len("/recall"):]))
            continue
        if cmd == "/memory":
            if text.lower().startswith("/memory add "):
                note = text[len("/memory add "):].strip()
                store.append_user_memory(note)
                print("Đã lưu ghi chú vào user memory (mọi project).")
            else:
                print(store.read_user_memory() or "User memory đang trống. Dùng /memory add <ghi chú> để lưu thủ công.")
            continue
        if cmd == "/open":
            from .opener import open_command
            arg = text[len(cmd):].strip()
            print(_text_or_stopped(open_command, arg))
            continue
        if cmd == "/compress":
            from .compress import compress_thread
            TRACKER.begin_turn()
            print(_text_or_stopped(compress_thread, app, config, text[len("/compress"):].strip()))
            continue
        if cmd == "/model":
            from .model_choice import model_command
            print(model_command(text[len("/model"):].strip()))
            continue
        if cmd == "/schedule":
            from .schedules import schedule_reply
            print(schedule_reply(text[len("/schedule"):].strip()))
            continue
        if cmd == "/remember":
            note = text[len("/remember"):].strip()
            if not note:
                print("Cách dùng: /remember <ghi chú> — lưu vào .hub/project_memory.md của project đang làm việc.")
                continue
            root = _current_project(app, config) or store.get_active_project(thread_id)
            if not root or not Path(root).is_dir():
                print("Chưa có project đang làm việc. Hỏi /qa hoặc /code một câu trước rồi dùng lại /remember.")
                continue
            path = MemoryStore.append_project_memory(root, note)
            print(f"Đã lưu vào {path}")
            continue
        if cmd == "/undo":
            root = _current_project(app, config) or store.get_active_project(thread_id)
            print(undo_command(text[len("/undo"):].strip(), root))
            continue
        if cmd == "/doctor":
            if "ping" in text.lower().split()[1:]:
                TRACKER.begin_turn()
                report_text = _text_or_stopped(run_doctor, ping=True)
                _print_turn_notes()
            else:
                report_text = run_doctor()
            print(report_text)
            continue
        if cmd in {"/review", "/doc"}:
            arg = text[len(cmd):].strip()
            if cmd == "/doc":
                doc_path, question = parse_doc_args(arg)
                if not doc_path:
                    print(DOC_USAGE)
                    continue
                agent, asked = "docs", f"[tài liệu {Path(doc_path).name}] {question or 'tóm tắt'}"
                work = lambda: ask_file(doc_path, question)  # noqa: E731
            else:
                root = _current_project(app, config) or store.get_active_project(thread_id)
                agent, asked = "review", text
                work = lambda: run_review(arg, root)  # noqa: E731
            TRACKER.begin_turn()
            try:
                reply = call_with_progress(work)
            except cancel.Stopped:
                print(cancel.stopped_text())
                continue
            except Exception as exc:
                _print_turn_notes()
                print(_paint(f"\nLỖI · {type(exc).__name__}: {exc}", "red", _color_enabled(), bold=True))
                continue
            _print_turn_notes()
            print_agent_reply(agent, reply, model=" → ".join(TRACKER.turn_models) or None)
            store.save_turn(thread_id, asked, reply, agent)
            record_turn(asked, agent, "cli", source="command")
            continue
        if cmd == "/reset":
            desk = _desk(store)
            project = desk.project or ""
            store.keep_session(thread_id, desk.owner, project)
            delete_thread(app.checkpointer, thread_id)       # readable history stays in MemoryStore
            thread_id = _new_thread_id(store)
            desk.open(thread_id, project)
            config = {"configurable": {"thread_id": thread_id}}
            restore_pending = True
            print("Đã bắt đầu thread mới. Lịch sử cũ vẫn được lưu trong SQLite.")
            continue
        found = quick.find(text)
        ctx = quick.Context("cli", project=_current_project(app, config) or store.get_active_project(thread_id),
                            store=store, thread=thread_id, extra={"desk": _desk(store), "bound": projects.project_of(store, thread_id)})
        if found or (not text.startswith("/") and pending_interrupt(app, config) is None):
            found = found or quick.find(quick.as_command(text, ctx) or "")
            if _quick_turn(found, text, ctx):     # "mở youtube …", "nhắc tôi …": done by code, usually 0 requests
                if (opened := ctx.extra["desk"].current()) != thread_id:          # /project, /new, /sessions
                    thread_id, config = opened, {"configurable": {"thread_id": opened}}
                    restore_pending = not has_state(app, config)
                    _resume_pending_at_start(app, config, store, thread_id)
                continue
        forced, body = parse_route(text, names)
        if text.startswith("/") and forced is None:
            print(f'Không có lệnh/agent "{cmd}". Gõ /help.')
            continue
        if forced and not body:
            from .registry import default_request
            body = default_request(forced)
        if forced and not body:
            print(f"Thêm nội dung sau /{forced}. Ví dụ: /{forced} ...")
            continue
        TRACKER.begin_turn()
        try:
            with act.acting(ctx):
                if restore_pending:
                    history = _restore_messages(store, thread_id)
                    seed = {"messages": history + [HumanMessage(body)], "forced": forced}
                    saved_root = store.get_active_project(thread_id)
                    if saved_root and Path(saved_root).is_dir():
                        seed["active_project_root"] = saved_root
                    result = invoke_with_progress(app, seed, config)
                    while "__interrupt__" in result:
                        print(_paint("\nCẦN BẠN CHỌN", "yellow", _color_enabled(), bold=True))
                        print(str(result["__interrupt__"][0].value))
                        answer = input(input_prompt("Lựa chọn"))
                        result = invoke_with_progress(app, Command(resume=answer), config)
                    last = result["messages"][-1]
                    reply, agent = act.with_paths(last), result.get("handoff") or result.get("next") or getattr(last, "name", None)
                    restore_pending = False
                else:
                    reply, agent = _turn(app, body, config, _chat_input, print, forced, ctx.extra["bound"])
        except cancel.Stopped:
            drop_pending(app, config)
            _print_turn_notes()
            print(cancel.stopped_text())
            continue
        except RuntimeError as e:
            _print_turn_notes()
            print(_paint(f"\nLỖI · {e}", "red", _color_enabled(), bold=True))
            print(_paint("Gõ /models để xem trạng thái model.", "dim", _color_enabled()))
            continue
        except Exception as e:
            _print_turn_notes()
            print(_paint(f"\nLỖI · {type(e).__name__}: {e}", "red", _color_enabled(), bold=True))
            continue
        _print_turn_notes()
        label = forced or agent or "hub"
        model_label = " → ".join(TRACKER.turn_models) or None
        print_agent_reply(label, reply, model=model_label)
        store.save_turn(thread_id, body, reply, agent or forced)
        record_turn(body, agent or forced, "cli")
        project_root = _current_project(app, config)
        if project_root:
            store.set_active_project(thread_id, project_root)
        compact_thread(app.checkpointer, thread_id)
        offer_memory(body, store, project_root or store.get_active_project(thread_id))


if __name__ == "__main__":
    main()
