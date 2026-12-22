"""Play a pygame game headless: scripted key presses, screenshots and the game loop's variables (0 requests).

A logic bug ("rắn đi xuyên tường", "điểm không tăng") does not crash anything, so running the program only says
"chạy được". This module runs the game the way a person would test it: a dummy display, key presses at given times
(e.g. RIGHT at 0.5s, then nothing so the snake reaches the wall), and at every displayed frame (at most every 0.5s)
it records the simple local variables of the function that drew the frame (score, snake, direction, game_over…),
plus a screenshot. The model reads the variables as text; the screenshots are for the user (and, optionally, one
vision request).

While it plays, every `if` of the project's own code counts how often it was true. ``impossible`` reads from that what a
player only feels: "rắn không ăn được táo" is ``if x == foodx`` where x goes 350, 370, 390 … and foodx is a multiple of 20.

The game runs in its own process with the project's Python, from a harness written to the hub's data dir. Nothing
is installed and no project file is written. Only pygame is supported (it is what the harness patches).
"""
from __future__ import annotations

import json
import math
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import gate

KEY_NAMES = ("UP", "DOWN", "LEFT", "RIGHT", "SPACE", "RETURN", "ESCAPE", "p", "r", "w", "a", "s", "d")
MAX_SHOTS = 4
KEEP_RUNS = 30

HARNESS = r'''
import ast, builtins, copy, json, os, re, sys, threading, time, traceback, runpy, types
from importlib.machinery import SourceFileLoader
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

conds = []

def plain(node):                     # reading it once more changes nothing
    if isinstance(node, (ast.Name, ast.Constant)):
        return True
    if isinstance(node, ast.Subscript):
        return plain(node.value) and plain(node.slice)
    if isinstance(node, ast.BinOp):
        return plain(node.left) and plain(node.right)
    return isinstance(node, ast.Attribute) and plain(node.value) or isinstance(node, ast.UnaryOp) and plain(node.operand)

class Watch(ast.NodeTransformer):
    def __init__(self, rel):
        self.rel = rel
    def visit_If(self, node):
        text = ast.unparse(node.test)
        pairs = [(c.left, c.comparators[0]) for c in ast.walk(node.test) if isinstance(c, ast.Compare) and len(c.ops) == 1
                 and isinstance(c.ops[0], ast.Eq) and plain(c.left) and plain(c.comparators[0])][:4]
        self.generic_visit(node)
        if re.search(r"\.(key|type|button)\b|\bK_|__name__", text):
            return node
        conds.append({"at": "%s:%d" % (self.rel, node.lineno), "text": text[:120], "seen": 0, "true": 0,
                      "pairs": [[ast.unparse(a), ast.unparse(b), [], []] for a, b in pairs]})
        read = ast.Tuple([copy.deepcopy(n) for pair in pairs for n in pair], ast.Load())
        args = ast.arguments(posonlyargs=[], args=[], kwonlyargs=[], kw_defaults=[], defaults=[])
        node.test = ast.copy_location(ast.Call(ast.Name("__hub_if__", ast.Load()),
                                               [ast.Constant(len(conds) - 1), node.test, ast.Lambda(args, read)], []), node.test)
        return node

def hub_if(number, value, read):
    cond = conds[number]
    cond["seen"] += 1
    try:
        cond["true"] += bool(value)
        if cond["pairs"] and cond["seen"] < 5000:
            values = read()
            for i, pair in enumerate(cond["pairs"]):
                for v, kept in ((values[2 * i], pair[2]), (values[2 * i + 1], pair[3])):
                    if isinstance(v, (int, float)) and not isinstance(v, bool) and v not in kept and len(kept) < 40:
                        kept.append(v)
    except Exception:
        pass
    return value
builtins.__hub_if__ = hub_if

def watched(path):
    with open(path, "rb") as f:
        tree = ast.parse(f.read(), path)
    before = len(conds)
    try:
        rel = os.path.relpath(os.path.abspath(path), ROOT).replace(os.sep, "/")
        return compile(ast.fix_missing_locations(Watch(rel).visit(tree)), path, "exec")
    except Exception:
        del conds[before:]
        raise

real_code = SourceFileLoader.get_code
def get_code(self, name):            # the project's own modules; compiled here, so no __pycache__ is read or written
    path = os.path.abspath(self.path)
    if path.startswith(ROOT + os.sep) and "site-packages" not in path:
        try:
            return watched(path)
        except Exception:
            pass
    return real_code(self, name)
SourceFileLoader.get_code = get_code

def start():
    try:
        code = watched(entry)
    except Exception:
        return runpy.run_path(entry, run_name="__main__")
    main = types.ModuleType("__main__")
    main.__file__ = entry
    sys.modules["__main__"] = main
    exec(code, main.__dict__)

def dump():
    keep = shots[-4:]
    for _, path in shots[:-4]:
        try:
            os.remove(path)
        except OSError:
            pass
    with open(os.path.join(outdir, stamp + "_result.json"), "w", encoding="utf-8") as f:
        json.dump({"exit": state["exit"], "error": state["error"], "error_vars": state["error_vars"],
                   "frames": state["frames"], "sent": sent,
                   "conds": [c for c in conds if c["seen"] >= 5 and not c["true"]][:40], "snaps": snaps[:3] + snaps[3:][-7:], "shots": keep}, f,
                  ensure_ascii=False, default=str)

def watchdog():
    time.sleep(seconds + 3)
    state["exit"] = state["exit"] or "vẫn chạy sau khi gửi QUIT (đã dừng)"
    dump()
    os._exit(0)
threading.Thread(target=watchdog, daemon=True).start()

try:
    start()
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
    conds: list = field(default_factory=list)       # conditions that were never true: {at, text, seen, pairs}
    refused: bool = False                           # unapproved code and no sandbox: not started (gate.py)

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


def start_key(root: Path, entry: str) -> str:
    """The key that leaves the start screen, when the game has one: in the menu nothing can be observed."""
    try:
        text = (Path(root) / entry).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    if not re.search(r"menu|start|press|nhấn|bấm|bắt đầu", text, re.IGNORECASE):
        return ""
    return "RETURN" if "K_RETURN" in text else "SPACE" if "K_SPACE" in text else ""


def _step(values: list) -> int:
    whole = [int(v) for v in values if float(v).is_integer()]
    return math.gcd(*(v - whole[0] for v in whole)) if len(whole) == len(values) and whole else 0


def impossible(result: PlayResult) -> list[str]:
    """`file:line: …` for each `a == b` that cannot become true: both sides move in steps that never meet."""
    found = []
    for cond in result.conds:
        for left, right, a, b in cond["pairs"]:
            if not a or not b or max(len(a), len(b)) < 4:         # too few values to know the step
                continue
            step = math.gcd(_step(a), _step(b))
            if step > 1 and (int(a[0]) - int(b[0])) % step and all(float(v).is_integer() for v in (*a, *b)):
                found.append(
                    f"{cond['at']}: `if {cond['text']}` không bao giờ đúng (xét {cond['seen']} lần khi chơi thử): `{left}` = "
                    f"{_few(a)} (chia {step} dư {int(a[0]) % step}), còn `{right}` = {_few(b)} (chia {step} dư {int(b[0]) % step}): "
                    "hai giá trị lệch nhau nên không thể bằng nhau.")
                break
    return found


def _few(values: list) -> str:
    return ", ".join(f"{v:g}" for v in values[:4]) + ("…" if len(values) > 4 else "")


def keys_for(symptom: str, seconds: float = 6, start: str = "") -> list[list]:
    """A key schedule matching the symptom; default: start, then move one way and let the game run (walls, food)."""
    text = (symptom or "").casefold()
    named = [key for key, pattern in _DIRECTIONS if re.search(pattern, text)]
    schedule: list[list] = [[0.3, start or "RETURN"]] if start or re.search(r"menu|bắt đầu|start", text) else []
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
    results = folder / stamp                      # a folder of its own: unapproved code can write into this one only
    results.mkdir()
    argv = [project_python(root, python), str(harness), entry, json.dumps(keys), str(seconds), str(results), stamp]
    try:
        done = gate.execute(argv, root, seconds + 20, _env("smoke"), out=results)
        output = "harness quá thời gian" if done.returncode is None else done.output
        if done.not_run:
            return PlayResult(False, entry, note=done.output, refused=True)
    except OSError as exc:
        return PlayResult(False, entry, note=f"không chạy được: {exc}")
    finally:
        for made in results.iterdir():
            if made.is_file() and not made.is_symlink():
                made.replace(folder / made.name)
        shutil.rmtree(results, ignore_errors=True)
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
    data["shots"] = [[t, str(folder / name)] for t, path in data.get("shots") or []
                     if (folder / (name := re.split(r"[\\/]", str(path))[-1])).is_file()]
    return PlayResult(True, entry, keys, seconds, data.get("exit", ""), data.get("error", ""), data.get("error_vars"),
                      int(data.get("frames") or 0), data.get("sent") or [], data.get("snaps") or [],
                      data.get("shots") or [], output[-1500:], conds=data.get("conds") or [])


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
    if stuck := impossible(result):
        lines += ["Điều kiện KHÔNG THỂ đúng:", *(f"- {line}" for line in stuck[:5])]
    elif result.conds:
        lines.append("Điều kiện chưa lần nào đúng khi chơi thử (có thể là chỗ hỏng, hoặc lần chơi này chưa tới):")
        lines += [f"- {c['at']}: `if {c['text']}` xét {c['seen']} lần"
                  + "".join(f"; {left} = {_few(a)}, {right} = {_few(b)}" for left, right, a, b in c["pairs"] if a and b)
                  for c in result.conds[:6]]
    if result.error:
        lines += ["Lỗi khi chạy:", result.error[-2000:]]
        if result.error_vars:
            lines.append(f"Biến tại chỗ lỗi ({result.error_vars['where']}): {_vars(result.error_vars['vars'])}")
    if result.output and not result.error:
        lines.append("Output: " + result.output[-500:])
    if with_shots and result.shots:
        lines += [f"Ảnh chụp: {path}" for _, path in result.shots[-2:]]
    return "\n".join(lines)
