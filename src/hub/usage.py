"""Usage accounting for the free Gemini tier: ledger, rate limits, cache and egress log.

* ``UsageLedger``   — one SQLite row per LLM call (agent, model, tokens, cached) so
  ``/usage`` can show today's requests/tokens and the limiter can enforce RPD.
* ``RateLimiter``   — per-model RPM/TPM/RPD from ``HUB_LIMITS``; waits briefly
  instead of failing over, and never guesses limits that were not configured.
* ``TTLCache``      — tiny SQLite key/value store with expiry (LLM answers, fetched
  pages, search results).
* ``record_turn``   — one row per answered turn: how it was routed (forced/keyword/chat…), whether chat
  handed it to another agent, requests, tokens and seconds (``/usage routes``; off with HUB_TURN_LOG=false).
* ``log_egress``    — JSONL record of every request that left the machine: sizes,
  token counts and redaction counts, plus the redacted prompt when
  ``HUB_EGRESS_LOG_FULL=true``.

Quota days follow Google's reset at midnight Pacific time.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import time
from collections import deque
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .faults import swallowed
from .memory.store import data_dir


# --------------------------------------------------------------------------- time
def _pacific_now() -> datetime:
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("America/Los_Angeles"))
    except Exception:          # Windows without tzdata: PST is a safe approximation
        swallowed()
        return datetime.now(timezone(timedelta(hours=-8)))


def quota_day() -> str:
    return _pacific_now().date().isoformat()


def seconds_until_quota_reset() -> int:
    now = _pacific_now()
    tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=5, microsecond=0)
    return max(60, int((tomorrow - now).total_seconds()))


def estimate_tokens(text: str) -> int:
    """Rough token estimate (Gemini ≈ 4 chars/token for English, fewer for Vietnamese)."""
    return max(1, len(text or "") // 3)


def _flag(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


# --------------------------------------------------------------------------- ledger
# Columns added after the first release: `CREATE TABLE IF NOT EXISTS` keeps an older table as it was, and an
# INSERT naming a missing column fails (record_turn swallowed that error: the turns log stayed empty).
TURN_COLUMNS = {"interface": "TEXT", "source": "TEXT", "first_agent": "TEXT", "handoff": "TEXT", "agent": "TEXT",
                "requests": "INTEGER", "cached": "INTEGER", "input_tokens": "INTEGER", "output_tokens": "INTEGER",
                "seconds": "REAL", "words": "TEXT", "paused": "INTEGER DEFAULT 0"}

# seconds: how long the model took; problem: why the call was no use ("" = it was fine)
CALL_COLUMNS = {"seconds": "REAL", "problem": "TEXT DEFAULT ''"}


def _add_missing_columns(db, table: str, columns: dict[str, str]) -> None:
    have = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
    for name, kind in columns.items():
        if name not in have:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")


class UsageLedger:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else data_dir() / "usage.sqlite3"
        with closing(self._connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS calls (id INTEGER PRIMARY KEY, ts REAL NOT NULL, day TEXT NOT NULL, "
                "agent TEXT, model TEXT, input_tokens INTEGER, output_tokens INTEGER, cached INTEGER DEFAULT 0, "
                "ok INTEGER DEFAULT 1)")
            _add_missing_columns(db, "calls", CALL_COLUMNS)
            db.execute("CREATE INDEX IF NOT EXISTS idx_calls_day ON calls(day, model)")
            db.execute(
                "CREATE TABLE IF NOT EXISTS turns (id INTEGER PRIMARY KEY, ts REAL NOT NULL, day TEXT NOT NULL, "
                "interface TEXT, source TEXT, first_agent TEXT, handoff TEXT, agent TEXT, requests INTEGER, "
                "cached INTEGER, input_tokens INTEGER, output_tokens INTEGER, seconds REAL, words TEXT, "
                "paused INTEGER DEFAULT 0)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_turns_day ON turns(day)")
            _add_missing_columns(db, "turns", TURN_COLUMNS)

    def _connect(self):
        return sqlite3.connect(self.path, timeout=15)

    def record(self, agent: str | None, model: str, input_tokens: int, output_tokens: int,
               *, cached: bool = False, ok: bool = True, seconds: float | None = None, problem: str = "") -> None:
        """`ok=False`: the model gave an error (not counted as a request)."""
        with closing(self._connect()) as db, db:
            db.execute("INSERT INTO calls(ts, day, agent, model, input_tokens, output_tokens, cached, ok, seconds, problem) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (time.time(), quota_day(), agent or "-", model, int(input_tokens), int(output_tokens),
                        int(cached), int(ok), None if seconds is None else round(seconds, 2), problem))

    def problems(self, days: int = 1) -> list[dict]:
        """Calls that failed or came back empty, oldest first."""
        since = (_pacific_now().date() - timedelta(days=max(0, days - 1))).isoformat()
        with closing(self._connect()) as db:
            db.row_factory = sqlite3.Row
            return [dict(r) for r in db.execute("SELECT * FROM calls WHERE day >= ? AND problem <> '' ORDER BY id", (since,))]

    def record_turn(self, row: dict) -> None:
        cols = ("interface", "source", "first_agent", "handoff", "agent", "requests", "cached", "input_tokens",
                "output_tokens", "seconds", "words", "paused")
        with closing(self._connect()) as db, db:
            db.execute(f"INSERT INTO turns(ts, day, {', '.join(cols)}) VALUES (?, ?, {', '.join('?' * len(cols))})",
                       (time.time(), quota_day(), *(row.get(c) for c in cols)))

    def turns(self, days: int = 7) -> list[dict]:
        since = (_pacific_now().date() - timedelta(days=max(0, days - 1))).isoformat()
        with closing(self._connect()) as db:
            db.row_factory = sqlite3.Row
            return [dict(r) for r in db.execute("SELECT * FROM turns WHERE day >= ? ORDER BY id", (since,))]

    def requests_today(self, model: str) -> int:
        with closing(self._connect()) as db:
            row = db.execute("SELECT COUNT(*) FROM calls WHERE day=? AND model=? AND cached=0 AND ok=1",
                             (quota_day(), model)).fetchone()
        return int(row[0] if row else 0)

    def summary(self, day: str | None = None) -> list[tuple]:
        """Rows (agent, model, requests, input_tokens, output_tokens, cached_hits) for one quota day."""
        with closing(self._connect()) as db:
            return db.execute(
                "SELECT agent, model, SUM(cached=0), SUM(CASE WHEN cached=0 THEN input_tokens ELSE 0 END), "
                "SUM(CASE WHEN cached=0 THEN output_tokens ELSE 0 END), SUM(cached) FROM calls "
                "WHERE day=? AND ok=1 GROUP BY agent, model ORDER BY agent, model",
                (day or quota_day(),)).fetchall()


# --------------------------------------------------------------------------- limits
@dataclass(frozen=True)
class Limit:
    rpm: int = 0
    tpm: int = 0
    rpd: int = 0


def parse_limits(raw: str | None = None) -> dict[str, Limit]:
    """``gemini-2.5-flash:10rpm,250000tpm,250rpd;groq:llama-3.3-70b-versatile:30rpm,1000rpd``.
    The limits follow the LAST colon: model names of other providers contain colons too."""
    raw = os.getenv("HUB_LIMITS", "") if raw is None else raw
    limits: dict[str, Limit] = {}
    for chunk in raw.split(";"):
        model, _, spec = chunk.rpartition(":")
        model = model.strip()
        if not model or not spec.strip():
            continue
        values = {"rpm": 0, "tpm": 0, "rpd": 0}
        for part in spec.split(","):
            match = re.fullmatch(r"\s*(\d+)\s*(rpm|tpm|rpd)\s*", part.lower())
            if match:
                values[match.group(2)] = int(match.group(1))
        limits[model] = Limit(**values)
    return limits


def known_limits() -> dict[str, Limit]:
    """HUB_LIMITS, and what the free keys of other providers are known to allow (config.FREE_LIMITS)."""
    from .config import FREE_LIMITS, fallback_models
    used = set(fallback_models()) | set(fallback_models("code"))
    return {**{m: limit for m, limit in parse_limits(FREE_LIMITS).items() if m in used}, **parse_limits()}


class RateLimiter:
    """In-process sliding windows (RPM/TPM) + ledger-backed daily count (RPD)."""

    def __init__(self, limits: dict[str, Limit] | None = None):
        self._limits = limits
        self._windows: dict[str, deque] = {}
        self._lock = threading.Lock()

    @property
    def limits(self) -> dict[str, Limit]:
        return known_limits() if self._limits is None else self._limits

    def wait_seconds(self, model: str, est_tokens: int, ledger: UsageLedger | None = None) -> float | None:
        """0 = go now, >0 = wait that long, None = daily quota used up (skip this model)."""
        limit = self.limits.get(model)
        if not limit:
            return 0.0
        if limit.rpd and ledger is not None and ledger.requests_today(model) >= limit.rpd:
            return None
        now = time.time()
        with self._lock:
            window = self._windows.setdefault(model, deque())
            while window and now - window[0][0] >= 60:
                window.popleft()
            wait = 0.0
            if limit.rpm and len(window) >= limit.rpm:
                wait = max(wait, window[len(window) - limit.rpm][0] + 60 - now)
            if limit.tpm:
                used = sum(tokens for _, tokens in window)
                if used + est_tokens > limit.tpm:
                    freed = used + est_tokens - limit.tpm
                    for ts, tokens in window:
                        freed -= tokens
                        if freed <= 0:
                            wait = max(wait, ts + 60 - now)
                            break
                    else:
                        wait = max(wait, 60.0)
        return max(0.0, wait)

    def record(self, model: str, tokens: int) -> None:
        with self._lock:
            self._windows.setdefault(model, deque()).append((time.time(), int(tokens)))


LIMITER = RateLimiter()


def max_wait_seconds() -> float:
    try:
        return max(0.0, float(os.getenv("HUB_RATE_MAX_WAIT", "8")))
    except ValueError:
        return 8.0


# --------------------------------------------------------------------------- cache
class TTLCache:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else data_dir() / "cache.sqlite3"
        with closing(self._connect()) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, expires REAL NOT NULL, value TEXT)")

    def _connect(self):
        return sqlite3.connect(self.path, timeout=15)

    def get(self, key: str):
        with closing(self._connect()) as db:
            row = db.execute("SELECT value, expires FROM cache WHERE key=?", (key,)).fetchone()
        if not row or row[1] < time.time():
            return None
        try:
            return json.loads(row[0])
        except (TypeError, ValueError):
            return None

    def set(self, key: str, value, ttl: float) -> None:
        if ttl <= 0:
            return
        with closing(self._connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO cache(key, expires, value) VALUES (?, ?, ?)",
                       (key, time.time() + ttl, json.dumps(value, ensure_ascii=False)))
            if hash(key) % 50 == 0:          # occasional cleanup, no background thread
                db.execute("DELETE FROM cache WHERE expires < ?", (time.time(),))

    def clear(self) -> None:
        with closing(self._connect()) as db, db:
            db.execute("DELETE FROM cache")


def cache_key(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode("utf-8", "replace")).hexdigest()


DEFAULT_LLM_TTL = {"research": 6 * 3600, "supervisor": 3600, "video": 6 * 3600}


def llm_cache_ttl(agent: str | None) -> int:
    """Seconds an identical LLM answer may be reused for this agent (0 = never)."""
    if not agent or not _flag("HUB_LLM_CACHE", True):
        return 0
    raw = os.getenv(f"HUB_CACHE_TTL_{agent.upper()}")
    if raw is not None:
        try:
            return max(0, int(raw))
        except ValueError:
            return 0
    return DEFAULT_LLM_TTL.get(agent, 0)


# --------------------------------------------------------------------------- egress
def egress_path() -> Path:
    return data_dir() / "egress.jsonl"


def log_egress(*, agent: str | None, model: str, prompt: str, input_tokens: int, output_tokens: int,
               redactions: dict[str, int], cached: bool = False, ok: bool = True) -> None:
    if not _flag("HUB_EGRESS_LOG", True):
        return
    record = {
        "ts": datetime.now().isoformat(timespec="seconds"), "agent": agent or "-", "model": model,
        "chars": len(prompt), "input_tokens": input_tokens, "output_tokens": output_tokens,
        "redactions": dict(redactions), "sha256": hashlib.sha256(prompt.encode("utf-8", "replace")).hexdigest()[:16],
        "cached": cached, "ok": ok,
    }
    if _flag("HUB_EGRESS_LOG_FULL", False):
        record["prompt"] = prompt          # already redacted
    try:
        with egress_path().open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


def read_egress(limit: int = 10) -> list[dict]:
    path = egress_path()
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


# --------------------------------------------------------------------------- turns log
WORDS_CHARS = 160


def record_turn(question: str, agent: str | None, interface: str, source: str | None = None,
                paused: bool = False) -> None:
    """Log the turn that just ended (route, handoff, cost, time). Never breaks a reply.

    `source` overrides the supervisor's tag for replies that skip the graph (`/doc`, `/review`, images: "command").
    A graph turn the supervisor did not route is the answer to a pending question: "resume".
    `paused`: the agent stopped to ask (approval, a choice); the part after the answer is logged as "resume"."""
    if not _flag("HUB_TURN_LOG", True):
        return
    try:
        from .model_router import TRACKER
        from .privacy import redact_text
        from .supervisor import user_words
        words, _ = redact_text(" ".join(user_words(question or "").split())[:WORDS_CHARS])
        UsageLedger().record_turn({
            "interface": interface, "source": source or TRACKER.route_source or "resume",
            "first_agent": TRACKER.route_agent or (agent or ""), "handoff": TRACKER.handoff,
            "agent": TRACKER.handoff or agent or TRACKER.route_agent or "",
            "requests": TRACKER.turn_calls, "cached": TRACKER.turn_cached,
            "input_tokens": TRACKER.turn_input_tokens, "output_tokens": TRACKER.turn_output_tokens,
            "seconds": round(max(0.0, time.time() - TRACKER.turn_started), 2), "words": words,
            "paused": int(paused)})
    except Exception:
        swallowed()


def routes_report(days: int = 7) -> str:
    """How messages were routed, what each path cost, and which messages chat handed over (baseline for tuning)."""
    rows = UsageLedger().turns(days)
    if not rows:
        return f"Chưa có lượt nào trong {days} ngày qua (log định tuyến bắt đầu từ bản này; tắt bằng HUB_TURN_LOG=false)."
    paused = sum(1 for r in rows if r.get("paused"))
    lines = [f"Định tuyến {days} ngày qua · {len(rows)} lượt (0 request điều phối, trừ khi bật HUB_LLM_ROUTER)"
             + (f" · {paused} lượt dừng để hỏi, phần sau câu trả lời tính là resume" if paused else "") + ":"]
    by_source: dict[str, int] = {}
    for r in rows:
        by_source[r["source"]] = by_source.get(r["source"], 0) + 1
    lines.append("  Theo cách định tuyến: " + " · ".join(f"{k} {v}" for k, v in sorted(by_source.items(),
                                                                                       key=lambda kv: -kv[1])))
    chat = [r for r in rows if r["source"] == "chat"]
    if chat:
        handed = [r for r in chat if r["handoff"]]
        targets: dict[str, int] = {}
        for r in handed:
            targets[r["handoff"]] = targets.get(r["handoff"], 0) + 1
        lines.append(f"  Câu vào Chat: {len(chat)} · Chat tự trả lời {len(chat) - len(handed)} · chuyển việc "
                     f"{len(handed)}" + (" (" + ", ".join(f"{k} {v}" for k, v in targets.items()) + ")" if targets else ""))
    groups: dict[tuple, list[dict]] = {}
    for r in rows:
        path = f"{r['source']}→{r['handoff']}" if r["handoff"] else r["source"]
        groups.setdefault((path, r["agent"] or "-"), []).append(r)
    lines.append("  Chi phí trung bình mỗi lượt (cách định tuyến · agent trả lời):")
    for (path, agent), items in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        req = sum(int(i["requests"] or 0) for i in items) / len(items)
        sec = sum(float(i["seconds"] or 0) for i in items) / len(items)
        tok = sum(int(i["input_tokens"] or 0) + int(i["output_tokens"] or 0) for i in items) / len(items)
        lines.append(f"    {path:<18} {agent:<10} {len(items):>4} lượt · {req:.1f} request · ~{tok / 1000:.1f}k token"
                     f" · {sec:.0f}s")
    handed = [r for r in rows if r["handoff"]][-10:]
    if handed:
        lines.append("  Câu bị chuyển việc gần nhất (ứng viên luật từ khoá):")
        lines.extend(f"    → {r['handoff']:<8} {r['words']}" for r in reversed(handed))
    return "\n".join(lines)


# --------------------------------------------------------------------------- reports
def errors_report(days: int = 7) -> str:
    """Which models failed, why, and how long they were waited for."""
    rows = UsageLedger().problems(days)
    if not rows:
        return f"Không có lỗi model nào được ghi trong {days} ngày qua."
    groups: dict[tuple, list[dict]] = {}
    for r in rows:
        groups.setdefault((r["model"], r["problem"].split(" · ")[0]), []).append(r)
    lines = [f"Lỗi model {days} ngày qua · {len(rows)} lần:"]
    for (model, reason), items in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        waited = sum(float(i["seconds"] or 0) for i in items)
        lines.append(f"  {model:<28} {len(items):>4} lần · {reason} · chờ tổng {waited:.0f}s")
    lines.append("Gần nhất:")
    for r in reversed(rows[-10:]):
        when = datetime.fromtimestamp(r["ts"]).strftime("%d/%m %H:%M")
        lines.append(f"  {when} {r['agent']} · {r['model']} · {float(r['seconds'] or 0):.0f}s · {r['problem']}")
    return "\n".join(lines)


def usage_report(arg: str = "") -> str:
    """`/usage` = today's requests; `/usage routes [ngày]` = routing log; `/usage errors [ngày]` = model errors."""
    words = (arg or "").split()
    if words and words[0].lower() in {"errors", "error", "lỗi", "loi"}:
        days = int(words[1]) if len(words) > 1 and words[1].isdigit() else 7
        return errors_report(max(1, min(days, 90)))
    if words and words[0].lower() in {"routes", "route", "định-tuyến"}:
        days = int(words[1]) if len(words) > 1 and words[1].isdigit() else 7
        return routes_report(max(1, min(days, 90)))
    from .config import MODEL_POOL
    rows = UsageLedger().summary()
    lines = [f"Lượng dùng hôm nay (ngày quota {quota_day()}, reset 0h giờ Pacific):"]
    if not rows:
        lines.append("  Chưa có lần gọi LLM nào.")
    total_req = total_in = total_out = total_cached = 0
    for agent, model, requests, tok_in, tok_out, cached in rows:
        requests, tok_in, tok_out, cached = int(requests or 0), int(tok_in or 0), int(tok_out or 0), int(cached or 0)
        total_req, total_in, total_out, total_cached = (total_req + requests, total_in + tok_in,
                                                        total_out + tok_out, total_cached + cached)
        lines.append(f"  {agent:<12} {model:<28} {requests:>4} request · {tok_in:>7} in / {tok_out:>6} out"
                     + (f" · {cached} lần dùng cache" if cached else ""))
    if rows:
        lines.append(f"  {'TỔNG':<12} {'':<28} {total_req:>4} request · {total_in:>7} in / {total_out:>6} out"
                     + (f" · {total_cached} cache" if total_cached else ""))
    if failed := len(UsageLedger().problems(1)):
        lines.append(f"  ⚠ {failed} lần model lỗi hoặc trả lời rỗng hôm nay: /usage errors")
    limits = known_limits()
    if limits:
        ledger = UsageLedger()
        lines.append("Giới hạn đã cấu hình (HUB_LIMITS) và của gói free bên khác:" if len(limits) > len(parse_limits()) else "Giới hạn đã cấu hình (HUB_LIMITS):")
        for model in [m for m in MODEL_POOL if m in limits] + [m for m in limits if m not in MODEL_POOL]:
            limit = limits[model]
            used = ledger.requests_today(model)
            left = f"còn {max(0, limit.rpd - used)}/{limit.rpd} RPD" if limit.rpd else "RPD không giới hạn"
            lines.append(f"  {model:<28} {left} · {limit.rpm or '∞'} RPM · {limit.tpm or '∞'} TPM")
    if not parse_limits():
        lines.append("Chưa đặt HUB_LIMITS: hub không chặn trước theo RPM/RPD (chỉ xử lý khi Gemini trả 429).")
    return "\n".join(lines)


def receivers() -> str:
    """Who gets the prompts of the configured pool (Ollama stays on this machine)."""
    from .config import MODEL_POOL, fallback_models
    from .providers import provider_of
    names = {"": "Google Gemini", "groq": "Groq", "openrouter": "OpenRouter (và nhà cung cấp model nó chuyển tới)",
             "ollama": "Ollama trên máy này (không ra internet)"}
    found = list(dict.fromkeys(provider_of(m) for m in MODEL_POOL))
    later = [p for p in dict.fromkeys(provider_of(m) for m in [*fallback_models(), *fallback_models("code")]) if p not in found]
    return ("; ".join(names.get(p, p) for p in found) or "(pool rỗng)") + (
        "; khi Gemini hết lượt: " + ", ".join(names.get(p, p) for p in later) + " (tắt: HUB_FALLBACK=0)" if later else "")


def privacy_report(limit: int = 8) -> str:
    from .privacy import private_patterns, redaction_enabled
    lines = [f"Che dữ liệu trước khi gửi: {'BẬT' if redaction_enabled() else 'TẮT (HUB_REDACT=false)'}"]
    globs = private_patterns()
    lines.append("HUB_PRIVATE_GLOBS: " + (", ".join(globs) if globs else "(trống)")
                 + " · thêm .hubignore trong project để chặn file/thư mục riêng.")
    lines.append("Nơi nhận prompt: " + receivers())
    from .voice import mode as voice_mode
    lines.append("Tin nhắn thoại: " + {"local": "chuyển thành chữ trên máy (không gửi âm thanh)",
                                        "gemini": "âm thanh gửi lên Gemini để chuyển thành chữ (không che được)",
                                        "off": "tắt"}[voice_mode()]
                 + " · /data, /browse không gửi dữ liệu thô; chỉ gửi tên cột / chữ trên trang khi có câu hỏi.")
    entries = read_egress(limit)
    if not entries:
        lines.append("Chưa có request nào gửi ra ngoài.")
        return "\n".join(lines)
    lines.append(f"{len(entries)} request gần nhất gửi lên LLM ({egress_path()}):")
    for item in entries:
        red = ", ".join(f"{k}×{v}" for k, v in (item.get("redactions") or {}).items()) or "không có gì cần che"
        tag = " · cache" if item.get("cached") else ""
        lines.append(f"  {item.get('ts', '')} {item.get('agent', '-'):<10} {item.get('model', ''):<24} "
                     f"{item.get('chars', 0):>6} ký tự · đã che: {red}{tag}")
    return "\n".join(lines)
