"""Play a pygame game headless: scripted key presses, screenshots and the game loop's variables (0 requests).

A logic bug ("rắn đi xuyên tường", "điểm không tăng") does not crash anything, so running the program only says
"chạy được". This module runs the game the way a person would test it: a dummy display, key presses at given times
(e.g. RIGHT at 0.5s, then nothing so the snake reaches the wall), and at every displayed frame (at most every 0.5s)
it records the simple local variables of the function that drew the frame (score, snake, direction, game_over…),
plus a screenshot. The model reads the variables as text; the screenshots are for the user (and, optionally, one
vision request).

The game runs in its own process with the project's Python, from a harness written to the hub's data dir. Nothing
is installed and no project file is written. Only pygame is supported (it is what the harness patches).
"""
from __future__ import annotations

import json
import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

KEY_NAMES = ("UP", "DOWN", "LEFT", "RIGHT", "SPACE", "RETURN", "ESCAPE", "p", "r", "w", "a", "s", "d")
MAX_SHOTS = 4
KEEP_RUNS = 30

HARNESS = r'''
import json, os, sys, threading, time, traceback, runpy
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
entry, schedule, seconds, outdir, stamp = sys.argv[1], json.loads(sys.argv[2]), float(sys.argv[3]), sys.argv[4], sys.argv[5]
sys.path.insert(0, os.getcwd())
sys.argv = [entry]
import pygame

START = time.monotonic()
ENTRY = os.path.abspath(entry)
ROOT = os.getcwd()
pending = sorted([float(t), str(k)] for t, k in schedule)
snaps, shots, sent, held = [], [], [], {}
state = {"frames": 0, "last": -1.0, "quit": False, "exit": "", "error": "", "error_vars": None}

def now():
    return time.monotonic() - START

def keycode(name):
    return getattr(pygame, "K_" + name, None) or getattr(pygame, "K_" + name.lower(), None)

def simple(value, depth=0):
    if isinstance(value, bool) or value is None or isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        return value[:60]
    if depth < 2 and isinstance(value, (list, tuple)):
        items = [simple(v, depth + 1) for v in list(value)[:8]]
        if all(i is not ... for i in items):
            return items + (["…(%d)" % len(value)] if len(value) > 8 else [])
    if depth < 1 and isinstance(value, dict):
        out = {str(k)[:30]: simple(v, depth + 1) for k, v in list(value.items())[:8]}
        if all(v is not ... for v in out.values()):
            return out
    if isinstance(value, pygame.Rect):
        return "Rect(%d,%d,%d,%d)" % tuple(value)
    if hasattr(value, "x") and hasattr(value, "y") and isinstance(getattr(value, "x"), (int, float)):
        return "(%s,%s)" % (value.x, value.y)
    return ...

def variables(frame):
    out = {}
    names = dict(frame.f_locals)
    owner = names.pop("self", None)
    for k, v in names.items():
        s = simple(v)
        if s is not ... and not k.startswith("__"):
            out[k] = s
    if owner is not None:
        for k, v in list(vars(owner).items())[:30]:
            s = simple(v)
            if s is not ... and not k.startswith("__"):
                out["self." + k] = s
    if frame.f_code.co_filename == ENTRY or frame.f_globals.get("__name__") == "__main__":
        for k, v in list(frame.f_globals.items()):
            if k.startswith("_") or k in out or k.isupper() and len(k) > 1 and isinstance(v, (int, float, str, tuple)):
                continue
            s = simple(v)
            if s is not ... and not callable(v):
                out[k] = s
    return dict(list(out.items())[:40])

def game_frame(depth):
    frame = sys._getframe(depth)
    while frame is not None and not os.path.abspath(frame.f_code.co_filename).startswith(ROOT):
        frame = frame.f_back
    return frame

real_get = pygame.event.get
def fake_get(*args, **kwargs):
    events = list(real_get(*args, **kwargs))
    t = now()
    while pending and pending[0][0] <= t:
        _, name = pending.pop(0)
        key = keycode(name)
        if key is not None:
            events.append(pygame.event.Event(pygame.KEYDOWN, key=key, mod=0, unicode=name if len(name) == 1 else "", scancode=0))
            events.append(pygame.event.Event(pygame.KEYUP, key=key, mod=0))
            held[key] = t + 0.3
            sent.append([round(t, 2), name])
    if t >= seconds and not state["quit"]:
        state["quit"] = True
        events.append(pygame.event.Event(pygame.QUIT))
    return events
pygame.event.get = fake_get

real_pressed = pygame.key.get_pressed
class Pressed:
    def __init__(self, base):
        self.base = base
    def __getitem__(self, key):
        return bool(self.base[key]) or held.get(key, 0) > now()
    def __len__(self):
        return len(self.base)
pygame.key.get_pressed = lambda: Pressed(real_pressed())

def capture():
    state["frames"] += 1
    t = now()
    if t - state["last"] < 0.5:
        return
    state["last"] = t
    frame = game_frame(3)
    if frame is not None:
        snaps.append({"t": round(t, 2), "where": "%s:%d" % (frame.f_code.co_name, frame.f_lineno), "vars": variables(frame)})
    surface = pygame.display.get_surface()
    if surface is not None:
        path = os.path.join(outdir, "%s_frame%02d.png" % (stamp, len(shots)))
        try:
            pygame.image.save(surface, path)
            shots.append([round(t, 2), path])
        except Exception:
            pass

real_flip, real_update = pygame.display.flip, pygame.display.update
def flip(*args, **kwargs):
    capture()
    return real_flip(*args, **kwargs)
def update(*args, **kwargs):
    capture()
    return real_update(*args, **kwargs)
pygame.display.flip, pygame.display.update = flip, update

def dump():
    keep = shots[-4:]
    for _, path in shots[:-4]:
        try:
            os.remove(path)
        except OSError:
            pass
    with open(os.path.join(outdir, stamp + "_result.json"), "w", encoding="utf-8") as f:
        json.dump({"exit": state["exit"], "error": state["error"], "error_vars": state["error_vars"],
                   "frames": state["frames"], "sent": sent, "snaps": snaps[:3] + snaps[3:][-7:], "shots": keep}, f,
                  ensure_ascii=False, default=str)

def watchdog():
    time.sleep(seconds + 3)
    state["exit"] = state["exit"] or "vẫn chạy sau khi gửi QUIT (đã dừng)"
    dump()
    os._exit(0)
threading.Thread(target=watchdog, daemon=True).start()

try:
    runpy.run_path(entry, run_name="__main__")
    state["exit"] = "chương trình kết thúc lúc %.1fs" % now()
except SystemExit as exc:
    state["exit"] = "sys.exit(%s) lúc %.1fs" % (exc.code, now())
except BaseException:
    state["exit"] = "lỗi lúc %.1fs" % now()
    state["error"] = traceback.format_exc()[-3000:]
    tb = sys.exc_info()[2]
    last = None
    while tb is not None:
        if os.path.abspath(tb.tb_frame.f_code.co_filename).startswith(ROOT):
            last = tb.tb_frame
        tb = tb.tb_next
    if last is not None:
        state["error_vars"] = {"where": "%s:%d" % (last.f_code.co_name, last.f_lineno), "vars": variables(last)}
if state["quit"] and state["exit"].startswith(("sys.exit", "chương trình kết thúc")):
    state["exit"] += " (sau QUIT do harness gửi)"
dump()
'''


@dataclass
class PlayResult:
    ran: bool
    entry: str = ""
    keys: list = field(default_factory=list)
    seconds: float = 0
    exit: str = ""
    error: str = ""
    error_vars: dict | None = None
    frames: int = 0
    sent: list = field(default_factory=list)
    snaps: list = field(default_factory=list)
    shots: list = field(default_factory=list)       # [[t, path]]
    output: str = ""
    note: str = ""

    @property
    def crashed(self) -> bool:
        return bool(self.error)

    @property
    def quit_early(self) -> bool:
        """The game ended by itself before the harness asked it to (game over, or a bug)."""
        return bool(self.exit) and "QUIT" not in self.exit and not self.exit.startswith(("vẫn chạy", "lỗi"))


def _out_dir() -> Path:
    from ...memory.store import data_dir
    folder = data_dir() / "game"
    folder.mkdir(parents=True, exist_ok=True)
    files = sorted(folder.glob("*"), key=lambda p: p.stat().st_mtime)
    for old in files[:-KEEP_RUNS * (MAX_SHOTS + 1)]:
        try:
            old.unlink()
        except OSError:
            pass
    return folder


def is_pygame(root: Path, entry: str) -> bool:
    from .commands import program_kind
    kind, library = program_kind(Path(root), entry)
    return kind == "gui" and library.split(".")[0] == "pygame"


def game_entry(root: Path) -> str:
    from .commands import entry_candidates
    return next((rel for rel in entry_candidates(Path(root)) if is_pygame(root, rel)), "")


_DIRECTIONS = [("RIGHT", r"phải|right|→"), ("LEFT", r"trái|left|←"), ("UP", r"\blên\b|up|↑|nhảy|jump"),
               ("DOWN", r"xuống|down|↓"), ("SPACE", r"space|cách|bắn|shoot"), ("p", r"tạm dừng|pause"),
               ("RETURN", r"enter|bắt đầu|start")]


def keys_for(symptom: str, seconds: float = 6) -> list[list]:
    """A key schedule matching the symptom; default: start, then move one way and let the game run (walls, food)."""
    text = (symptom or "").casefold()
    named = [key for key, pattern in _DIRECTIONS if re.search(pattern, text)]
    schedule: list[list] = [[0.3, "RETURN"]] if re.search(r"menu|bắt đầu|start", text) else []
    keys = named or ["RIGHT", "DOWN", "LEFT", "UP"]
    step = max(0.8, (seconds - 1.5) / max(1, len(keys)))
    t = 0.6
    for key in keys:
        schedule.append([round(t, 2), key])
        t += step
    return schedule


def parse_keys(spec: str) -> list[list]:
    """'RIGHT@0.5 DOWN@2 SPACE' -> [[0.5, 'RIGHT'], [2.0, 'DOWN'], [2.8, 'SPACE']]."""
    out, t = [], 0.5
    for token in re.findall(r"[A-Za-z]+(?:@\d+(?:\.\d+)?)?", spec or ""):
        name, _, at = token.partition("@")
        match = next((k for k in KEY_NAMES if k.casefold() == name.casefold()), None)
        if match is None:
            continue
        t = float(at) if at else t
        out.append([round(t, 2), match])
        t += 0.8
    return out[:20]


def play(root: Path, entry: str, keys: list[list], seconds: float = 6, python: str = "") -> PlayResult:
    """Run the game once with the key schedule. Never raises."""
    from .commands import _env
    from .tools import project_python

    root = Path(root).resolve()
    if not entry or not (root / entry).is_file():
        return PlayResult(False, entry, note="không tìm thấy file game")
    if not is_pygame(root, entry):
        return PlayResult(False, entry, note="chỉ chạy được game pygame")
    seconds = max(2.0, min(float(seconds or 6), 20.0))
    folder = _out_dir()
    stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}"
    harness = folder / f"{stamp}_harness.py"
    harness.write_text(HARNESS, encoding="utf-8")
    argv = [project_python(root, python), str(harness), entry, json.dumps(keys), str(seconds), str(folder), stamp]
    try:
        done = subprocess.run(argv, cwd=root, capture_output=True, text=True, timeout=seconds + 20, env=_env("smoke"),
                              encoding="utf-8", errors="replace")
        output = ((done.stdout or "") + (done.stderr or "")).strip()
    except subprocess.TimeoutExpired:
        output = "harness quá thời gian"
    except OSError as exc:
        return PlayResult(False, entry, note=f"không chạy được: {exc}")
    finally:
        try:
            harness.unlink()
        except OSError:
            pass
    result_file = folder / f"{stamp}_result.json"
    try:
        data = json.loads(result_file.read_text(encoding="utf-8"))
        result_file.unlink()
    except (OSError, ValueError):
        missing = re.search(r"No module named '?pygame", output)
        return PlayResult(False, entry, output=output[-1500:],
                          note="thiếu thư viện pygame trong Python của dự án" if missing else "game không chạy tới vòng lặp")
    return PlayResult(True, entry, keys, seconds, data.get("exit", ""), data.get("error", ""), data.get("error_vars"),
                      int(data.get("frames") or 0), data.get("sent") or [], data.get("snaps") or [],
                      data.get("shots") or [], output[-1500:])


def _vars(values: dict, limit: int = 900) -> str:
    text = ", ".join(f"{k}={json.dumps(v, ensure_ascii=False)}" for k, v in values.items())
    return text if len(text) <= limit else text[:limit] + "…"


def render(result: PlayResult, with_shots: bool = False) -> str:
    """Plain text for the model (and the report): what was pressed, how the game ended, the variables over time."""
    if not result.ran:
        return f"Chạy thử game: bỏ qua ({result.note})" + (f"\n{result.output}" if result.output else "")
    keys = ", ".join(f"{k}@{t}s" for t, k in result.sent) or "(không gửi phím nào: game không đọc sự kiện?)"
    lines = [f"Chạy thử game `{result.entry}` {result.seconds:.0f}s (màn hình ảo), phím đã bấm: {keys}",
             f"Số khung hình vẽ: {result.frames} · Kết thúc: {result.exit or '?'}"]
    if result.quit_early:
        lines.append("Lưu ý: game TỰ kết thúc trước khi được yêu cầu thoát (thua/game over, hoặc lỗi logic).")
    if result.frames == 0:
        lines.append("Lưu ý: không có khung hình nào được vẽ (không gọi pygame.display.flip/update).")
    if result.snaps:
        lines.append("Biến trong vòng lặp game theo thời gian:")
        lines += [f"- t={s['t']}s ({s['where']}): {_vars(s['vars'])}" for s in result.snaps]
    if result.error:
        lines += ["Lỗi khi chạy:", result.error[-2000:]]
        if result.error_vars:
            lines.append(f"Biến tại chỗ lỗi ({result.error_vars['where']}): {_vars(result.error_vars['vars'])}")
    if result.output and not result.error:
        lines.append("Output: " + result.output[-500:])
    if with_shots and result.shots:
        lines += [f"Ảnh chụp: {path}" for _, path in result.shots[-2:]]
    return "\n".join(lines)
