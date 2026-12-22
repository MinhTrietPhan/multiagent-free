"""Durable local conversation and explicit memory storage (SQLite + Markdown).

Past turns are indexed with SQLite FTS5 (accent-insensitive), so "như hôm trước" can be
answered by pulling back the few relevant lines instead of re-sending a whole history.
SQLite builds without FTS5 fall back to a LIKE scan.
"""
from __future__ import annotations
import os
import re
import sqlite3
from contextlib import suppress
from pathlib import Path


def data_dir() -> Path:
    path = Path(os.getenv("HUB_DATA_DIR", Path.home() / ".agent-hub")).expanduser()
    path.mkdir(parents=True, exist_ok=True)
    return path


class MemoryStore:
    def __init__(self, db_path: str | Path | None = None):
        self.db_path = Path(db_path).expanduser() if db_path else data_dir() / "hub.sqlite3"
        self.directory = self.db_path.parent
        self.directory.mkdir(parents=True, exist_ok=True)
        self.user_memory_path = self.directory / "user_memory.md"
        self._init_db()

    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=15)
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init_db(self):
        with self._connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, thread_id TEXT NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL, agent TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_messages_thread ON messages(thread_id, id)")
            db.execute("CREATE TABLE IF NOT EXISTS project_sessions (thread_id TEXT PRIMARY KEY, owner TEXT NOT NULL, project TEXT NOT NULL, opened INTEGER NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS thread_state (thread_id TEXT PRIMARY KEY, active_project_root TEXT, updated_at TEXT DEFAULT CURRENT_TIMESTAMP)")
            if "title" not in {row[1] for row in db.execute("PRAGMA table_info(project_sessions)")}:
                with suppress(sqlite3.OperationalError):                # another program has just added it
                    db.execute("ALTER TABLE project_sessions ADD COLUMN title TEXT")
        self.fts = self._init_fts()

    def _init_fts(self) -> bool:
        try:
            with self._connect() as db:
                exists = db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages_fts'").fetchone()
                db.execute(
                    "CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5("
                    "content, content='messages', content_rowid='id', "
                    "tokenize='unicode61 remove_diacritics 2')")
                db.execute(
                    "CREATE TRIGGER IF NOT EXISTS messages_fts_ai AFTER INSERT ON messages BEGIN "
                    "INSERT INTO messages_fts(rowid, content) VALUES (new.id, new.content); END")
                db.execute(
                    "CREATE TRIGGER IF NOT EXISTS messages_fts_ad AFTER DELETE ON messages BEGIN "
                    "INSERT INTO messages_fts(messages_fts, rowid, content) VALUES ('delete', old.id, old.content); END")
                if not exists:          # index turns saved before FTS existed
                    db.execute("INSERT INTO messages_fts(messages_fts) VALUES ('rebuild')")
            return True
        except sqlite3.OperationalError:          # SQLite built without FTS5
            return False

    def search_history(self, query: str, limit: int = 5, thread_id: str | None = None,
                       exclude_thread: str | None = None, threads: list[str] | None = None) -> list[dict]:
        """Past messages that best match ``query`` (newest first among equal matches)."""
        words = [w for w in re.findall(r"\w+", query or "") if len(w) >= 2][:12]
        if not words:
            return []
        where, params = [], []
        if thread_id:
            where.append("m.thread_id = ?")
            params.append(thread_id)
        if exclude_thread:
            where.append("m.thread_id != ?")
            params.append(exclude_thread)
        if threads is not None:                  # only these conversations (a project's own)
            where.append(f"m.thread_id IN ({','.join('?' * len(threads[:500]))})")
            params.extend(threads[:500])
        if self.fts:
            match = " OR ".join('"' + w.replace('"', "") + '"' for w in words)
            sql = ("SELECT m.id, m.thread_id, m.role, m.content, m.agent, m.created_at "
                   "FROM messages_fts f JOIN messages m ON m.id = f.rowid "
                   "WHERE messages_fts MATCH ?" + "".join(f" AND {w}" for w in where)
                   + " ORDER BY bm25(messages_fts), m.id DESC LIMIT ?")
            try:
                with self._connect() as db:
                    rows = db.execute(sql, [match, *params, limit]).fetchall()
                return [self._hit(row) for row in rows]
            except sqlite3.OperationalError:
                pass
        like = " OR ".join("m.content LIKE ?" for _ in words)
        sql = ("SELECT m.id, m.thread_id, m.role, m.content, m.agent, m.created_at FROM messages m "
               f"WHERE ({like})" + "".join(f" AND {w}" for w in where) + " ORDER BY m.id DESC LIMIT 200")
        with self._connect() as db:
            rows = db.execute(sql, [*(f"%{w}%" for w in words), *params]).fetchall()
        folded = [w.casefold() for w in words]
        rows.sort(key=lambda row: -sum(row[3].casefold().count(w) for w in folded))
        return [self._hit(row) for row in rows[:limit]]

    @staticmethod
    def _hit(row) -> dict:
        return {"id": row[0], "thread_id": row[1], "role": row[2], "content": row[3],
                "agent": row[4], "created_at": row[5]}

    def set_active_project(self, thread_id: str, root: str | Path | None):
        """Remember the project a thread is working on (survives a CLI restart)."""
        with self._connect() as db:
            if root:
                db.execute(
                    "INSERT INTO thread_state(thread_id, active_project_root) VALUES (?, ?) "
                    "ON CONFLICT(thread_id) DO UPDATE SET active_project_root=excluded.active_project_root, updated_at=CURRENT_TIMESTAMP",
                    (thread_id, str(root)),
                )
            else:
                db.execute("DELETE FROM thread_state WHERE thread_id=?", (thread_id,))

    def get_active_project(self, thread_id: str) -> str | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT active_project_root FROM thread_state WHERE thread_id=?", (thread_id,)
            ).fetchone()
        return row[0] if row and row[0] else None

    # ------------------------------------------------------------------ sessions of projects (hub.projects)
    def keep_session(self, thread_id: str, owner: str, project: str) -> None:
        """Remember whose conversation this is and its project ("" = general chat); it is the last one opened now."""
        with self._connect() as db:
            newest = db.execute("SELECT COALESCE(MAX(opened), 0) + 1 FROM project_sessions").fetchone()[0]
            db.execute("INSERT INTO project_sessions(thread_id, owner, project, opened) VALUES (?, ?, ?, ?) "
                       "ON CONFLICT(thread_id) DO UPDATE SET project=excluded.project, opened=excluded.opened",
                       (thread_id, owner, project, newest))

    def session_project(self, thread_id: str) -> str:
        with self._connect() as db:
            row = db.execute("SELECT project FROM project_sessions WHERE thread_id=?", (thread_id,)).fetchone()
        return row[0] if row else ""

    def sessions(self, owner: str, project: str) -> list[dict]:
        """Last opened first: {thread_id, title (first question), turns, last}."""
        with self._connect() as db:
            rows = db.execute(
                "SELECT s.thread_id, (SELECT content FROM messages m WHERE m.thread_id=s.thread_id AND role='user' "
                "ORDER BY content LIKE '/project %', id LIMIT 1), "
                "(SELECT COUNT(*) FROM messages m WHERE m.thread_id=s.thread_id AND role='user'), "
                "(SELECT MAX(created_at) FROM messages m WHERE m.thread_id=s.thread_id) "
                "FROM project_sessions s WHERE owner=? AND project=? ORDER BY opened DESC", (owner, project)).fetchall()
        return [{"thread_id": r[0], "title": " ".join((r[1] or "").split())[:60], "turns": r[2], "last": r[3]} for r in rows]

    def all_sessions(self, owner: str, limit: int = 200) -> list[dict]:
        """Conversations of every project, last opened first: {thread_id, project, title, last}. Those without a name are left out."""
        with self._connect() as db:
            rows = db.execute(
                "SELECT s.thread_id, s.project, s.title, (SELECT MAX(created_at) FROM messages m WHERE m.thread_id=s.thread_id) "
                "FROM project_sessions s WHERE owner=? AND s.title IS NOT NULL ORDER BY opened DESC LIMIT ?", (owner, limit)).fetchall()
        return [{"thread_id": r[0], "project": r[1], "title": " ".join(r[2].split())[:80], "last": r[3]} for r in rows]

    def name_session(self, thread_id: str, title: str) -> None:
        """The name in the list of conversations: what was asked first."""
        with self._connect() as db:
            db.execute("UPDATE project_sessions SET title=? WHERE thread_id=? AND title IS NULL", (" ".join(title.split())[:200], thread_id))

    def session_title(self, thread_id: str) -> str:
        with self._connect() as db:
            row = db.execute("SELECT title FROM project_sessions WHERE thread_id=?", (thread_id,)).fetchone()
        return (row[0] if row else "") or ""

    def forget_session(self, thread_id: str) -> None:
        """Delete one conversation: its messages and its place in the list."""
        with self._connect() as db:
            for table in ("messages", "project_sessions", "thread_state"):
                db.execute(f"DELETE FROM {table} WHERE thread_id=?", (thread_id,))

    def recent_projects(self, owner: str) -> list[str]:
        with self._connect() as db:
            return [r[0] for r in db.execute("SELECT project FROM project_sessions WHERE owner=? AND project != '' "
                                             "GROUP BY project ORDER BY MAX(opened) DESC", (owner,)).fetchall()]

    def project_threads(self, project: str) -> list[str]:
        with self._connect() as db:
            return [r[0] for r in db.execute("SELECT thread_id FROM project_sessions WHERE project=? ORDER BY opened DESC", (project,)).fetchall()]

    def save_turn(self, thread_id: str, user_text: str, assistant_text: str, agent: str | None = None):
        with self._connect() as db:
            db.executemany("INSERT INTO messages(thread_id, role, content, agent) VALUES (?, ?, ?, ?)", [
                (thread_id, "user", user_text, None), (thread_id, "assistant", assistant_text, agent)
            ])

    def load_history(self, thread_id: str, limit: int = 40) -> list[dict]:
        with self._connect() as db:
            rows = db.execute("SELECT role, content, agent FROM (SELECT id, role, content, agent FROM messages WHERE thread_id=? ORDER BY id DESC LIMIT ?) ORDER BY id", (thread_id, limit)).fetchall()
        return [{"role": r[0], "content": r[1], "agent": r[2]} for r in rows]

    def read_user_memory(self) -> str:
        return self.user_memory_path.read_text(encoding="utf-8") if self.user_memory_path.exists() else ""

    def append_user_memory(self, note: str):
        note = note.strip()
        if not note:
            raise ValueError("Memory note cannot be empty")
        with self.user_memory_path.open("a", encoding="utf-8") as f:
            f.write(("\n" if self.user_memory_path.exists() else "") + f"- {note}\n")

    @staticmethod
    def read_project_memory(root: str | Path = ".") -> str:
        p = Path(root) / ".hub" / "project_memory.md"
        return p.read_text(encoding="utf-8") if p.is_file() else ""

    @staticmethod
    def append_project_memory(root: str | Path, note: str) -> Path:
        """Append one durable fact to <project>/.hub/project_memory.md (read by QA every turn)."""
        note = note.strip()
        if not note:
            raise ValueError("Memory note cannot be empty")
        path = Path(root) / ".hub" / "project_memory.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(("\n" if path.stat().st_size else "") + f"- {note}\n")
        return path



_RECALL_MARKERS = ("hôm trước", "lần trước", "hôm qua", "tuần trước", "như trước", "đã hỏi", "đã nói",
                   "trước đó", "trước đây", "lúc trước", "last time", "earlier", "previously", "như cũ")


_RECALL_STOP = {"như", "thế", "nào", "gì", "là", "của", "và", "cho", "tôi", "mình", "bạn", "đã", "có", "không",
                "nói", "hỏi", "về", "cái", "đó", "này", "với", "được", "the", "what", "how", "was", "did"}


def wants_recall(text: str) -> bool:
    low = (text or "").casefold()
    return any(marker in low for marker in _RECALL_MARKERS)


def _excerpt(content: str, terms: set[str], width: int) -> str:
    clean = " ".join((content or "").split())
    if len(clean) <= width:
        return clean
    low = clean.casefold()
    positions = [low.find(t) for t in terms if low.find(t) >= 0]
    start = max(0, min(positions) - width // 4) if positions else 0
    piece = clean[start:start + width]
    return ("… " if start else "") + piece + (" …" if start + width < len(clean) else "")


def recall_text(store: "MemoryStore", query: str, budget: int = 1200, limit: int = 4,
                exclude_thread: str | None = None, threads: list[str] | None = None) -> str:
    """Compact '[date] role: excerpt' lines for the past turns that match ``query``."""
    query = (query or "").casefold()
    for marker in _RECALL_MARKERS:          # "hôm trước" says *when*, not *what*: do not search for it
        query = query.replace(marker, " ")
    query = " ".join(w for w in re.findall(r"\w+", query) if w not in _RECALL_STOP)
    hits = store.search_history(query, limit=limit, exclude_thread=exclude_thread, threads=threads)
    if not hits:
        return ""
    terms = {w.casefold() for w in re.findall(r"\w+", query or "") if len(w) >= 3}
    width = max(120, budget // max(1, len(hits)) - 40)
    lines, used = [], 0
    for hit in hits:
        who = "bạn" if hit["role"] == "user" else (hit["agent"] or "hub")
        line = f"[{(hit['created_at'] or '')[:10]}] {who}: {_excerpt(hit['content'], terms, width)}"
        if used + len(line) > budget and lines:
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines)


def recall_report(store: "MemoryStore", query: str, limit: int = 8, width: int = 220) -> str:
    """Text for the /recall command: a local search, no LLM request."""
    query = " ".join((query or "").split())
    if not query:
        return ("Cách dùng: /recall <từ khoá> — tìm trong các cuộc trò chuyện đã lưu "
                "(chạy trên máy, không gọi LLM).")
    hits = store.search_history(query, limit=limit)
    if not hits:
        return f"Không tìm thấy đoạn hội thoại nào khớp “{query}”."
    terms = {w.casefold() for w in re.findall(r"\w+", query) if len(w) >= 3}
    lines = [f"🔎 {len(hits)} đoạn khớp “{query}” (tìm cục bộ, 0 lần gọi LLM):"]
    for hit in hits:
        who = "bạn" if hit["role"] == "user" else (hit["agent"] or "hub")
        lines.append(f"- [{(hit['created_at'] or '')[:16]}] {hit['thread_id']} · {who}: "
                     f"{_excerpt(hit['content'], terms, width)}")
    return "\n".join(lines)


def _fold_terms(text: str) -> set[str]:
    import re
    import unicodedata
    decomposed = unicodedata.normalize("NFD", text or "")
    plain = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn").casefold()
    return {word for word in re.findall(r"\w+", plain) if len(word) >= 3}


def relevant_memory(text: str, query: str, budget: int = 1500) -> str:
    """Only the memory entries that share words with the question (in original order).

    Small memories are returned whole; larger ones are filtered so a 6 KB notes file does not
    ride along with every question. Entries are '- bullet' lines or blank-line separated blocks.
    """
    text = (text or "").strip()
    if not text or len(text) <= budget:
        return text
    entries: list[str] = []
    for block in text.replace("\r\n", "\n").split("\n"):
        if block.lstrip().startswith(("- ", "* ", "#")) or not entries:
            entries.append(block)
        elif block.strip():
            entries[-1] += "\n" + block
    terms = _fold_terms(query)
    scored = [(len(terms & _fold_terms(entry)), index, entry) for index, entry in enumerate(entries)]
    chosen: list[tuple[int, str]] = []
    used = 0
    for score, index, entry in sorted(scored, key=lambda item: (-item[0], -item[1])):
        if score <= 0 and chosen:
            break
        if used + len(entry) + 1 > budget:
            continue
        chosen.append((index, entry))
        used += len(entry) + 1
    return "\n".join(entry for _, entry in sorted(chosen))
