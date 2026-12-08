"""Generate benchmarks/code_tasks_hard.json: tasks where Python's own context gathering is NOT enough.

What makes them hard (on purpose):
* projects larger than the default context budget (max_context_chars=24000): filler modules that look
  real push the relevant file out of the first prompt;
* requests in Vietnamese that share no identifier with the code (keyword search finds nothing);
* a bug that only shows when the tests run (the request says nothing else);
* a decoy: a deprecated module with the same function name;
* a change that has to reach 4 files, or 8 call sites spread over the project.

Run:  python benchmarks/build_hard_tasks.py   (then: hub-eval --hard --check-tasks)
"""
from __future__ import annotations

import json
from pathlib import Path

OUT = Path(__file__).with_name("code_tasks_hard.json")

FILLER_TOPICS = [
    "audit", "billing", "catalog", "customers", "discounts", "emails", "exports", "forecast", "imports",
    "invoices", "metrics", "notifications", "orders", "payments", "permissions", "returns_policy",
    "scheduler", "search_index", "shipping", "suppliers", "taxes", "templates", "users", "webhooks",
]


def camel(name: str) -> str:
    return "".join(part.capitalize() for part in name.split("_"))


def filler(topic: str) -> str:
    """A plausible ~3 KB module: classes, helpers, docstrings. Compiles, imports nothing from the project."""
    c = camel(topic)
    return f'''"""{c} helpers: building, validating and summarizing {topic.replace("_", " ")} records."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

MAX_BATCH = 500
DEFAULT_TAGS = ("{topic}", "core")


@dataclass
class {c}Record:
    key: str
    value: float = 0.0
    tags: list[str] = field(default_factory=lambda: list(DEFAULT_TAGS))
    active: bool = True

    def scaled(self, factor: float) -> float:
        """Value multiplied by factor (negative factors are rejected)."""
        if factor < 0:
            raise ValueError("factor must be >= 0")
        return self.value * factor

    def label(self) -> str:
        state = "on" if self.active else "off"
        return f"{{self.key}}:{{state}}"


def build_{topic}(rows: list[dict]) -> list[{c}Record]:
    """Turn raw rows into records, skipping rows without a key."""
    records = []
    for row in rows[:MAX_BATCH]:
        key = str(row.get("key", "")).strip()
        if not key:
            logger.debug("skip row without key: %r", row)
            continue
        records.append({c}Record(key, float(row.get("value", 0) or 0), list(row.get("tags", DEFAULT_TAGS))))
    return records


def validate_{topic}(records: list[{c}Record]) -> list[str]:
    """Human-readable problems; empty list when everything is fine."""
    problems = []
    seen = set()
    for record in records:
        if record.key in seen:
            problems.append(f"duplicate key {{record.key}}")
        seen.add(record.key)
        if record.value < 0:
            problems.append(f"negative value for {{record.key}}")
    return problems


def summarize_{topic}(records: list[{c}Record]) -> dict:
    active = [r for r in records if r.active]
    total = sum(r.value for r in active)
    return {{"count": len(records), "active": len(active), "total": round(total, 2),
            "average": round(total / len(active), 2) if active else 0.0}}


def group_{topic}_by_tag(records: list[{c}Record]) -> dict[str, list[str]]:
    groups: dict[str, list[str]] = {{}}
    for record in records:
        for tag in record.tags:
            groups.setdefault(tag, []).append(record.key)
    return {{tag: sorted(keys) for tag, keys in sorted(groups.items())}}


def deactivate_{topic}(records: list[{c}Record], keys: set[str]) -> int:
    changed = 0
    for record in records:
        if record.key in keys and record.active:
            record.active = False
            changed += 1
    return changed
'''


def fillers(package: str, topics: list[str]) -> dict[str, str]:
    files = {f"{package}/{t}.py": filler(t) for t in topics}
    files[f"{package}/__init__.py"] = ""
    return files


tasks = []

# --------------------------------------------------------------------------- 1. bug deep in a large project
LEDGER = '''"""Stock movements and balances."""
from dataclasses import dataclass


@dataclass
class Movement:
    sku: str
    qty: int
    kind: str  # "in" = nhập kho, "out" = xuất bán, "return" = khách trả lại


def balance(movements: list[Movement], sku: str) -> int:
    total = 0
    for m in movements:
        if m.sku != sku:
            continue
        if m.kind == "in":
            total += m.qty
        else:
            total -= m.qty
    return total
'''
LEDGER_FIXED = LEDGER.replace('        if m.kind == "in":\n            total += m.qty\n        else:\n            total -= m.qty',
                              '        if m.kind in ("in", "return"):\n            total += m.qty\n        elif m.kind == "out":\n            total -= m.qty')
SALES = '''"""Revenue report: a customer return is a refund (negative revenue)."""
from inventory.stock.ledger import Movement


def sales_total(movements: list[Movement], prices: dict[str, float]) -> float:
    total = 0.0
    for m in movements:
        if m.kind == "out":
            total += m.qty * prices[m.sku]
        elif m.kind == "return":
            total -= m.qty * prices[m.sku]
    return round(total, 2)
'''
tasks.append({
    "id": "hard-bug-deep-in-large-project",
    "tags": ["hard", "debug", "explore", "large"],
    "request": "Báo cáo tồn kho đang sai: hàng khách trả lại bị trừ khỏi tồn kho thay vì được cộng lại. Sửa lỗi này.",
    "files": {
        **fillers("inventory/services", FILLER_TOPICS[:14]),
        "inventory/__init__.py": "",
        "inventory/stock/__init__.py": "",
        "inventory/stock/ledger.py": LEDGER,
        "inventory/reports/__init__.py": "",
        "inventory/reports/stock_report.py": ('from inventory.stock.ledger import balance\n\n\n'
                                              'def stock_report(movements, skus):\n'
                                              '    return {sku: balance(movements, sku) for sku in skus}\n'),
        "inventory/reports/sales_report.py": SALES,
        "tests/test_reports.py": ('from inventory.reports.stock_report import stock_report\n'
                                  'from inventory.stock.ledger import Movement\n\n\n'
                                  'def test_in_and_out():\n'
                                  '    moves = [Movement("A", 10, "in"), Movement("A", 3, "out")]\n'
                                  '    assert stock_report(moves, ["A"]) == {"A": 7}\n'),
    },
    "reference": {"inventory/stock/ledger.py": LEDGER_FIXED},
    "hidden_tests": {"tests/test_eval_hidden.py": (
        'from inventory.reports.sales_report import sales_total\n'
        'from inventory.reports.stock_report import stock_report\n'
        'from inventory.stock.ledger import Movement\n\n'
        'MOVES = [Movement("A", 10, "in"), Movement("A", 3, "out"), Movement("A", 2, "return"), Movement("B", 5, "in")]\n\n\n'
        'def test_returns_are_added_back():\n'
        '    assert stock_report(MOVES, ["A", "B"]) == {"A": 9, "B": 5}\n\n\n'
        'def test_revenue_still_counts_returns_as_refunds():\n'
        '    assert sales_total(MOVES, {"A": 10.0, "B": 1.0}) == 10.0\n')},
})

# --------------------------------------------------------------------------- 2. feature across 4 files
MODELS = 'from dataclasses import dataclass\n\n\n@dataclass\nclass Task:\n    id: int\n    title: str\n    done: bool = False\n'
STORAGE = ('import json\nfrom pathlib import Path\n\nfrom todo.models import Task\n\n\n'
           'def save(tasks, path):\n'
           '    data = [{"id": t.id, "title": t.title, "done": t.done} for t in tasks]\n'
           '    Path(path).write_text(json.dumps(data), encoding="utf-8")\n\n\n'
           'def load(path):\n'
           '    data = json.loads(Path(path).read_text(encoding="utf-8"))\n'
           '    return [Task(id=d["id"], title=d["title"], done=d.get("done", False)) for d in data]\n')
SERVICE = ('from todo.models import Task\n\n\n'
           'class TaskService:\n'
           '    def __init__(self):\n        self.tasks = []\n        self._next = 1\n\n'
           '    def create_task(self, title):\n'
           '        task = Task(id=self._next, title=title)\n        self._next += 1\n        self.tasks.append(task)\n        return task\n\n'
           '    def list_tasks(self):\n        return sorted(self.tasks, key=lambda t: t.id)\n')
CLI = ('def format_task(task):\n    mark = "x" if task.done else " "\n    return f"[{mark}] {task.title}"\n\n\n'
       'def render(tasks):\n    return "\\n".join(format_task(t) for t in tasks)\n')
tasks.append({
    "id": "hard-feature-across-4-files",
    "tags": ["hard", "multi-file", "large"],
    "request": ("Thêm độ ưu tiên cho task: thuộc tính priority (số nguyên 1–3, mặc định 2). create_task nhận thêm "
                "priority; lưu vào file và đọc lại được (file cũ không có priority thì coi là 2); list_tasks sắp xếp "
                "theo priority tăng dần rồi theo id; dòng hiển thị có thêm [P<priority>] trước tiêu đề, "
                "ví dụ \"[ ] [P1] Mua sữa\"."),
    "files": {
        **fillers("todo/extras", FILLER_TOPICS[4:16]),
        "todo/__init__.py": "",
        "todo/models.py": MODELS,
        "todo/storage.py": STORAGE,
        "todo/service.py": SERVICE,
        "todo/cli.py": CLI,
        "tests/test_todo.py": ('from todo.service import TaskService\n\n\n'
                               'def test_create():\n    s = TaskService()\n    assert s.create_task("a").id == 1\n'),
    },
    "reference": {
        "todo/models.py": MODELS + "    priority: int = 2\n",
        "todo/storage.py": STORAGE.replace('"done": t.done}', '"done": t.done, "priority": t.priority}').replace(
            'done=d.get("done", False))', 'done=d.get("done", False), priority=d.get("priority", 2))'),
        "todo/service.py": SERVICE.replace("def create_task(self, title):", "def create_task(self, title, priority=2):").replace(
            "Task(id=self._next, title=title)", "Task(id=self._next, title=title, priority=priority)").replace(
            "key=lambda t: t.id)", "key=lambda t: (t.priority, t.id))"),
        "todo/cli.py": CLI.replace('f"[{mark}] {task.title}"', 'f"[{mark}] [P{task.priority}] {task.title}"'),
    },
    "hidden_tests": {"tests/test_eval_hidden.py": (
        'import json\n\nfrom todo.cli import format_task\nfrom todo.models import Task\nfrom todo.service import TaskService\n'
        'from todo.storage import load, save\n\n\n'
        'def test_sorted_by_priority_then_id():\n'
        '    s = TaskService()\n    s.create_task("a", priority=3)\n    s.create_task("b")\n    s.create_task("c", priority=1)\n'
        '    s.create_task("d", priority=1)\n'
        '    assert [t.title for t in s.list_tasks()] == ["c", "d", "b", "a"]\n\n\n'
        'def test_storage_round_trip_and_old_files(tmp_path):\n'
        '    path = tmp_path / "t.json"\n    save([Task(1, "x", priority=1)], path)\n    assert load(path)[0].priority == 1\n'
        '    path.write_text(json.dumps([{"id": 1, "title": "old"}]), encoding="utf-8")\n    assert load(path)[0].priority == 2\n\n\n'
        'def test_format():\n'
        '    assert format_task(Task(1, "Mua sữa", priority=1)) == "[ ] [P1] Mua sữa"\n'
        '    assert format_task(Task(2, "x", done=True)) == "[x] [P2] x"\n')},
})

# --------------------------------------------------------------------------- 3. only the tests show the bug
DURATION = ('import re\n\n_PART = re.compile(r"(\\d+)([hms])")\n_FACTOR = {"h": 360, "m": 60, "s": 1}\n\n\n'
            'def parse_duration(text: str) -> int:\n'
            '    """"1h30m" -> 5400 seconds."""\n'
            '    total = 0\n'
            '    for value, unit in _PART.findall(text.strip().lower()):\n'
            '        total += int(value) * _FACTOR[unit]\n'
            '    return total\n')
tasks.append({
    "id": "hard-only-tests-show-the-bug",
    "tags": ["hard", "debug", "explore", "large"],
    "request": "Chạy pytest đang có test fail. Tìm nguyên nhân và sửa trong code (không sửa test).",
    "files": {
        **fillers("timekit/helpers", FILLER_TOPICS[8:22]),
        "timekit/__init__.py": "",
        "timekit/units/__init__.py": "",
        "timekit/units/duration.py": DURATION,
        "timekit/schedule.py": ('from timekit.units.duration import parse_duration\n\n\n'
                                'def next_run(start: int, every: str) -> int:\n    return start + parse_duration(every)\n'),
        "tests/test_schedule.py": ('from timekit.schedule import next_run\n\n\n'
                                   'def test_every_ninety_minutes():\n    assert next_run(0, "1h30m") == 5400\n'),
    },
    "reference": {"timekit/units/duration.py": DURATION.replace('"h": 360', '"h": 3600')},
    "hidden_tests": {"tests/test_eval_hidden.py": (
        'from timekit.units.duration import parse_duration\n\n\n'
        'def test_units():\n    assert parse_duration("2h") == 7200\n    assert parse_duration("45s") == 45\n'
        '    assert parse_duration("1h1m1s") == 3661\n')},
})

# --------------------------------------------------------------------------- 4. decoy with the same name
LEGACY = ('"""DEPRECATED: date formatting of the old PDF export (still used by archived reports)."""\n\n\n'
          'def format_date(d):\n    return d.strftime("%m/%d/%Y")\n')
OUTPUT_FMT = ('def format_date(d):\n    return d.strftime("%m/%d/%Y")\n\n\n'
              'def format_amount(x: float) -> str:\n    return f"{x:,.2f}"\n')
tasks.append({
    "id": "hard-decoy-same-function-name",
    "tags": ["hard", "explore", "large"],
    "request": "File CSV xuất ra đang ghi ngày dạng 03/05/2024 (tháng/ngày/năm). Đổi sang dạng 2024-03-05.",
    "files": {
        **fillers("app/domain", FILLER_TOPICS[:12]),
        "app/__init__.py": "",
        "app/legacy/__init__.py": "",
        "app/legacy/formatter.py": LEGACY,
        "app/output/__init__.py": "",
        "app/output/formatter.py": OUTPUT_FMT,
        "app/output/csv_export.py": ('import csv\nimport io\n\nfrom app.output.formatter import format_amount, format_date\n\n\n'
                                     'def export_csv(rows):\n    buf = io.StringIO()\n'
                                     '    writer = csv.writer(buf, lineterminator="\\n")\n    writer.writerow(["date", "amount"])\n'
                                     '    for row in rows:\n'
                                     '        writer.writerow([format_date(row["date"]), format_amount(row["amount"])])\n'
                                     '    return buf.getvalue()\n'),
        "tests/test_export.py": ('import datetime\n\nfrom app.output.csv_export import export_csv\n\n\n'
                                 'def test_amount():\n'
                                 '    out = export_csv([{"date": datetime.date(2024, 3, 5), "amount": 1234.5}])\n'
                                 '    assert "1,234.50" in out\n'),
    },
    "reference": {"app/output/formatter.py": OUTPUT_FMT.replace('d.strftime("%m/%d/%Y")', 'd.strftime("%Y-%m-%d")', 1)},
    "hidden_tests": {"tests/test_eval_hidden.py": (
        'import datetime\n\nfrom app.legacy.formatter import format_date as legacy_format\n'
        'from app.output.csv_export import export_csv\n\n\n'
        'def test_csv_iso_date():\n'
        '    out = export_csv([{"date": datetime.date(2024, 3, 5), "amount": 1}])\n'
        '    assert out.splitlines()[1].startswith("2024-03-05,")\n\n\n'
        'def test_archived_pdf_format_untouched():\n'
        '    assert legacy_format(datetime.date(2024, 3, 5)) == "03/05/2024"\n')},
})

# --------------------------------------------------------------------------- 5. rename spread over 8 call sites
SETTINGS = ('DEFAULTS = {"db_url": "sqlite:///app.db", "debug": False}\n\n\n'
            'def load_settings(overrides=None) -> dict:\n'
            '    settings = dict(DEFAULTS)\n    settings.update(overrides or {})\n    return settings\n')
SETTINGS_FIXED = ('DEFAULTS = {"database_url": "sqlite:///app.db", "debug": False}\n\n\n'
                  'def load_settings(overrides=None) -> dict:\n'
                  '    settings = dict(DEFAULTS)\n    overrides = dict(overrides or {})\n'
                  '    if "db_url" in overrides:  # old configuration files\n'
                  '        overrides.setdefault("database_url", overrides.pop("db_url"))\n'
                  '    settings.update(overrides)\n    return settings\n')
SITES = {
    "jobs/cleanup.py": ("cleanup_target", 'settings["db_url"]', 'return f"cleanup on {url}"'),
    "jobs/backup.py": ("backup_target", 'settings.get("db_url")', 'return f"backup of {url}"'),
    "api/health.py": ("health", 'settings["db_url"]', 'return {"db": url, "ok": True}'),
    "api/admin.py": ("admin_info", 'settings["db_url"]', 'return f"admin -> {url}"'),
    "workers/sync.py": ("sync_source", 'settings.get("db_url", "")', 'return url.split("://")[0] + "://" + url.split("://")[-1]'),
    "workers/reindex.py": ("reindex_url", 'settings["db_url"]', 'return url'),
    "cli/doctor.py": ("doctor_line", 'settings["db_url"]', 'return f"database: {url}"'),
    "cli/migrate.py": ("migrate_cmd", 'settings["db_url"]', 'return ["alembic", "-x", f"url={url}", "upgrade", "head"]'),
}


def site(fn: str, access: str, ret: str) -> str:
    return (f'from app.settings import load_settings\n\n\n'
            f'def {fn}(overrides=None):\n    settings = load_settings(overrides)\n    url = {access}\n    {ret}\n')


site_files = {f"app/{rel}": site(*spec) for rel, spec in SITES.items()}
pkg_inits = {f"app/{d}/__init__.py": "" for d in ("jobs", "api", "workers", "cli")}
tasks.append({
    "id": "hard-rename-config-key-everywhere",
    "tags": ["hard", "refactor", "explore", "large"],
    "request": ("Đổi tên khoá cấu hình db_url thành database_url trong toàn bộ dự án. Cấu hình cũ truyền vào "
                "db_url vẫn phải chạy (tự chuyển sang database_url)."),
    "files": {
        **fillers("app/domain", FILLER_TOPICS[10:24]),
        "app/__init__.py": "",
        **pkg_inits,
        "app/settings.py": SETTINGS,
        **site_files,
        "tests/test_settings.py": ('from app.settings import load_settings\n\n\n'
                                   'def test_debug_default():\n    assert load_settings()["debug"] is False\n'),
    },
    "reference": {"app/settings.py": SETTINGS_FIXED,
                  **{k: v.replace('"db_url"', '"database_url"') for k, v in site_files.items()}},
    "hidden_tests": {"tests/test_eval_hidden.py": (
        'import importlib\nfrom pathlib import Path\n\nfrom app.settings import load_settings\n\n'
        f'SITES = {json.dumps({rel[:-3].replace("/", "."): spec[0] for rel, spec in SITES.items()})}\n\n\n'
        'def test_new_key_and_old_configs():\n'
        '    assert load_settings()["database_url"] == "sqlite:///app.db" and "db_url" not in load_settings()\n'
        '    assert load_settings({"db_url": "pg://old"})["database_url"] == "pg://old"\n\n\n'
        'def test_every_call_site_uses_the_new_key():\n'
        '    for module, fn in SITES.items():\n'
        '        result = getattr(importlib.import_module("app." + module), fn)({"database_url": "pg://new"})\n'
        '        assert "pg://new" in str(result), module\n\n\n'
        'def test_old_key_only_left_in_settings_migration():\n'
        '    for path in Path("app").rglob("*.py"):\n'
        '        if path.name != "settings.py":\n'
        '            assert "db_url" not in path.read_text(encoding="utf-8"), path\n')},
})

if __name__ == "__main__":
    OUT.write_text(json.dumps({"version": 1, "tasks": tasks}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    sizes = {t["id"]: sum(len(v) for v in t["files"].values()) for t in tasks}
    print(f"{len(tasks)} tasks -> {OUT.name}")
    for task_id, size in sizes.items():
        print(f"  {task_id:<36} {size:>7,} ký tự code")
