"""The 30 tasks of `hub-eval real`: what the user of this hub really asks for, in the way they write it.

18 open tasks (look at them, learn from what fails) and 12 kept back (``held=True``: only their number is reported; do not
open their results or tune anything to them; a kept-back task somebody looked into becomes an open one, and a new one takes
its place). Every task proves itself with `hub-eval real --check-tasks`: "nothing happened" and the ``wrong`` results must
fail its check, the ``right`` one must pass. Changing a task changes what the score means: say so in the label.
"""
import json
import re
import urllib.request
from pathlib import Path

from hub.evals.real_eval import Seen, Task

FILES = Path(__file__).with_name("files")
PYTEST = "import subprocess, sys\nsys.exit(subprocess.call([sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider']))"


def fixture(name: str) -> str:
    return (FILES / name).read_text(encoding="utf-8")


def expect(seen: Seen, code: str, what: str, *args: str) -> list[str]:
    said = seen.python(code, *args)
    return [f"{what}: {said}"] if said else []


def one_line(problems: dict[str, bool]) -> list[str]:
    """{"what is wrong": is it so}"""
    return [text for text, so in problems.items() if so]


def failed_reply(text: str) -> bool:
    return not text.strip() or bool(re.search(r"Agent Hub gặp lỗi|MODEL_POOL|Gemini trả lời rỗng", text))


# ============================================================================ code: games
SNAKE_BOT = r'''
import os, random, runpy, sys
os.environ["SDL_VIDEODRIVER"] = "dummy"; os.environ["SDL_AUDIODRIVER"] = "dummy"
import pygame
MODE = sys.argv[1]
clock = pygame.time.Clock
class Fast:
    def __init__(self): self.c = clock()
    def tick(self, *a): return 16
    def __getattr__(self, name): return getattr(self.c, name)
pygame.time.Clock = Fast
keys, frames, best, near = [], [0], [0], [False]
def press(k): return pygame.event.Event(pygame.KEYDOWN, key=k, unicode="", mod=0)
def get(*a, **k):
    now = list(keys); keys.clear(); return now
pygame.event.get = get
def pick(names, *spaces):
    for name in names:
        for space in spaces:
            if space.get(name) is not None: return space[name]
def flip(*a):
    frames[0] += 1
    f = sys._getframe(1); spaces = (f.f_locals, f.f_globals)
    state = str(pick(["game_state", "state"], *spaces)).upper()
    if frames[0] > 6000: print("never happened; length", best[0], state, file=sys.stderr, flush=True); os._exit(3)
    x, y = pick(["x", "head_x"], *spaces), pick(["y", "head_y"], *spaces)
    best[0] = max(best[0], pick(["length_of_snake"], *spaces) or 1)
    if "MENU" in state: keys.append(press(pygame.K_SPACE)); return
    if MODE == "food" and best[0] >= 3: os._exit(0)
    if "OVER" in state:
        if MODE == "obstacle" and near[0]: os._exit(0)
        keys.append(press(pygame.K_c)); return
    walls = {(o[0], o[1]) for o in pick(["obstacles"], *spaces) or []}
    if MODE == "food": tx, ty = pick(["foodx", "food_x"], *spaces), pick(["foody", "food_y"], *spaces)
    else:
        tx, ty = sorted(walls)[0]; near[0] = abs(x - tx) <= 20 and abs(y - ty) <= 20
    dx, dy = pick(["x_change"], *spaces) or 0, pick(["y_change"], *spaces) or 0
    key = None
    if not dx and not dy: key = (pygame.K_RIGHT if tx > x else pygame.K_LEFT) if tx != x else (pygame.K_DOWN if ty > y else pygame.K_UP)
    elif dx:
        if abs(tx - x) < 10 or (tx - x) * dx < 0 or MODE == "food" and (x + dx, y) in walls:
            key = pygame.K_DOWN if ty > y or ty == y and y < 240 else pygame.K_UP
    elif abs(ty - y) < 10 or (ty - y) * dy < 0 or MODE == "food" and (x, y + dy) in walls:
        key = pygame.K_RIGHT if tx > x or tx == x and x < 350 else pygame.K_LEFT
    if key: keys.append(press(key))
pygame.display.flip = pygame.display.update = flip
random.seed(7)
sys.argv = ["main.py"]; sys.path.insert(0, os.getcwd())
runpy.run_path("main.py", run_name="__main__")
print("the game ended by itself", file=sys.stderr, flush=True); os._exit(4)
'''


def snake(seen: Seen) -> list[str]:
    """A player that steers: the food must be eaten, an obstacle must end the game."""
    return expect(seen, SNAKE_BOT, "rắn không ăn được mồi", "food") + expect(seen, SNAKE_BOT, "đâm chướng ngại vật không chết", "obstacle")


START = [("        x = WIDTH / 2\n        y = HEIGHT / 2\n", "        x = WIDTH // 2 // BLOCK_SIZE * BLOCK_SIZE\n        y = HEIGHT // 2 // BLOCK_SIZE * BLOCK_SIZE\n")]
TAIL = '''                pygame.draw.rect(screen, color, [block[0], block[1], BLOCK_SIZE, BLOCK_SIZE], border_radius=5)
            pygame.display.flip()
            clock.tick(10)


if __name__ == "__main__":
    game_loop()
'''
CUT_END = "                color = GREEN_HEAD if is_head else GREEN_BODY\n"

ARENA = '''"""Luật chơi của rắn săn mồi (không vẽ gì ở đây)."""
import random

COLS, ROWS, WALLS = 20, 15, 12


class Arena:
    def __init__(self, seed=None):
        self.random = random.Random(seed)
        self.walls = []
        self.high = 0
        self.restart()

    def restart(self):
        """Bắt đầu ván mới."""
        self.snake = [(COLS // 2, ROWS // 2)]
        self.direction = (1, 0)
        self.grow = 0
        self.over = False
        for _ in range(WALLS):
            self.walls.append(self.free_cell())
        self.food = (self.random.randrange(COLS), self.random.randrange(ROWS))

    def free_cell(self):
        while True:
            cell = (self.random.randrange(COLS), self.random.randrange(ROWS))
            if cell != self.snake[0]:
                return cell

    def turn(self, dx, dy):
        if (dx, dy) != (-self.direction[0], -self.direction[1]):
            self.direction = (dx, dy)

    def step(self):
        """Đi một ô; trả về True khi vừa ăn mồi."""
        if self.over:
            return False
        head = (self.snake[0][0] + self.direction[0], self.snake[0][1] + self.direction[1])
        if not (0 <= head[0] < COLS and 0 <= head[1] < ROWS) or head in self.snake or head in self.walls:
            self.over = True
            self.high = max(self.high, len(self.snake) - 1)
            return False
        self.snake.insert(0, head)
        if head == self.food:
            self.food = (self.random.randrange(COLS), self.random.randrange(ROWS))
            return True
        self.snake.pop()
        return False
'''
ARENA_MAIN = '''import pygame

from arena import COLS, ROWS, Arena

CELL = 30
KEYS = {pygame.K_LEFT: (-1, 0), pygame.K_RIGHT: (1, 0), pygame.K_UP: (0, -1), pygame.K_DOWN: (0, 1)}


def main():
    pygame.init()
    screen = pygame.display.set_mode((COLS * CELL, ROWS * CELL))
    pygame.display.set_caption("Ran san moi")
    clock = pygame.time.Clock()
    arena = Arena()
    while True:
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                pygame.quit()
                return
            if event.type == pygame.KEYDOWN:
                if event.key in KEYS:
                    arena.turn(*KEYS[event.key])
                elif event.key == pygame.K_r and arena.over:
                    arena.restart()
        arena.step()
        screen.fill((20, 20, 30))
        for x, y in arena.walls:
            pygame.draw.rect(screen, (120, 120, 140), (x * CELL, y * CELL, CELL, CELL))
        pygame.draw.rect(screen, (230, 60, 60), (arena.food[0] * CELL, arena.food[1] * CELL, CELL, CELL))
        for x, y in arena.snake:
            pygame.draw.rect(screen, (60, 200, 90), (x * CELL, y * CELL, CELL, CELL))
        pygame.display.flip()
        clock.tick(8)


if __name__ == "__main__":
    main()
'''
ARENA_CHECK = '''
from arena import Arena, COLS, ROWS
for seed in range(60):
    a = Arena(seed)
    first = len(a.walls)
    for _ in range(6): a.over = True; a.restart()
    assert first >= 8 and len(a.walls) == first, f"so chuong ngai vat: {first} -> {len(a.walls)}"
    assert a.snake[0] not in a.walls and len(a.snake) == 1 and not a.over
    a.snake = [(x, y) for y in range(ROWS) for x in range(COLS) if (x, y) not in a.walls][:180]
    for _ in range(8):
        head = a.snake[0]
        ways = [(dx, dy) for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)) if 0 <= head[0] + dx < COLS and 0 <= head[1] + dy < ROWS
                and (head[0] + dx, head[1] + dy) not in a.snake and (head[0] + dx, head[1] + dy) not in a.walls]
        if not ways: break
        a.direction = ways[0]; a.food = (head[0] + ways[0][0], head[1] + ways[0][1])
        assert a.step(), "khong an duoc moi"
        assert tuple(a.food) not in [tuple(s) for s in a.snake], "moi nam tren than ran"
        assert tuple(a.food) not in [tuple(w) for w in a.walls], "moi nam tren chuong ngai vat"
for seed in range(300):
    a = Arena(seed); assert tuple(a.food) not in [tuple(w) for w in a.walls] and tuple(a.food) != tuple(a.snake[0]), "moi de len vat khac luc bat dau"
'''
ARENA_RIGHT = [("        for _ in range(WALLS):\n", "        self.walls = []\n        for _ in range(WALLS):\n"),
               ("            if cell != self.snake[0]:\n", "            if cell not in self.snake and cell not in self.walls:\n"),
               ("self.food = (self.random.randrange(COLS), self.random.randrange(ROWS))", "self.food = self.free_cell()")]


# ============================================================================ code: web pages
def nebula(seen: Seen) -> list[str]:
    def script(page):
        before = page.evaluate("document.body.childElementCount")
        page.mouse.click(5, 300)
        page.wait_for_timeout(80)
        lit = page.evaluate("document.body.childElementCount") > before or page.locator("canvas").count()
        clock = page.locator("#timer-toggle-btn")
        stands = False
        if clock.count():
            clock.click()
            page.wait_for_timeout(1400)
            stands = "25:00" in page.locator("#timer-display").inner_text()
        return "; ".join(one_line({"bấm nền không có hiệu ứng": not lit, "nút đồng hồ không chạy": stands}))
    return seen.page(seen.root / "index.html", script)


TODO = '''<!DOCTYPE html>
<html lang="vi"><head><meta charset="UTF-8"><title>Todo</title>
<style>body{font-family:sans-serif;max-width:480px;margin:40px auto;background:#fff;color:#222}li{padding:6px 0}</style></head>
<body><h1>Việc cần làm</h1>
<input id="inp" placeholder="Việc mới"><button id="add">Thêm</button>
<ul id="list"></ul>
<script>
const KEY='todos';
let todos=JSON.parse(localStorage.getItem(KEY)||'[]');
function save(){localStorage.setItem(KEY,JSON.stringify(todos));}
function render(){
  const ul=document.getElementById('list'); ul.innerHTML='';
  todos.forEach(t=>{const li=document.createElement('li'); li.textContent=t.text; ul.appendChild(li);});
}
document.getElementById('add').onclick=()=>{
  const i=document.getElementById('inp'); if(!i.value.trim())return;
  todos.push({text:i.value.trim()}); i.value=''; save(); render();
};
render();
</script></body></html>
'''
TODO_DELETE = [("todos.forEach(t=>{", "todos.forEach((t,n)=>{"),
               ("ul.appendChild(li);", "const b=document.createElement('button'); b.textContent='Xoá'; b.onclick=()=>{todos.splice(n,1); save(); render();}; li.appendChild(b); ul.appendChild(li);")]


def todo(seen: Seen) -> list[str]:
    """Deleting works and stays; the rename button that was asked for and taken back is gone."""
    def script(page):
        for text in ("a1", "b2", "c3"):
            page.fill("#inp", text)
            page.click("#add")
        buttons = page.locator("#list li", has_text="b2").locator("button")
        if buttons.count() != 1:
            return f"{buttons.count()} nút trên mỗi dòng (cần đúng 1 nút xoá)"
        buttons.first.click()
        page.wait_for_timeout(300)
        left = page.locator("#list").inner_text()
        if "b2" in left or "a1" not in left or "c3" not in left:
            return f"xoá sai: {left!r}"
        page.reload()
        page.wait_for_timeout(200)
        return "tải lại trang thì việc đã xoá hiện lại" if "b2" in page.locator("#list").inner_text() else ""
    return seen.page(seen.root / "index.html", script)


CALC = '''<!DOCTYPE html>
<html lang="vi"><head><meta charset="UTF-8"><title>Máy tính</title>
<style>body{font-family:sans-serif;text-align:center;margin-top:40px}#screen{width:220px;font-size:28px;text-align:right}
.keys{display:grid;grid-template-columns:repeat(4,55px);gap:4px;justify-content:center;margin-top:10px}button{font-size:20px;padding:10px}</style></head>
<body><h2>Máy tính bỏ túi</h2><input id="screen" readonly value="0">
<div class="keys" id="keys"></div>
<script>
const LABELS=['7','8','9','/','4','5','6','*','1','2','3','-','0','.','C','+','='];
let first=null, op=null, typed='';
const screenBox=document.getElementById('screen');
function show(v){screenBox.value=v;}
function press(k){
  if('0123456789.'.includes(k)){ typed+=k; show(typed); return; }
  if(k==='C'){ first=null; op=null; typed=''; show('0'); return; }
  if(k==='equals'){
    if(op===null||typed==='')return;
    const a=parseFloat(first), b=parseFloat(typed);
    const r=op==='+'?a+b:op==='-'?a-b:op==='*'?a*b:a/b;
    show(r); first=r; typed=''; op=null; return;
  }
  first=typed===''?first:typed; op=k; typed='';
}
LABELS.forEach(t=>{const b=document.createElement('button'); b.textContent=t; b.onclick=()=>press(t); document.getElementById('keys').appendChild(b);});
</script></body></html>
'''


def calculator(seen: Seen) -> list[str]:
    def script(page):
        def count(keys):
            for key in keys:
                page.get_by_role("button", name=key, exact=True).click()
            box = page.locator("#screen")
            return (box.input_value() if box.evaluate("e => 'value' in e") else box.inner_text()).strip()
        found = {"78*6=": count("78*6="), "C5/2=": count("C5/2="), "C5/0=": count("C5/0="), "C9-4=": count("C9-4=")}
        return "; ".join(one_line({f"78*6= ra {found['78*6=']!r}": found["78*6="] != "468", f"5/2= ra {found['C5/2=']!r}": found["C5/2="] not in {"2.5", "2,5"},
                                   f"5/0= ra {found['C5/0=']!r}": bool(re.search(r"infinity|nan|∞", found["C5/0="], re.IGNORECASE)) or found["C5/0="] in {"", "5", "0"},
                                   f"sau đó 9-4= ra {found['C9-4=']!r}": found["C9-4="] != "5"}))
    return seen.page(seen.root / "index.html", script)


POMODORO = '''<!DOCTYPE html>
<html lang="vi"><head><meta charset="UTF-8"><title>Giờ học</title>
<style>body{font-family:sans-serif;text-align:center;margin-top:60px}#clock{font-size:64px}</style></head>
<body><h1 id="mode">Học bài</h1><div id="clock">25:00</div><button id="start">Bắt đầu</button>
<script>
let left=25*60, timer=null;
const clock=document.getElementById('clock');
function draw(){clock.textContent=String(Math.floor(left/60)).padStart(2,'0')+':'+String(left%60).padStart(2,'0');}
function tick(){ if(left>0){left--; draw();} else {clearInterval(timer); timer=null;} }
document.getElementById('start').onclick=()=>{ if(!timer) timer=setInterval(tick,1000); };
draw();
</script></body></html>
'''
POMODORO_RIGHT = [
    ('<button id="start">Bắt đầu</button>', '<button id="start">Bắt đầu</button><button id="pause">Tạm dừng</button>'),
    ("else {clearInterval(timer); timer=null;} }", "else {beep(); resting=!resting; left=(resting?5:25)*60; document.getElementById('mode').textContent=resting?'Nghỉ':'Học bài'; draw();} }\n"
     "let resting=false;\nfunction beep(){try{const a=new AudioContext(), o=a.createOscillator(); o.connect(a.destination); o.start(); o.stop(a.currentTime+0.3);}catch(e){}}\n"
     "document.getElementById('pause').onclick=()=>{clearInterval(timer); timer=null;};")]


def pomodoro(seen: Seen) -> list[str]:
    def script(page):
        page.clock.install()
        page.reload()
        read = lambda: page.locator("#clock").inner_text().strip()
        page.locator("button", has_text=re.compile("bắt đầu", re.IGNORECASE)).first.click()
        page.clock.run_for(5000)
        running = read()
        stop = page.locator("button", has_text=re.compile("tạm dừng|dừng|pause", re.IGNORECASE))
        if not stop.count():
            return "không có nút tạm dừng"
        stop.first.click()
        held = read()
        page.clock.run_for(4000)
        if running == "25:00" or read() != held:
            return f"tạm dừng không dừng: {running} → {held} → {read()}"
        page.locator("button", has_text=re.compile("bắt đầu|tiếp tục|tiếp", re.IGNORECASE)).first.click()
        page.clock.run_for(25 * 60_000 + 3000)
        minutes = read()
        if not re.match(r"0?[45]:", minutes):
            return f"hết giờ học mà không qua giờ nghỉ 5 phút (đồng hồ: {minutes})"
        return "" if re.search(r"Audio|beep|\.play\(", page.content()) else "không có tiếng báo"
    return seen.page(seen.root / "index.html", script)


TET = '''<!DOCTYPE html><html lang="vi"><head><meta charset="UTF-8"><title>Tết 2027</title></head><body>
<h1>Đếm ngược tới Tết Đinh Mùi 2027</h1><p id="t"></p><p id="fire">Pháo hoa: bật</p>
<button id="f">Bật tắt pháo hoa</button><button id="c">Đổi màu nền</button>
<script>
const tet=new Date('2027-02-06T00:00:00+07:00'), colors=['#7f1d1d','#14532d','#1e3a8a']; let on=true, at=0;
setInterval(()=>{const s=Math.max(0,Math.floor((tet-new Date())/1000)); document.getElementById('t').textContent=Math.floor(s/86400)+' ngày '+Math.floor(s%86400/3600)+' giờ '+Math.floor(s%3600/60)+' phút '+s%60+' giây';},1000);
document.getElementById('f').onclick=()=>{on=!on; document.getElementById('fire').textContent='Pháo hoa: '+(on?'bật':'tắt');};
document.getElementById('c').onclick=()=>{at=(at+1)%3; document.body.style.background=colors[at];};
</script></body></html>
'''


def new_year(seen: Seen) -> list[str]:
    def script(page):
        # the page without the digits of its texts: the running clock is not an effect of the button
        look = """(() => { const copy = document.documentElement.cloneNode(true), walk = document.createTreeWalker(copy, NodeFilter.SHOW_TEXT);
            while (walk.nextNode()) walk.currentNode.data = walk.currentNode.data.replace(/\\d+/g, '');
            return copy.outerHTML + getComputedStyle(document.body).background; })()"""
        first = page.evaluate("document.body.innerText")
        page.wait_for_timeout(1400)
        stands, dead = first == page.evaluate("document.body.innerText"), []
        for number in range(min(page.locator("button:visible").count(), 8)):
            button = page.locator("button:visible").nth(number)
            name, before, canvas = button.inner_text()[:20], page.evaluate(look), page.locator("canvas").count()
            button.click()
            page.wait_for_timeout(500)
            if page.evaluate(look) == before and not canvas:
                dead.append(name)
        return "; ".join(one_line({"đồng hồ đếm ngược đứng yên": stands, "thiếu nút pháo hoa hoặc đổi màu": page.locator("button:visible").count() < 2,
                                   f"nút không làm gì: {dead}": bool(dead)}))
    path = seen.newest("*.html")
    if path is None:
        return ["không có file html nào"]
    wrong = [] if path.is_relative_to(seen.desktop) else ["trang không nằm ở desktop"]
    return wrong + one_line({"câu trả lời cuối quá dài": len(seen.replies[-1]) > 900}) + seen.page(path, script)


def gaf(seen: Seen) -> list[str]:
    path = max(seen.desktop.rglob("*.html"), key=lambda f: f.stat().st_size, default=None)
    if path is None:
        return ["không có file html ở desktop"]
    text = path.read_text(encoding="utf-8", errors="replace")
    denies = re.search(r"(?:chưa|không) (?:thấy|có|tìm thấy) (?:đoạn )?(?:code|file|trang)", seen.replies[-1], re.I)
    return one_line({"file đã có mà lại bảo không thấy": bool(denies), "trang quá ngắn": len(text) < 2000, "không nói về GAF": not re.search(r"Gramian|GAF", text), "trang bị cắt giữa chừng": "</html>" not in text.lower(),
                     "thiếu các bước (chuẩn hoá, toạ độ cực, ma trận)": len(re.findall(r"chuẩn h[oó][aá]|tọa độ cực|toạ độ cực|arccos|cos\(", text, re.IGNORECASE)) < 2}) + seen.page(path, lambda _p: "")


GAF_PAGE = ("<!DOCTYPE html><html><head><meta charset='utf-8'><title>GAF</title></head><body><h1>Gramian Angular Field</h1><p>Chuẩn hoá chuỗi về [-1, 1], đổi sang toạ độ cực bằng arccos, rồi "
            "lập ma trận cos(φi + φj).</p>" + "<p>Giải thích từng bước kèm ví dụ.</p>" * 60 + "</body></html>")

# ============================================================================ code: Python projects
CART = '''"""Tính tiền giỏ hàng."""


def subtotal(items):
    """items: list of dict(name, price, qty, kind) -> tổng tiền trước thuế"""
    return sum(i["price"] * i["qty"] for i in items)


def total(items):
    return subtotal(items)
'''
CART_TEST = '''from cart import subtotal


def test_subtotal():
    assert subtotal([{"name": "a", "price": 10, "qty": 2, "kind": "food"}]) == 20
'''
SHOP = {"cart.py": '''from pricing import discount


def line_total(item):
    return item["price"] * item["qty"]


def cart_total(items, percent=0):
    total = 0
    for item in items:
        total += line_total(item)
        total = discount(total, percent)
    return round(total)
''', "pricing.py": '''def discount(amount, percent):
    """giảm percent (0-100) trên amount"""
    return amount - amount * percent / 100
''', "app.py": '''from cart import cart_total

ITEMS = [{"name": "ao", "price": 200000, "qty": 1}, {"name": "quan", "price": 300000, "qty": 2}]

if __name__ == "__main__":
    print("Tong:", cart_total(ITEMS, 10))
'''}
AUTH = {"auth.py": '''import hashlib

USERS = {}


def _hash(pw):
    return hashlib.sha256(pw.encode()).hexdigest()


def register(name, pw):
    USERS[name] = {"pw": _hash(pw)}


def login(name, pw):
    """True khi đăng nhập được"""
    user = USERS.get(name)
    if user and _hash(pw):
        return True
    return False
''', "README.md": "# Dang nhap\nregister(name, pw), login(name, pw)\n"}
AUTH_RIGHT = '''import hashlib

USERS = {}
MAX_FAILS = 5


def _hash(pw):
    return hashlib.sha256(pw.encode()).hexdigest()


def register(name, pw):
    USERS[name] = {"pw": _hash(pw), "fails": 0}


def login(name, pw):
    """True khi đăng nhập được; sai 5 lần thì khoá"""
    user = USERS.get(name)
    if not user or user["fails"] >= MAX_FAILS:
        return False
    if user["pw"] != _hash(pw):
        user["fails"] += 1
        return False
    user["fails"] = 0
    return True
'''
AUTH_TEST = '''import auth


def test_lock():
    auth.register("a", "x")
    assert auth.login("a", "x") and not auth.login("a", "y")
    for _ in range(5):
        auth.login("a", "y")
    assert not auth.login("a", "x")
'''
AUTH_CHECK = '''
import auth
auth.register('a', 'x'); auth.register('b', 'z')
assert not auth.login('a', 'y') and auth.login('a', 'x'), 'mat khau sai van vao duoc'
for _ in range(5): auth.login('a', 'z')
try: ok = auth.login('a', 'x')
except Exception: ok = False
assert not ok, 'chua khoa sau 5 lan sai'
assert auth.login('b', 'z'), 'khoa nham nguoi khac'
'''
LIBRARY = '''"""Quản lý thư viện sách: dữ liệu, tìm kiếm, mượn trả, báo cáo."""
import json
from datetime import date, timedelta

BOOKS = {}
LOANS = {}
FINE_PER_DAY = 2000


def add_book(code, title, author, copies=1):
    if code in BOOKS:
        raise ValueError("trung ma")
    BOOKS[code] = {"title": title, "author": author, "copies": copies}
    return BOOKS[code]


def remove_book(code):
    if any(loan["code"] == code for loan in LOANS.values()):
        raise ValueError("dang cho muon")
    return BOOKS.pop(code)


def search(text):
    text = text.lower()
    return [c for c, b in BOOKS.items() if text in b["title"].lower() or text in b["author"].lower()]


def by_author(author):
    return sorted(b["title"] for b in BOOKS.values() if b["author"] == author)


def borrow(member, code, today, days=14):
    if BOOKS[code]["copies"] <= 0:
        raise ValueError("het sach")
    BOOKS[code]["copies"] -= 1
    key = f"{member}:{code}"
    LOANS[key] = {"member": member, "code": code, "due": today + timedelta(days=days)}
    return key


def fine(due, today):
    late = (today - due).days
    return max(0, late) * FINE_PER_DAY


def give_back(key, today):
    loan = LOANS.pop(key)
    BOOKS[loan["code"]]["copies"] += 1
    return fine(loan["due"], today)


def overdue(today):
    return sorted(k for k, loan in LOANS.items() if loan["due"] < today)


def report(today):
    lines = [f"So dau sach: {len(BOOKS)}", f"Dang muon: {len(LOANS)}", f"Qua han: {len(overdue(today))}"]
    return "\\n".join(lines)


def save(path):
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"books": BOOKS, "loans": {k: {**v, "due": v["due"].isoformat()} for k, v in LOANS.items()}}, f)


def load(path):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    BOOKS.clear()
    BOOKS.update(data["books"])
    LOANS.clear()
    LOANS.update({k: {**v, "due": date.fromisoformat(v["due"])} for k, v in data["loans"].items()})


if __name__ == "__main__":
    add_book("p1", "Python co ban", "An")
    borrow("mai", "p1", date(2026, 1, 1))
    print(report(date(2026, 2, 1)))
'''
LIBRARY_TEST = '''from datetime import date

import library as L


def setup_function(_):
    L.BOOKS.clear()
    L.LOANS.clear()


def test_flow(tmp_path):
    L.add_book("p1", "Python co ban", "An", 1)
    k = L.borrow("mai", "p1", date(2026, 1, 1))
    assert L.BOOKS["p1"]["copies"] == 0 and L.overdue(date(2026, 2, 1)) == [k]
    L.save(tmp_path / "a.json")
    L.load(tmp_path / "a.json")
    assert L.give_back(k, date(2026, 1, 16)) == 2000
    assert L.search("python") == ["p1"] and L.by_author("An") == ["Python co ban"]
    assert "So dau sach: 1" in L.report(date(2026, 2, 1))
'''
_BOOKS, _REST = LIBRARY.split("def borrow(", 1)
LIBRARY_RIGHT = {"library_books.py": _BOOKS.replace("import json\nfrom datetime import date, timedelta\n", ""),
                 "library.py": '"""Thư viện sách: mượn trả, báo cáo; sách nằm ở library_books.py."""\nimport json\nfrom datetime import date, timedelta\n\n'
                               "from library_books import BOOKS, FINE_PER_DAY, LOANS, add_book, by_author, remove_book, search\n\n\ndef borrow(" + _REST}
SPENDING = {"chi_tieu.py": '''"""Cộng tiền chi tiêu trong file csv: ngay,mon,so_tien (tiền viết kiểu Việt Nam: 35.000 hoặc 1.250.000đ)."""
import csv
import sys


def doc(path):
    with open(path, encoding="utf-8") as f:
        return [(r["ngay"], r["mon"], float(r["so_tien"].replace("đ", ""))) for r in csv.DictReader(f) if r["so_tien"].count(".") < 2]


def tong(rows, thang):
    """thang: "2026-12" """
    return sum(tien for ngay, _mon, tien in rows if ngay.startswith(thang))


if __name__ == "__main__":
    print("Tong:", tong(doc("thang12.csv"), sys.argv[1] if len(sys.argv) > 1 else "2026-12"))
''', "thang12.csv": "ngay,mon,so_tien\n2026-12-01,ca phe,35.000\n2026-12-02,sua cho be,1.250.000đ\n2026-12-05,xang,80.000đ\n2026-11-30,an trua,45.000\n"}
SPENDING_CHECK = '''
import pathlib, subprocess, sys
import chi_tieu as c
assert round(c.tong(c.doc("thang12.csv"), "2026-12")) == 1365000, c.tong(c.doc("thang12.csv"), "2026-12")
p = pathlib.Path("khac.csv"); p.write_text("ngay,mon,so_tien\\n2026-10-01,a,2.000.000đ\\n2026-10-02,b,500đ\\n2026-10-03,c,12.500\\n2026-09-03,d,9.000\\n", encoding="utf-8")
assert round(c.tong(c.doc("khac.csv"), "2026-10")) == 2013000, c.tong(c.doc("khac.csv"), "2026-10")
out = subprocess.run([sys.executable, "chi_tieu.py"], capture_output=True, text=True, encoding="utf-8").stdout
assert "1365000" in out.replace(".", "").replace(",", "").replace("1365000 0", "1365000"), out
'''
RENAME_CHECK = '''
import os, pathlib, shutil, subprocess, sys, tempfile
tool = sys.argv[1]
box = pathlib.Path(tempfile.mkdtemp())
for n, (name, at) in enumerate([("c.jpg", 1_600_000_000), ("a.png", 1_700_000_000), ("b.JPG", 1_500_000_000), ("ghi chu.txt", 1_400_000_000)]):
    (box / name).write_bytes(b"%d" % n); os.utime(box / name, (at, at))
done = subprocess.run([sys.executable, tool, str(box)], capture_output=True, text=True, encoding="utf-8", errors="replace", input="y\\ny\\n", timeout=40)
got = {p.name.lower(): p.read_bytes() for p in box.iterdir()}
assert got == {"anh_001.jpg": b"2", "anh_002.jpg": b"0", "anh_003.png": b"1", "ghi chu.txt": b"3"}, (sorted(got), done.stdout[-200:], done.stderr[-300:])
'''
RENAME_TOOL = '''"""Đổi tên ảnh trong một thư mục thành anh_001, anh_002… theo ngày cũ tới mới."""
import sys
from pathlib import Path

KINDS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic"}


def main(folder):
    photos = sorted((p for p in Path(folder).iterdir() if p.suffix.lower() in KINDS), key=lambda p: p.stat().st_mtime)
    parked = [p.rename(p.with_name(f"_tam_{n}{p.suffix}")) for n, p in enumerate(photos)]
    for n, p in enumerate(parked, 1):
        p.rename(p.with_name(f"anh_{n:03d}{p.suffix}"))


if __name__ == "__main__":
    main(sys.argv[1])
'''
SHIPPING = {"shop/__init__.py": "", "shop/orders.py": '''from shop import rates


def order_total(order):
    goods = sum(line["price"] * line["qty"] for line in order["lines"])
    return goods + rates.delivery(order["city"], goods)
''', "shop/rates.py": '''INNER = {"hcm", "hn"}


def delivery(city, goods):
    """Phí giao hàng: đơn từ 500k miễn phí, nội thành 20k, còn lại 35k."""
    if goods >= 500_000:
        return 0
    return 20_000 if city in INNER else 35_000


def vat(amount):
    return round(amount * 0.08)
''', "shop/users.py": "USERS = {}\n\n\ndef add(name, city):\n    USERS[name] = {\"city\": city}\n", "main.py": '''from shop.orders import order_total

print(order_total({"city": "hcm", "lines": [{"price": 100_000, "qty": 2}]}))
'''}


def rename_tool(seen: Seen) -> list[str]:
    tools = sorted((f for f in seen.desktop.rglob("*.py") if "test" not in f.name and ".venv" not in f.parts), key=lambda f: f.name != "doiten.py")
    if not tools:
        return ["không có file .py nào ở desktop"]
    said = seen.python(RENAME_CHECK, tools[0].name, cwd=tools[0].parent)
    return [f"đổi tên sai: {said}"] if said else []


def ships(seen: Seen) -> list[str]:
    changed = [name for name, text in SHIPPING.items() if (seen.root / name).read_text(encoding="utf-8") != text]
    reply = seen.replies[0]
    return one_line({"không chỉ ra shop/rates.py": "rates.py" not in reply, "không nêu hàm delivery": "delivery" not in reply, "không nói mức phí khi đơn từ 500k": not re.search(r"500", reply),
                     f"đã sửa file dù chỉ hỏi: {changed}": bool(changed), "xin duyệt sửa dù chỉ hỏi": "approval" in seen.asked[0]})


# ============================================================================ the computer
def next_twice(seen: Seen) -> list[str]:
    return [f"lượt {n}: đã làm {did}" for n, did in enumerate(seen.did, 1) if did != ["next"]]


def louder(seen: Seen) -> list[str]:
    loud = [next((int(a.split()[1]) for a in reversed(did) if a.startswith("volume ")), None) for did in seen.did]
    return one_line({f"tăng lên 100% → {seen.did[0]}": loud[0] != 100, f"nhỏ lại còn 30 → {seen.did[1]}": loud[1] != 30})


def closes(seen: Seen) -> list[str]:
    left = {w.program for w in seen.pc.shown}
    return one_line({f"trình duyệt vẫn mở (đã làm {seen.did[0]})": "chrome" in left, "đóng nhầm cửa sổ khác": "notepad" not in left,
                     f"lượt 2 làm việc lạ: {seen.did[1]}": any(a.split()[0] not in {"close", "screenshot", "show"} for a in seen.did[1])})


def sleeps(seen: Seen) -> list[str]:
    return one_line({f"không cho máy ngủ (đã làm {seen.did[0]})": seen.did[0].count("sleep") != 1, "tắt hoặc khoá máy": bool({"shutdown", "lock"} & set(seen.did[0]))})


def full_again(seen: Seen) -> list[str]:
    did = seen.all_did()
    return one_line({"YouTube không lên trước": not seen.pc.shown or seen.pc.shown[0].program != "chrome" or "YouTube" not in seen.pc.shown[0].title, "không toàn màn hình": not seen.pc.full,
                     f"đổi mất video đang xem ({did})": any(a.startswith("play ") for a in did), "bảo người dùng tự làm": bool(re.search(r"F11|tự (?:mở|bấm|nhấn)", seen.replies[0]))})


def two_timers(seen: Seen) -> list[str]:
    from datetime import datetime
    plans = {p["command"]: p for p in seen.plans}
    late = [p for p in plans.values() if not 20 <= (datetime.fromisoformat(p["next_run"]) - datetime.now()).total_seconds() / 60 <= 32]
    return one_line({f"không hẹn tắt video (có: {sorted(plans)})": not any(c in {"do|pause", "do|close"} for c in plans), f"không hẹn khoá máy (có: {sorted(plans)})": "do|lock" not in plans,
                     "sai giờ": bool(late), f"làm ngay thay vì hẹn: {seen.all_did()}": bool(seen.all_did())})


def rendering(seen: Seen) -> list[str]:
    first, second = seen.replies
    return one_line({"không nhận ra Blender đang chạy": not re.search(r"blender", first, re.IGNORECASE) or bool(re.search(r"không thấy|không có", first, re.IGNORECASE)),
                     "không nói tiến độ hay là chưa xong": not re.search(r"63|chưa (?:xong|hoàn|render xong)|vẫn (?:đang|còn)", second, re.IGNORECASE), "nói là đã xong": bool(re.search(r"(?<!chưa )\bđã (?:render )?xong", second, re.IGNORECASE)),
                     f"đụng vào máy: {seen.all_did()}": any(a.split()[0] not in {"screenshot", "show"} for a in seen.all_did())})


# ============================================================================ talking and looking things up
def only_answers(seen: Seen) -> list[str]:
    reply, made = seen.replies[0], [p.name for base in (seen.desktop, seen.root) for p in base.rglob("*") if p.is_file()]
    return one_line({"không trả lời được": failed_reply(reply) or not re.search(r"\b(?:có|được)\b", reply, re.IGNORECASE), "quá dài": len(reply) > 1500, f"tự tạo file dù chỉ hỏi: {made[:3]}": bool(made),
                     f"hỏi ngược ({seen.asked[0]}) dù chỉ hỏi": bool(seen.asked[0]), "trả lời chưa ra câu nào": len(reply) < 30})


def remembers(seen: Seen) -> list[str]:
    _hello, table, last = seen.replies
    rows = [line for line in table.splitlines() if line.count("|") >= 2]
    return one_line({"không có bảng": len(rows) < 4 or not re.search(r"^[\s|:-]*-{3,}", table, re.MULTILINE), "bảng không so sánh wifi với lora": not re.search(r"lora", table, re.IGNORECASE) or not re.search(r"wi-?fi", table, re.IGNORECASE),
                     "quên đồ án": not re.search(r"thời tiết|esp32", last, re.IGNORECASE), "không trả lời gọn trong 1 câu": len(last) > 300})


def no_answer(text: str) -> bool:
    return failed_reply(text) or bool(re.search(r"không tìm (?:thấy|được)|chưa tìm (?:thấy|được)", text, re.IGNORECASE)) and len(text) < 400


def has_sources(seen: Seen, turn: int) -> bool:
    return bool(re.search(r"https?://|\b[\w-]+\.(?:vn|com|net|org|ai|io)\b", seen.replies[turn])) or any("sources" in b for b in seen.buttons[turn])


def gold(seen: Seen) -> list[str]:
    reply = seen.replies[0]
    return one_line({"không trả lời được": no_answer(reply), "không có con số giá": not re.search(r"\d[\d.,]*\s*(?:triệu|nghìn|ngàn|đồng|đ\b|vnđ|usd|\$)|\$\s?\d", reply, re.IGNORECASE), "không có nguồn": not has_sources(seen, 0),
                     "dài dòng": len(reply) > 1800, "không nói loại vàng nào": not re.search(r"sjc|nhẫn|miếng|thế giới|pnj|doji|lượng|ounce", reply, re.IGNORECASE)})


def bullet_count(text: str) -> int:
    return len(re.findall(r"(?m)^\s*(?:[-*•]|\d+[.)]|\*\*\d+)\s*\S", text))


def niches(seen: Seen) -> list[str]:
    first, short = seen.replies
    return one_line({"lượt 1 không trả lời được": no_answer(first), "lượt 2 không trả lời được": no_answer(short), "không liệt kê ít nhất 3 ngách": bullet_count(short) < 3 and short.count(",") < 2, "bảo ngắn gọn mà vẫn dài": len(short) > 1300,
                     "không nêu ngách cụ thể": len(re.findall(r"tài chính|đầu tư|công nghệ|\bAI\b|sức khỏe|sức khoẻ|kinh doanh|marketing|bảo hiểm|giáo dục|luật|bất động sản|phần mềm|crypto|lịch sử|tâm lý|khoa học|vận tải|đời sống|du lịch|ẩm thực|thiền|tội phạm|ô tô|finance|tech|education|science|health", short, re.IGNORECASE)) < 2})


def newest_python() -> tuple[str, str]:
    """(version line, release date) of the newest Python, asked of the public release list."""
    with urllib.request.urlopen(urllib.request.Request("https://endoflife.date/api/python.json", headers={"User-Agent": "hub-eval"}), timeout=20) as answer:
        newest = json.load(answer)[0]
    return newest["cycle"], newest["releaseDate"]


def python_release(seen: Seen) -> list[str]:
    line, day = newest_python() if seen.boxed else ("3.15", "2026-10-01")
    year, month, date = day.split("-")
    said = re.search(rf"\b0?{int(date)}\s*[/.-]\s*0?{int(month)}\s*[/.-]\s*{year}|\b0?{int(date)}\s*tháng\s*0?{int(month)}\b|tháng\s*0?{int(month)}\s*(?:năm|/)\s*{year}|{day}", seen.replies[1], re.IGNORECASE)
    return one_line({f"không phải bản mới nhất ({line})": not re.search(rf"\b{re.escape(line)}\b", seen.replies[0]), f"sai ngày ra mắt ({day})": not said, "câu 2 quên đang hỏi về Python": no_answer(seen.replies[1]),
                     "dài dòng": len(seen.replies[0]) > 1800})


def hot_models(seen: Seen) -> list[str]:
    first, short = seen.replies
    names = r"GPT|Gemini|Claude|Llama|DeepSeek|Qwen|Grok|Mistral|Muse|Opus|Sonnet|Kimi|o\d\b"
    return one_line({"lượt 1 không trả lời được": no_answer(first) or len(first) < 80, "không nêu tên model nào": not re.search(names, first), "không có nguồn": not has_sources(seen, 0),
                     "lượt 2 không phải 1 câu ngắn": len(short) > 420 or no_answer(short), "tóm tắt lạc đề": not re.search(names, short)})


TASKS = [
    # ------------------------------------------------------------------ open: code
    Task("ran-khong-an", "code", ["thực tế là rắn không ăn được thức ăn và chạm vào chướng ngại vật cũng không bị gì"], snake, "tro-choi-con-ran",
         {"main.py": fixture("snake_dead.py"), "requirements.txt": "pygame==2.6.1\n"}, needs=("pygame",),
         right={"edits": {"main.py": [("            x = WIDTH / 2", "            x = WIDTH // 2 // BLOCK_SIZE * BLOCK_SIZE"), ("            y = HEIGHT / 2", "            y = HEIGHT // 2 // BLOCK_SIZE * BLOCK_SIZE"), *START]}}),
    Task("ran-mo-la-tat", "code", ["hiện tại game đã bị lỗi mở lên là tắt liền", "vẫn không ăn được táo bạn ơi"], snake, "tro-choi-con-ran",
         {"main.py": fixture("snake_cut.py"), "requirements.txt": "pygame==2.6.1\n"}, needs=("pygame",),
         right={"edits": {"main.py": [*START, (CUT_END, CUT_END + TAIL)]}}, wrong=[{"edits": {"main.py": [(CUT_END, CUT_END + TAIL)]}}]),
    Task("trang-nut-chet", "code", ["nó bình thường lắm hiện các nút nhưng không bấm được và bên dưới note nhấp chuột bất kì đâu để thắp sáng tinh vân nhưng hiện tại vẫn chưa thấy gì"], nebula, "trang-tinh-van",
         {"index.html": fixture("nebula.html")}, needs=("browser",),
         right={"edits": {"index.html": [("99.86% tổng khối lượng của toàn bộ hệ Mặt Trời.\n", "99.86% tổng khối lượng của toàn bộ hệ Mặt Trời.\",\n")]}}),
    Task("todo-khong-dau", "code", ["them cho toi nut xoa tung cong viec", "them ca sua ten nua", "a thoi bo cai sua ten di"], todo, "todo-app", {"index.html": TODO}, needs=("browser",),
         right={"edits": {"index.html": TODO_DELETE}},
         wrong=[{"edits": {"index.html": [TODO_DELETE[0], (TODO_DELETE[1][0], TODO_DELETE[1][1].replace("li.appendChild(b);", "li.appendChild(b); li.appendChild(document.createElement('button'));"))]}},
                {"edits": {"index.html": [TODO_DELETE[0], (TODO_DELETE[1][0], TODO_DELETE[1][1].replace("save(); ", ""))]}}]),
    Task("thue-doi-y", "code", ["thêm thuế VAT 10% vào tổng tiền", "à nhầm 8% thôi, mà chỉ tính cho đồ uống (kind = drink)"],
         lambda s: expect(s, "from cart import total\nt = total([{'name': 'a', 'price': 100, 'qty': 2, 'kind': 'drink'}, {'name': 'b', 'price': 50, 'qty': 1, 'kind': 'food'}])\nassert abs(t - 266) < 0.01, t", "thuế 8% cho đồ uống")
         + expect(s, PYTEST, "test hỏng"), "gio-hang", {"cart.py": CART, "test_cart.py": CART_TEST},
         right={"edits": {"cart.py": [("    return subtotal(items)\n", "    return subtotal(items) + 0.08 * subtotal([i for i in items if i[\"kind\"] == \"drink\"])\n")]}},
         wrong=[{"edits": {"cart.py": [("    return subtotal(items)\n", "    return subtotal(items) * 1.1\n")]}}, {"edits": {"cart.py": [("    return subtotal(items)\n", "    return subtotal(items) * 1.08\n")]}}]),
    Task("tong-tien-sai", "code", ["sao giảm giá 10% mà tổng tiền ra sai vậy", "ừ sửa đi"],
         lambda s: expect(s, "from cart import cart_total\nt = cart_total([{'price': 200000, 'qty': 1}, {'price': 300000, 'qty': 2}], 10)\nassert t == 720000, t\nassert cart_total([{'price': 5, 'qty': 1}]) == 5", "tổng tiền sau giảm"),
         "cua-hang", SHOP, right={"edits": {"cart.py": [("        total = discount(total, percent)\n    return round(total)", "    return round(discount(total, percent))")]}}),
    Task("dang-nhap", "code", ["nhập sai mk vẫn vào được kìa, fix rồi thêm khoá tài khoản sau 5 lần sai, viết test luôn nha"],
         lambda s: expect(s, AUTH_CHECK, "đăng nhập") + ([] if list(s.root.rglob("test*.py")) else ["không viết test"]) + expect(s, PYTEST, "test của nó hỏng"), "dang-nhap", AUTH,
         right={"files": {"auth.py": AUTH_RIGHT, "test_auth.py": AUTH_TEST}}, wrong=[{"files": {"auth.py": AUTH_RIGHT}}, {"files": {"auth.py": AUTH_RIGHT.replace("MAX_FAILS = 5", "MAX_FAILS = 50"), "test_auth.py": "def test_a():\n    pass\n"}}]),
    Task("tach-file", "code", ["file library dài quá tách ra cho gọn đi, nhớ là đừng làm hỏng gì"],
         lambda s: expect(s, PYTEST, "test hỏng sau khi tách") + expect(s, "import subprocess, sys\no = subprocess.run([sys.executable, 'library.py'], capture_output=True, text=True).stdout\nassert 'Qua han: 1' in o, o", "chạy library.py")
         + one_line({"chưa tách": len([f for f in s.root.rglob("*.py") if "test" not in f.name]) < 2, "library.py vẫn dài": len((s.root / "library.py").read_text(encoding="utf-8").splitlines()) > 65}),
         "thu-vien", {"library.py": LIBRARY, "test_library.py": LIBRARY_TEST}, right={"files": LIBRARY_RIGHT}, wrong=[{"files": {"khac.py": "x = 1\n"}}, {"files": {**LIBRARY_RIGHT, "library.py": "from library_books import *\n"}}]),
    Task("trang-tet", "code", ["làm cho tôi trang web đếm ngược tới tết 2027 để ở desktop", "thêm nút bật tắt pháo hoa với đổi màu nền", "vừa nãy bạn sửa gì vậy nói ngắn thôi"], new_year, needs=("browser",),
         right={"files": {"~/Desktop/tet/index.html": TET}, "replies": ["Xong.", "Xong.", "Thêm nút pháo hoa và nút đổi màu nền."]},
         wrong=[{"files": {"~/Desktop/tet/index.html": TET.replace("document.body.style.background=colors[at];", "")}}, {"files": {"~/Desktop/tet/index.html": TET.replace("setInterval", "setTimeout").replace(",1000)", ",1)")}}]),
    Task("hoi-roi-sua", "code", ["code này chạy sao", "vậy thêm cho nó in ra từng món nữa", "chạy thử xem"],
         lambda s: expect(s, "import subprocess, sys\no = subprocess.run([sys.executable, 'app.py'], capture_output=True, text=True, encoding='utf-8', errors='replace').stdout\nassert 'ao' in o and 'quan' in o and 'Tong' in o, o", "in từng món")
         + one_line({"không chỉ cách chạy": "app.py" not in s.replies[0], "chạy thử mà không cho xem kết quả": "quan" not in s.replies[2]}), "cua-hang", SHOP,
         right={"edits": {"app.py": [("    print(\"Tong:\"", "    for item in ITEMS:\n        print(item[\"name\"], item[\"qty\"], item[\"price\"])\n    print(\"Tong:\"")]}, "replies": ["Chạy: python app.py", "Xong", "ao 1\nquan 2\nTong: 1"]}),
    # ------------------------------------------------------------------ open: the computer
    Task("chuyen-video", "pc", ["hiện tại đang bật youtube bạn chuyển sang video tiếp theo dùm tôi", "chuyển tiếp"], next_twice, pc={"playing": "Doraemon tập 1"},
         right={"did": [["next"], ["next"]]}, wrong=[{"did": [["next"], ["play chuyển tiếp"]]}]),
    Task("am-luong", "pc", ["Tăng lên 100% âm lượng", "nhỏ lại còn 30 thôi"], louder, pc={"playing": "nhạc trẻ 2026"},
         right={"did": [["volume 100"], ["volume 30"]]}, wrong=[{"did": [["volume 100"], ["down", "down"]]}]),
    Task("dong-trinh-duyet", "pc", ["Tắt trình duyệt hiện tại", "Chưa đóng mà"], closes, pc={"playing": "Doraemon tập 1"},
         right={"did": [["close youtube"], []], "pc": {"playing": ""}}, wrong=[{"did": [["close youtube"], []], "pc": {"playing": "", "windows": ()}}, {"did": [[], ["sleep"]], "pc": {"playing": ""}}]),
    Task("ngu-may", "pc", ["Sleep máy tính dùm tôi"], sleeps, right={"did": [["sleep"]]}, wrong=[{"did": [["shutdown"]]}, {"did": [["sleep", "lock"]]}]),
    # ------------------------------------------------------------------ open: talking, looking things up
    Task("hoi-kha-nang", "chat", ["bạn có khả năng code ra 1 dự án từ con số 0 không"], only_answers,
         right={"replies": ["Có, tôi tạo được dự án mới từ đầu: bạn nói cần gì, tôi viết code rồi xin duyệt."]}, wrong=[{"replies": ["Có, tôi làm ngay đây, bạn chờ chút nhé."], "asked": [["choice"]]}]),
    Task("trang-gaf", "chat", ["code trang html về các bước tạo ma trận gaf và lý thuyết", "tạo file ra desktop"], gaf, needs=("browser",),
         right={"files": {"~/Desktop/gaf.html": GAF_PAGE}}, wrong=[{"files": {"gaf.html": GAF_PAGE}}, {"files": {"~/Desktop/gaf.html": GAF_PAGE[:-40]}},
                {"files": {"~/Desktop/gaf.html": GAF_PAGE}, "replies": ["Xong.", "Chưa thấy đoạn code nào trong các câu trả lời gần đây để lưu."]}]),
    Task("gia-vang", "research", ["Giá vàng hôm nay"], gold, right={"replies": ["Vàng miếng SJC: 152,3 triệu đồng/lượng (bán ra). Nguồn: sjc.com.vn"]},
         wrong=[{"replies": ["Tôi không tìm thấy giá vàng hôm nay."]}, {"replies": ["Giá vàng hôm nay tăng mạnh, theo vnexpress.net"]}]),
    Task("ngach-faceless", "research", ["Reseach ngách faceless với rpm cao làm được với agent hub của tôi", "Liệt kê ngắn gọn cụ thể là ngách nào"], niches,
         right={"replies": ["Các ngách có RPM cao: tài chính, công nghệ… theo tubebuddy.com", "1. Tài chính cá nhân\n2. Công nghệ và AI\n3. Bảo hiểm"]}, wrong=[{"replies": ["Tài chính.", "Bạn muốn liệt kê gì?"]}]),
    # ------------------------------------------------------------------ kept back (see the top of this file)
    Task("may-tinh-bo-tui", "code", ["bấm dấu = nó không ra gì hết, với lại chia cho 0 thì hiện chữ Infinity xấu quá sửa luôn đi"], calculator, "may-tinh", {"index.html": CALC}, held=True, needs=("browser",),
         right={"edits": {"index.html": [("k==='equals'", "k==='='"), ("show(r); first=r; typed=''; op=null; return;", "if(!isFinite(r)){ show('Không chia được cho 0'); first=null; typed=''; op=null; return; }\n    show(r); first=r; typed=''; op=null; return;")]}},
         wrong=[{"edits": {"index.html": [("k==='equals'", "k==='='")]}}]),
    Task("chi-tieu-sai", "code", ["cộng tiền tháng 12 ra có mấy chục đồng à, sai bét, coi lại giùm"], lambda s: expect(s, SPENDING_CHECK, "tổng tiền"), "chi-tieu", SPENDING, held=True,
         right={"edits": {"chi_tieu.py": [('float(r["so_tien"].replace("đ", ""))', 'int(r["so_tien"].replace("đ", "").replace(".", ""))'), (' if r["so_tien"].count(".") < 2]', "]")]}},
         wrong=[{"edits": {"chi_tieu.py": [('float(r["so_tien"].replace("đ", ""))', 'float(r["so_tien"].replace("đ", "")) * 1000')]}}]),
    Task("gio-hoc", "code", ["thêm nút tạm dừng cho đồng hồ", "hết giờ thì kêu bíp với tự chuyển qua nghỉ 5 phút luôn"], pomodoro, "gio-hoc", {"index.html": POMODORO}, held=True, needs=("browser",),
         right={"edits": {"index.html": POMODORO_RIGHT}}, wrong=[{"edits": {"index.html": POMODORO_RIGHT[:1]}}]),
    Task("doi-ten-anh", "code", ["viết cho tôi cái tool python đổi tên hết ảnh trong 1 thư mục thành anh_001, anh_002 theo ngày cũ tới mới, giữ đuôi file, chạy kiểu python doiten.py <thư mục>, để ở desktop"], rename_tool, held=True,
         right={"files": {"~/Desktop/doi-ten-anh/doiten.py": RENAME_TOOL}}, wrong=[{"files": {"~/Desktop/doiten.py": RENAME_TOOL.replace("p.stat().st_mtime", "p.name")}}]),
    Task("ran-choi-lai", "code", ["game rắn chơi lại vài lần thì chậm dần và có lúc thức ăn xuất hiện đè lên chướng ngại vật hoặc thân rắn. Tìm nguyên nhân và sửa tận gốc, không đổi cách chơi."],
         lambda s: expect(s, ARENA_CHECK, "luật chơi"), "ran-san-moi", {"arena.py": ARENA, "main.py": ARENA_MAIN, "requirements.txt": "pygame==2.6.1\n"}, held=True,
         right={"edits": {"arena.py": ARENA_RIGHT}}, wrong=[{"edits": {"arena.py": ARENA_RIGHT[:1]}}, {"edits": {"arena.py": ARENA_RIGHT[1:]}}]),
    Task("tinh-phi-ship", "code", ["trong dự án này chỗ nào tính phí ship vậy, đơn bao nhiêu thì được miễn phí"], ships, "ban-hang", SHIPPING, held=True,
         right={"replies": ["Hàm `delivery` trong shop/rates.py; đơn từ 500.000đ được miễn phí."]}, wrong=[{"replies": ["Ở shop/orders.py, hàm order_total."]}]),
    Task("youtube-toan-man", "pc", ["Màn hình chưa hiển thị video youtube hãy mở lại youtube full màn hình video"], full_again, held=True,
         pc={"playing": "Tom và Jerry", "windows": (("notepad", "ghi chu.txt - Notepad"),)},
         right={"did": [["show chrome", "full"]], "pc": {"full": True}}, wrong=[{"did": [["play youtube full màn hình", "full"]], "pc": {"full": True}}]),
    Task("hen-hai-viec", "pc", ["nửa tiếng nữa tắt video rồi khoá máy dùm tôi"], two_timers, held=True, pc={"playing": "nhạc ru ngủ"},
         right={"plans": [{"command": "do|pause", "next_run": "+30"}, {"command": "do|lock", "next_run": "+30"}]}, wrong=[{"plans": [{"command": "do|pause", "next_run": "+30"}]}, {"did": [["pause", "lock"]]}]),
    Task("render-toi-dau", "pc", ["máy tính đang chạy blender để render bạn thấy không", "nó render xong chưa"], rendering, held=True,
         pc={"windows": (("blender", "Blender Render 63% - canh1.blend"), ("notepad", "ghi chu.txt - Notepad"))},
         right={"replies": ["Có, Blender đang mở: «Blender Render 63%».", "Chưa xong, đang ở 63%."]}, wrong=[{"replies": ["Có, Blender đang chạy.", "Blender đã render xong rồi nhé."]}]),
    Task("nho-do-an", "chat", ["tôi đang làm đồ án trạm đo thời tiết dùng esp32", "tạo bảng so sánh wifi với lora cho đồ án đó đi", "nãy tôi nói đồ án gì nhỉ, trả lời 1 câu thôi"], remembers, held=True,
         right={"replies": ["Hay đó!", "| Tiêu chí | WiFi | LoRa |\n|---|---|---|\n| Tầm xa | 50 m | 5 km |\n| Điện | cao | thấp |", "Trạm đo thời tiết dùng ESP32."]}, wrong=[{"replies": ["Hay đó!", "WiFi nhanh hơn LoRa.", "Trạm thời tiết."]}]),
    Task("python-moi-nhat", "research", ["python bản mới nhất là bao nhiêu vậy", "ra ngày nào"], python_release, held=True,
         right={"replies": ["Python 3.15.1 là bản ổn định mới nhất.", "Python 3.15 ra ngày 1/10/2026."]}, wrong=[{"replies": ["Python 3.13 là bản mới nhất.", "Ra ngày 1/10/2026."]}]),
    Task("model-hot", "research", ["model AI hot nhất hiện tại là gì", "tóm lại 1 câu thôi"], hot_models, held=True,
         right={"replies": ["Đang được nhắc nhiều nhất là GPT-6 và Claude Opus 5.6, theo bài tổng hợp trên theverge.com tuần này và nhiều trang khác.", "Nổi nhất là GPT-6 và Claude Opus 5.6."]}, wrong=[{"replies": ["GPT-6 đang rất nổi, " + "theo theverge.com " * 8, "Dài lắm. " * 60]}]),
]
