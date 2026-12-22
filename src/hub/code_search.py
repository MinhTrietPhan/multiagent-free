"""Search code by meaning, on this machine, with no required dependency.

* Files are cut into chunks: each Python function/class/method (by `ast`), otherwise ~50-line windows.
* Words are normalised the way code is written: `getUserName` and `get_user_name` -> get, user, name; Vietnamese
  is folded (`đăng nhập` -> dang nhap) and mapped to the English words code uses (`đăng nhập` -> login, signin,
  auth...), and common synonyms are grouped (delete/remove, fetch/get/load...).
* Chunks are ranked with BM25, with a bonus when the words hit a function/class name or the file path.
* Optional embeddings: with ``HUB_EMBED_MODEL=ollama:<model>`` (e.g. ``ollama:nomic-embed-text``) and Ollama running,
  chunk vectors are computed locally, cached under ``<data dir>/index`` and mixed into the score. Nothing is sent
  to any online service, and no request is counted.

Secret/private files (.env, keys, .hubignore) are never indexed.
"""
from __future__ import annotations

import ast
import hashlib
import json
import math
import os
import re
import threading
import unicodedata
import urllib.request
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from .faults import swallowed
from .privacy import is_private_path
from .project_files import iter_project_files

WINDOW, STEP = 50, 40
MAX_FILE_BYTES = 600_000
MAX_FILES = 6000
TEXT_SUFFIXES = {".py", ".pyi", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".vue", ".svelte", ".java", ".kt", ".go",
                 ".rs", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".rb", ".php", ".swift", ".dart", ".scala", ".sql",
                 ".sh", ".ps1", ".html", ".css", ".scss", ".md", ".rst", ".txt", ".toml", ".yaml", ".yml", ".json",
                 ".ini", ".cfg", ".xml", ".gradle", ".lua", ".r", ".m"}
STOP = {"the", "and", "for", "with", "from", "that", "this", "where", "which", "what", "how", "find", "show", "file",
        "code", "function", "class", "method", "self", "none", "true", "false", "return", "import", "def", "var",
        "let", "const", "new", "not", "are", "has", "have", "into", "use", "used", "using", "get", "set",
        "cua", "trong", "cho", "nao", "duoc", "la", "o", "va", "voi", "cac", "nhung", "mot", "tim", "xem", "dau",
        "chỗ", "phan", "ham", "doan", "nay", "kia", "do", "thi", "khi", "nhu", "gi", "bang", "de",
        "lam", "co", "khong", "ve", "tu", "den", "toi", "minh", "ban", "giup", "hay", "vao", "ra", "len", "xuong"}
# Vietnamese phrases (folded) -> words code uses. Longest phrases are matched first.
VI_TERMS = {
    "dang nhap": "login signin auth authenticate", "dang xuat": "logout signout", "dang ky": "register signup",
    "mat khau": "password passwd", "nguoi dung": "user account", "tai khoan": "account user", "quyen": "permission role",
    "phan quyen": "permission role authorize", "xac thuc": "auth authenticate verify", "ma hoa": "encrypt hash",
    "co so du lieu": "database db sql", "du lieu": "data", "bang": "table", "luu": "save store persist write",
    "doc": "read load parse", "ghi": "write save", "xoa": "delete remove", "sua": "update edit", "them": "add create insert",
    "tao": "create new make", "tim kiem": "search find query", "loc": "filter", "sap xep": "sort order",
    "gui": "send post", "nhan": "receive", "thu": "mail email", "email": "email mail", "thong bao": "notify notification",
    "tai len": "upload", "tai xuong": "download", "tep": "file", "anh": "image photo picture", "hinh": "image",
    "cau hinh": "config settings options", "cai dat": "settings install config", "loi": "error exception fail",
    "ngoai le": "exception", "kiem tra": "check validate verify test", "thanh toan": "payment checkout billing pay",
    "gio hang": "cart basket", "don hang": "order", "san pham": "product item", "gia": "price cost", "hoa don": "invoice",
    "trang chu": "home index", "giao dien": "ui view layout template", "nut": "button", "bieu mau": "form",
    "duong dan": "path url route", "dinh tuyen": "route router routing", "may chu": "server", "ket noi": "connect connection",
    "bo nho dem": "cache", "phien": "session", "ngay": "date day", "thoi gian": "time datetime timestamp",
    "lich": "schedule calendar cron", "nhat ky": "log logger logging", "ghi log": "log logging", "dich": "translate",
    "tin nhan": "message chat", "tro chuyen": "chat conversation", "khach hang": "customer client", "nhan vien": "employee staff",
    "bao cao": "report", "thong ke": "stats statistics metrics", "bieu do": "chart plot graph", "xuat": "export",
    "nhap": "import input", "chay": "run execute", "dung": "stop", "khoi dong": "start init boot", "thu lai": "retry",
    "gioi han": "limit quota rate", "han muc": "quota limit", "token": "token", "khoa": "key lock", "bi mat": "secret",
    "mo hinh": "model", "huan luyen": "train training", "du doan": "predict inference", "trang": "page",
    "phan trang": "pagination paginate page", "tai": "load download", "hang doi": "queue", "luong": "thread flow",
    "dong bo": "sync", "bat dong bo": "async", "kiem thu": "test", "giong noi": "voice audio speech",
    "che": "redact mask hide", "an": "hide hidden", "hien thi": "show display render", "ve": "draw render plot",
    "chuyen": "convert transform move", "duyet": "approve approval review", "hoan tac": "undo revert rollback",
    "nhanh": "branch", "gop": "merge", "day len": "push", "keo ve": "pull fetch",
}
SYNONYMS = [
    {"login", "signin", "auth", "authenticate", "authentication", "logon"}, {"logout", "signout"},
    {"delete", "remove", "del", "destroy", "drop", "erase"}, {"create", "add", "insert", "new", "make"},
    {"fetch", "load", "retrieve", "read", "request"}, {"save", "store", "persist", "write"},
    {"config", "settings", "options", "conf", "cfg", "preferences"}, {"error", "exception", "fail", "failure", "err"},
    {"user", "account", "member", "profile"}, {"payment", "pay", "checkout", "billing", "charge"},
    {"send", "post", "dispatch", "emit"}, {"email", "mail", "smtp"}, {"image", "photo", "picture", "img"},
    {"search", "find", "query", "lookup"}, {"database", "db", "sql", "sqlite", "postgres", "mysql"},
    {"update", "edit", "modify", "patch"}, {"validate", "check", "verify"}, {"start", "init", "initialize", "boot", "setup"},
    {"test", "spec"}, {"cart", "basket"}, {"excel", "xlsx", "spreadsheet", "workbook", "sheet"},
    {"approve", "approval", "confirm", "accept"}, {"route", "router", "routing", "endpoint", "url"},
    {"log", "logger", "logging"}, {"cache", "memo", "memoize"}, {"schedule", "cron", "timer", "job"},
    {"notify", "notification", "alert"}, {"token", "jwt"}, {"permission", "role", "authorize", "authorization", "acl"},
]
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|\d+")
_CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")
_K1, _B = 1.4, 0.75


def fold(text: str) -> str:
    text = unicodedata.normalize("NFD", (text or "").replace("đ", "d").replace("Đ", "D"))
    return "".join(c for c in text if unicodedata.category(c) != "Mn")


_SUFFIXES = ("ations", "ation", "ments", "ment", "ings", "ing", "ers", "er", "ed", "als", "al", "es", "s", "e")


def _stem(word: str) -> str:
    """One light pass: approve/approved/approval -> approv, users -> user, parsing/parser -> pars."""
    for suffix in _SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            return word[: -len(suffix)]
    return word


_SYN = {_stem(w): {_stem(x) for x in group} for group in SYNONYMS for w in group}


def tokens(text: str) -> list[str]:
    """Code-aware words: identifiers split at case/underscores, lower-cased, lightly stemmed, stop words dropped."""
    out = []
    for ident in _IDENT.findall(fold(text)):
        parts = [p for chunk in ident.split("_") for p in _CAMEL.findall(chunk)] or [ident]
        whole = ident.casefold()
        for part in parts:
            word = part.casefold()
            if len(word) >= 2 and word not in STOP and not word.isdigit():
                out.append(_stem(word))
        if len(parts) > 1 and len(whole) >= 4:
            out.append(whole.replace("_", ""))
    return out


def query_terms(query: str) -> dict[str, tuple[float, int]]:
    """{term: (weight, concept)}: the query's own words (1.0), Vietnamese phrase translations (0.9), synonyms (0.6).
    Words that stand for the same idea share a concept: a chunk scores once per idea, so a list of synonyms (a
    dictionary, a comment full of keywords) does not outrank the code that actually does the thing."""
    folded = " ".join(fold(query).casefold().split())
    terms: dict[str, tuple[float, int]] = {}
    concepts = 0

    def add(word: str, weight: float, concept: int):
        word = _stem(word.casefold())
        if len(word) >= 2 and word not in STOP and weight > terms.get(word, (0.0, 0))[0]:
            terms[word] = (weight, terms[word][1] if word in terms else concept)

    rest = folded
    for phrase in sorted(VI_TERMS, key=len, reverse=True):
        pattern = rf"(?<!\w){re.escape(phrase)}(?!\w)"
        if re.search(pattern, rest):
            concepts += 1
            for word in VI_TERMS[phrase].split():
                add(word, 0.9, concepts)
            rest = re.sub(pattern, " ", rest)
    for word in tokens(query):
        stemmed = _stem(word)
        if stemmed in terms:
            terms[stemmed] = (1.0, terms[stemmed][1])
        else:
            concepts += 1
            add(word, 1.0, concepts)
    for word, (_, concept) in list(terms.items()):
        for synonym in _SYN.get(word, ()):
            add(synonym, 0.6, concept)
    return terms


@dataclass
class Chunk:
    rel: str
    start: int
    end: int
    symbol: str
    counts: Counter
    length: int
    name_terms: set = field(default_factory=set)
    text_hash: str = ""


@dataclass
class Hit:
    rel: str
    start: int
    end: int
    symbol: str
    score: float
    lines: list[tuple[int, str]]


# --------------------------------------------------------------------------- chunking
def _python_chunks(text: str) -> list[tuple[int, int, str]]:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    spans = []

    def visit(node, prefix=""):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                start = min([d.lineno for d in child.decorator_list] + [child.lineno])
                end = getattr(child, "end_lineno", child.lineno) or child.lineno
                name = f"{prefix}{child.name}"
                if isinstance(child, ast.ClassDef):
                    header_end = min([c.lineno - 1 for c in child.body] + [end]) if child.body else end
                    spans.append((start, max(start, header_end), name))
                    visit(child, name + ".")
                elif end - start > WINDOW * 3:              # a very long function: its windows
                    spans.extend((s, min(end, s + WINDOW - 1), name) for s in range(start, end + 1, STEP))
                else:
                    spans.append((start, end, name))
    visit(tree)
    covered = set()
    for start, end, _ in spans:
        covered.update(range(start, end + 1))
    lines = text.count("\n") + 1
    loose = [n for n in range(1, lines + 1) if n not in covered]       # module level code and constants
    block: list[int] = []
    for n in loose + [None]:
        if n is not None and (not block or n == block[-1] + 1) and len(block) < WINDOW:
            block.append(n)
            continue
        if block and len(block) >= 2:
            spans.append((block[0], block[-1], ""))
        block = [n] if n is not None else []
    return spans


def _windows(lines: int) -> list[tuple[int, int, str]]:
    return [(s, min(lines, s + WINDOW - 1), "") for s in range(1, max(lines, 1) + 1, STEP)]


_SYMBOL_LINE = re.compile(r"^\s*(?:export\s+)?(?:async\s+)?(?:function|class|def|func|fn|interface|type|struct|enum|"
                          r"public|private|protected|static|const|let|var)\b[^\n]*?([A-Za-z_][\w]*)\s*[=(<{:]",
                          re.MULTILINE)


def chunk_file(rel: str, text: str) -> list[Chunk]:
    lines = text.splitlines()
    spans = _python_chunks(text) if rel.endswith((".py", ".pyi")) else []
    if not spans:
        spans = _windows(len(lines))
    path_terms = set(tokens(rel.replace("/", " ").replace(".", " ")))
    chunks = []
    for start, end, symbol in spans:
        body = "\n".join(lines[start - 1:end])
        if not body.strip():
            continue
        if not symbol:
            found = _SYMBOL_LINE.search(body)
            symbol = found.group(1) if found else ""
        words = tokens(body)
        counts = Counter(words)
        for term in path_terms:                         # the path describes every chunk of the file
            counts[term] += 1
        chunks.append(Chunk(rel, start, end, symbol, counts, max(1, len(words)),
                            set(tokens(symbol)) | path_terms, hashlib.sha1(body.encode("utf-8")).hexdigest()[:16]))
    return chunks


# --------------------------------------------------------------------------- the index
class Index:
    def __init__(self, root: Path):
        self.root = root
        self.files: dict[str, tuple[int, int, list[Chunk]]] = {}
        self.df: Counter = Counter()
        self.chunks: list[Chunk] = []
        self.avg = 1.0

    def refresh(self) -> None:
        seen = set()
        changed = False
        for path in iter_project_files(self.root, max_files=MAX_FILES):
            rel = path.relative_to(self.root).as_posix()
            if path.suffix.lower() not in TEXT_SUFFIXES or is_private_path(rel, self.root):
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            if stat.st_size > MAX_FILE_BYTES:
                continue
            seen.add(rel)
            known = self.files.get(rel)
            if known and known[0] == stat.st_mtime_ns and known[1] == stat.st_size:
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if "\x00" in text[:2000]:
                continue
            self.files[rel] = (stat.st_mtime_ns, stat.st_size, chunk_file(rel, text))
            changed = True
        for rel in [r for r in self.files if r not in seen]:
            del self.files[rel]
            changed = True
        if changed or not self.chunks:
            self.chunks = [c for _, _, chunks in self.files.values() for c in chunks]
            self.df = Counter(term for c in self.chunks for term in c.counts)
            self.avg = sum(c.length for c in self.chunks) / max(1, len(self.chunks))

    def bm25(self, terms: dict[str, tuple[float, int]]) -> list[tuple[float, Chunk]]:
        n = max(1, len(self.chunks))
        idf = {t: math.log(1 + (n - self.df[t] + 0.5) / (self.df[t] + 0.5)) for t in terms if self.df.get(t)}
        scored = []
        for chunk in self.chunks:
            best: dict[int, float] = {}
            for term, idf_t in idf.items():
                tf = chunk.counts.get(term)
                if not tf:
                    continue
                weight, concept = terms[term]
                norm = tf * (_K1 + 1) / (tf + _K1 * (1 - _B + _B * chunk.length / self.avg))
                value = weight * idf_t * norm * (1.6 if term in chunk.name_terms else 1.0)
                best[concept] = max(best.get(concept, 0.0), value)
            if best:
                scored.append((sum(best.values()) * (1 + 0.2 * (len(best) - 1)), chunk))   # several ideas: better
        return scored


_INDEXES: dict[str, Index] = {}
_LOCK = threading.Lock()


def get_index(root: str | Path) -> Index:
    root = Path(root).resolve()
    key = str(root).casefold()
    with _LOCK:
        index = _INDEXES.get(key)
        if index is None:
            if len(_INDEXES) >= 4:
                _INDEXES.pop(next(iter(_INDEXES)))
            index = _INDEXES[key] = Index(root)
        index.refresh()
        return index


# --------------------------------------------------------------------------- optional local embeddings
def embed_model() -> str:
    value = os.getenv("HUB_EMBED_MODEL", "").strip()
    return value.split(":", 1)[1] if value.casefold().startswith("ollama:") else ""


def _ollama_embed(model: str, texts: list[str], timeout: float = 60) -> list[list[float]]:
    from .providers import base_url
    url = base_url("ollama").rstrip("/").removesuffix("/v1") + "/api/embed"
    body = json.dumps({"model": model, "input": texts}).encode("utf-8")
    request = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8")).get("embeddings", [])


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def _vectors(index: Index, chunks: list[Chunk], model: str, embed) -> dict[str, list[float]]:
    from .memory.store import data_dir
    folder = data_dir() / "index"
    folder.mkdir(parents=True, exist_ok=True)
    root_key = hashlib.sha1(str(index.root).casefold().encode()).hexdigest()[:10]
    model_key = re.sub(r"[^\w.-]", "_", model)
    path = folder / f"{root_key}-{model_key}.json"
    try:
        cache = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cache = {}
    missing = [c for c in chunks if c.text_hash not in cache]
    for i in range(0, len(missing), 32):
        batch = missing[i:i + 32]
        texts = []
        for c in batch:
            try:
                lines = (index.root / c.rel).read_text(encoding="utf-8", errors="ignore").splitlines()
            except OSError:
                lines = []
            texts.append(f"{c.rel} {c.symbol}\n" + "\n".join(lines[c.start - 1:c.end])[:2000])
        for c, vector in zip(batch, embed(model, texts)):
            cache[c.text_hash] = vector
    if missing:
        path.write_text(json.dumps(cache), encoding="utf-8")
    return cache


# --------------------------------------------------------------------------- search
def _best_lines(root: Path, chunk: Chunk, terms: dict[str, tuple[float, int]], limit: int = 3) -> list[tuple[int, str]]:
    try:
        lines = (root / chunk.rel).read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return []
    scored = []
    for n in range(chunk.start, min(chunk.end, len(lines)) + 1):
        line = lines[n - 1]
        words = set(tokens(line))
        score = sum(w for t, (w, _) in terms.items() if t in words)
        if score:
            scored.append((score, n, line.strip()[:200]))
    best = sorted(scored, key=lambda s: (-s[0], s[1]))[:limit]
    if not best and chunk.start <= len(lines):
        return [(chunk.start, lines[chunk.start - 1].strip()[:200])]
    return sorted((n, text) for _, n, text in best)


def search(root: str | Path, query: str, limit: int = 8, embed=None) -> list[Hit]:
    terms = query_terms(query)
    if not terms:
        return []
    index = get_index(root)
    scored = index.bm25(terms)
    scored.sort(key=lambda s: -s[0])
    model = embed_model()
    if model:
        candidates = [c for _, c in scored[:60]] or index.chunks[:200]
        try:
            embedder = embed or _ollama_embed
            vectors = _vectors(index, candidates, model, embedder)
            query_vector = embedder(model, [query])[0]
            top = max((s for s, _ in scored[:60]), default=1.0) or 1.0
            lexical = {id(c): s / top for s, c in scored[:60]}
            scored = [(0.5 * lexical.get(id(c), 0.0) + 0.5 * max(0.0, _cosine(vectors.get(c.text_hash, []),
                                                                             query_vector)), c) for c in candidates]
            scored.sort(key=lambda s: -s[0])
        except Exception:
            swallowed()                                   # Ollama not running: lexical ranking only
    hits, per_file = [], Counter()
    for score, chunk in scored:
        if per_file[chunk.rel] >= 2:
            continue                               # variety: at most two chunks of one file
        per_file[chunk.rel] += 1
        hits.append(Hit(chunk.rel, chunk.start, chunk.end, chunk.symbol, round(score, 2),
                        _best_lines(index.root, chunk, terms)))
        if len(hits) >= limit:
            break
    return hits


def render_hits(hits: list[Hit]) -> str:
    out = []
    for hit in hits:
        symbol = f" `{hit.symbol}`" if hit.symbol else ""
        out.append(f"{hit.rel}:L{hit.start}-{hit.end}{symbol}")
        out.extend(f"  L{n}: {text}" for n, text in hit.lines)
    return "\n".join(out)
