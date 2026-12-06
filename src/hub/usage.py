"""Usage accounting for the free Gemini tier: ledger, rate limits, cache and egress log.

* ``UsageLedger``   — one SQLite row per LLM call (agent, model, tokens, cached) so
  ``/usage`` can show today's requests/tokens and the limiter can enforce RPD.
* ``RateLimiter``   — per-model RPM/TPM/RPD from ``HUB_LIMITS``; waits briefly
  instead of failing over, and never guesses limits that were not configured.
* ``TTLCache``      — tiny SQLite key/value store with expiry (LLM answers, fetched
  pages, search results).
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

from .memory.store import data_dir


# --------------------------------------------------------------------------- time
def _pacific_now() -> datetime:
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("America/Los_Angeles"))
    except Exception:          # Windows without tzdata: PST is a safe approximation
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
class UsageLedger:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else data_dir() / "usage.sqlite3"
        with closing(self._connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS calls (id INTEGER PRIMARY KEY, ts REAL NOT NULL, day TEXT NOT NULL, "
                "agent TEXT, model TEXT, input_tokens INTEGER, output_tokens INTEGER, cached INTEGER DEFAULT 0, "
                "ok INTEGER DEFAULT 1)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_calls_day ON calls(day, model)")

    def _connect(self):
        return sqlite3.connect(self.path, timeout=15)

    def record(self, agent: str | None, model: str, input_tokens: int, output_tokens: int,
               *, cached: bool = False, ok: bool = True) -> None:
        with closing(self._connect()) as db, db:
            db.execute("INSERT INTO calls(ts, day, agent, model, input_tokens, output_tokens, cached, ok) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       (time.time(), quota_day(), agent or "-", model, int(input_tokens), int(output_tokens),
                        int(cached), int(ok)))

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
    """``gemini-2.5-flash:10rpm,250000tpm,250rpd;gemini-2.5-flash-lite:15rpm,1000rpd``."""
    raw = os.getenv("HUB_LIMITS", "") if raw is None else raw
    limits: dict[str, Limit] = {}
    for chunk in raw.split(";"):
        model, _, spec = chunk.partition(":")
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


class RateLimiter:
    """In-process sliding windows (RPM/TPM) + ledger-backed daily count (RPD)."""

    def __init__(self, limits: dict[str, Limit] | None = None):
        self._limits = limits
        self._windows: dict[str, deque] = {}
        self._lock = threading.Lock()

    @property
    def limits(self) -> dict[str, Limit]:
        return parse_limits() if self._limits is None else self._limits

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


DEFAULT_LLM_TTL = {"research": 6 * 3600, "supervisor": 3600}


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


# --------------------------------------------------------------------------- reports
def usage_report() -> str:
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
    limits = parse_limits()
    if limits:
        ledger = UsageLedger()
        lines.append("Giới hạn đã cấu hình (HUB_LIMITS):")
        for model in [m for m in MODEL_POOL if m in limits] + [m for m in limits if m not in MODEL_POOL]:
            limit = limits[model]
            used = ledger.requests_today(model)
            left = f"còn {max(0, limit.rpd - used)}/{limit.rpd} RPD" if limit.rpd else "RPD không giới hạn"
            lines.append(f"  {model:<28} {left} · {limit.rpm or '∞'} RPM · {limit.tpm or '∞'} TPM")
    else:
        lines.append("Chưa đặt HUB_LIMITS: hub không chặn trước theo RPM/RPD (chỉ xử lý khi Gemini trả 429).")
    return "\n".join(lines)


def privacy_report(limit: int = 8) -> str:
    from .privacy import private_patterns, redaction_enabled
    lines = [f"Che dữ liệu trước khi gửi: {'BẬT' if redaction_enabled() else 'TẮT (HUB_REDACT=false)'}"]
    globs = private_patterns()
    lines.append("HUB_PRIVATE_GLOBS: " + (", ".join(globs) if globs else "(trống)")
                 + " · thêm .hubignore trong project để chặn file/thư mục riêng.")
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
