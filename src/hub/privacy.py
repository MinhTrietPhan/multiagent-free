"""What may leave this machine, and in which form.

Two layers, both deterministic Python:

1. **Paths.** ``is_secret_path`` (credentials by name) and ``is_private_path``
   (secrets + ``HUB_PRIVATE_GLOBS`` + the project's ``.hubignore``) decide which
   files an agent may read at all. Every agent that can send file content to a
   cloud model goes through these two functions.
2. **Content.** ``Redactor`` replaces secrets and personal data inside any text
   with reversible placeholders such as ``⟦KEY_1⟧`` before it is sent, and
   restores them in the model's answer. The model never sees the value, yet a
   patch that copies a redacted line still applies to the real file.

The gateway in ``model_router`` applies the redactor to every LLM call, so an
agent cannot bypass it by accident.
"""
from __future__ import annotations

import copy
import fnmatch
import math
import os
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Any

# --------------------------------------------------------------------------- paths
SECRET_NAMES = (
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore",
    "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*", ".netrc", ".npmrc", ".pypirc", ".htpasswd",
    "credentials", "credentials.*", "*credentials*.json", "secrets", "secrets.*", "secret.*",
    "*.secret", "*.secrets", "service-account*.json", "service_account*.json",
    "client_secret*.json", "token.json", "*.tfvars", "*.tfstate", "*.kdbx",
)
SECRET_DIRS = {".ssh", ".aws", ".gnupg", ".kube"}
TEMPLATE_SUFFIXES = (".example", ".sample", ".template", ".dist")  # .env.example holds no secrets
PRIVATE_FILE = ".hubignore"


def is_secret_name(name: str) -> bool:
    """True when a bare file name looks like a credential store."""
    folded = (name or "").casefold()
    if not folded:
        return False
    if folded.startswith(".env") and folded.endswith(TEMPLATE_SUFFIXES):
        return False
    return any(fnmatch.fnmatchcase(folded, pattern) for pattern in SECRET_NAMES)


def is_secret_path(rel: str | Path) -> bool:
    parts = [p for p in PurePosixPath(str(rel).replace("\\", "/")).parts if p not in ("/", "")]
    if any(p.casefold() in SECRET_DIRS for p in parts[:-1]):
        return True
    return bool(parts) and is_secret_name(parts[-1])


@lru_cache(maxsize=64)
def _hubignore_cached(root_text: str, stamp: int) -> tuple[str, ...]:
    try:
        lines = (Path(root_text) / PRIVATE_FILE).read_text(encoding="utf-8").splitlines()
    except OSError:
        return ()
    return tuple(line.strip().replace("\\", "/") for line in lines
                 if line.strip() and not line.lstrip().startswith("#"))


def private_patterns(root: str | Path | None = None) -> tuple[str, ...]:
    """Globs that must never be sent: HUB_PRIVATE_GLOBS + <root>/.hubignore."""
    env = tuple(p.strip().replace("\\", "/") for p in re.split(r"[;,]", os.getenv("HUB_PRIVATE_GLOBS", ""))
                if p.strip())
    if root is None:
        return env
    path = Path(root) / PRIVATE_FILE
    try:
        stamp = path.stat().st_mtime_ns
    except OSError:
        return env
    return env + _hubignore_cached(str(Path(root).resolve()), stamp)


def _match(rel: str, pattern: str) -> bool:
    pattern = pattern.strip().lstrip("/")
    if not pattern:
        return False
    parts = [p for p in rel.split("/") if p]
    if pattern.endswith("/**"):
        pattern = pattern[:-3]
    pattern = pattern.rstrip("/")
    if "/" in pattern:
        return (fnmatch.fnmatchcase(rel, pattern) or rel == pattern or rel.startswith(pattern + "/")
                or any(fnmatch.fnmatchcase("/".join(parts[:i]), pattern) for i in range(1, len(parts))))
    return any(fnmatch.fnmatchcase(part, pattern) for part in parts)


def is_private_path(rel: str | Path, root: str | Path | None = None) -> bool:
    """Secret by name, or listed in HUB_PRIVATE_GLOBS / <root>/.hubignore."""
    text = str(rel).replace("\\", "/").strip("/")
    if is_secret_path(text):
        return True
    return any(_match(text, pattern) for pattern in private_patterns(root))


def is_private_in_repo(rel: str | Path, top: str | Path) -> bool:
    """The same for a path inside a repository: the .hubignore of every folder on the way to the file counts, so a
    project that is one folder of a larger repository keeps its own list."""
    parts = [p for p in str(rel).replace("\\", "/").split("/") if p]
    folder = Path(top)
    for i in range(max(1, len(parts))):
        if is_private_path("/".join(parts[i:]), folder):
            return True
        folder = folder / parts[i] if parts else folder
    return False


# --------------------------------------------------------------------------- content
PLACEHOLDER = re.compile(r"⟦\s*([A-Z]+)_(\d+)\s*⟧")

_PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]+?-----END [A-Z0-9 ]*PRIVATE KEY-----")
_KEY_PATTERNS = (
    re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"),                          # Google API key
    re.compile(r"\bsk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_\-]{20,}"),  # OpenAI / Anthropic / Stripe
    re.compile(r"\bgsk_[A-Za-z0-9]{20,}"),                              # Groq (OpenRouter keys are sk-or-…)
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),                     # GitHub tokens
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}\b"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),                       # AWS access key id
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"),                    # Slack
    re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b"),                      # Telegram bot token
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),  # JWT
    re.compile(r"\bhf_[A-Za-z0-9]{30,}\b"),                             # Hugging Face
)
_URL_CREDENTIALS = re.compile(r"(?P<scheme>\b[a-zA-Z][a-zA-Z0-9+.-]*://)(?P<cred>[^\s:/@'\"]+:[^\s@/'\"]+)@")
# The secret word must END the name: `db_password`, `API_KEY`, `bot_token` — not `tokenizer` or `author`.
_SECRET_NAME = (r"[A-Za-z0-9_]*?(?:password|passwd|pwd|secret|token|api[_-]?key|apikey|access[_-]?key|"
                r"private[_-]?key|secret[_-]?key|client[_-]?secret|credentials?)")
_ASSIGNMENT = re.compile(
    r"(?i)(?P<name>\b" + _SECRET_NAME + r")\b"
    r"(?P<sep>[\"']?\s*[:=]\s*)(?P<quote>[\"'])(?P<value>[^\"'\s]{6,})(?P=quote)"
)
_ENV_ASSIGNMENT = re.compile(r"(?im)^(?P<name>\s*(?:export\s+)?" + _SECRET_NAME + r")(?P<sep>\s*=\s*)(?P<value>[^\s\"'#]{6,})(?=[ \t]*$)")
# Without quotes: "Password=…;" of a connection string, "password: …" of YAML, "DB_PASSWORD=… # prod", "?token=…"
_LOOSE_NAME = r"(?P<name>\b(?:" + _SECRET_NAME + r"|m[ậa]t kh[ẩa]u(?: \w+){0,3}?)\b[\"']?)"
_YAML_LINE = re.compile(r"(?im)^(?P<lead>[ \t]*(?:-[ \t]+)?)" + _LOOSE_NAME + r"(?P<sep>:[ \t]+)(?P<value>[^\s\"'#;,][^\s\"';,]{5,})(?=[ \t]*(?:#.*)?$)")
_LOOSE = re.compile(r"(?i)" + _LOOSE_NAME + r"(?P<sep>[ \t]*[:=][ \t]*)(?P<value>(?![=>])[^\s\"';]{6,})(?P<end>;?)")
# What stands there in code: a call, an index, an attribute, a type, a file
_CODE_VALUE = re.compile(r"!*[A-Za-z_][\w.]*[(\[]|[A-Za-z_]\w*(?:\??\.[A-Za-z_]\w*)+$|(?:[A-Z][a-z]+)+$|\.{0,2}/|~/|[A-Za-z]:\\|\w+://|"
                         r"(?i:string|integer|number|boolean|object|bytes|required|optional|undefined|varchar|unknown|secret|password)$")
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_VN = re.compile(r"(?<![\w.+])(?:\+84|0084|0)(?:[35789])(?:[ .-]?\d){8}(?![\w])")
_HOME_PATHS = (
    re.compile(r"(?i)(?P<prefix>\b[A-Z]:(?:\\\\|\\|/)(?:Users|Documents and Settings)(?:\\\\|\\|/))(?P<user>[^\\/\s\"'<>|:*?]+)"),
    re.compile(r"(?P<prefix>(?<![\w.])/(?:home|Users)/)(?P<user>[A-Za-z0-9._-]+)"),
)
_TOKEN = re.compile(r"[A-Za-z0-9+/_=\-]{24,}")
_SAFE_VALUE = re.compile(r"^(?:[A-Z][A-Z0-9_]*|\$.*|<.*>|\{.*\}|\*+|x+|\.+)$")
_SAFE_EMAIL_DOMAINS = ("example.com", "example.org", "example.net", "noreply.github.com",
                       "anthropic.com", "users.noreply.github.com")


def _enabled() -> bool:
    return os.getenv("HUB_REDACT", "true").strip().lower() not in {"0", "false", "no", "off"}


def redaction_enabled() -> bool:
    return _enabled()


def _flag(name: str, default: bool = True) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def _entropy(text: str) -> float:
    counts = Counter(text)
    total = len(text)
    return -sum(n / total * math.log2(n / total) for n in counts.values())


def looks_random(token: str) -> bool:
    """High-entropy credential-like token (mixed case + digits). Hex hashes and identifiers pass."""
    if len(token) < 24 or "__" in token:
        return False
    if not (re.search(r"[a-z]", token) and re.search(r"[A-Z]", token) and re.search(r"\d", token)):
        return False
    digits = sum(ch.isdigit() for ch in token)
    return digits >= 3 and _entropy(token) >= 4.0


def _known_paths() -> list[str]:
    """Machine-specific directories whose names reveal the user (home, workspaces, data dir)."""
    paths: list[str] = []
    candidates = [str(Path.home())]
    candidates += [p for p in os.getenv("HUB_WORKSPACE_ROOTS", "").split(";") if p.strip()]
    if os.getenv("HUB_DATA_DIR"):
        candidates.append(os.getenv("HUB_DATA_DIR", ""))
    for raw in candidates:
        try:
            value = str(Path(raw.strip()).expanduser().resolve())
        except (OSError, RuntimeError):
            continue
        # A drive root or "/" reveals nothing and would match every path.
        if len(Path(value).parts) < 2:
            continue
        for form in {value, value.replace("\\", "/"), value.replace("\\", "\\\\")}:
            if form not in paths:
                paths.append(form)
    return sorted(paths, key=len, reverse=True)


def _extra_terms() -> list[str]:
    raw = os.getenv("HUB_REDACT_TERMS", "")
    return sorted({t.strip() for t in re.split(r"[;,]", raw) if len(t.strip()) >= 3}, key=len, reverse=True)


class Redactor:
    """Reversible redaction for one LLM call (same value -> same placeholder)."""

    def __init__(self, enabled: bool | None = None):
        self.enabled = _enabled() if enabled is None else enabled
        self.mapping: dict[str, str] = {}      # placeholder -> original
        self._reverse: dict[tuple[str, str], str] = {}
        self._numbers: Counter[str] = Counter()
        self.counts: Counter[str] = Counter()
        self._paths = _known_paths() if self.enabled else []
        self._terms = _extra_terms() if self.enabled else []

    # -- placeholders ------------------------------------------------------
    def _hold(self, kind: str, value: str) -> str:
        key = (kind, value)
        if key not in self._reverse:
            self._numbers[kind] += 1
            placeholder = f"⟦{kind}_{self._numbers[kind]}⟧"
            self._reverse[key] = placeholder
            self.mapping[placeholder] = value
        self.counts[kind] += 1
        return self._reverse[key]

    # -- redact ------------------------------------------------------------
    def redact(self, text: str) -> str:
        if not self.enabled or not isinstance(text, str) or not text:
            return text
        text = _PRIVATE_KEY.sub(lambda m: self._hold("KEY", m.group(0)), text)
        for pattern in _KEY_PATTERNS:
            text = pattern.sub(lambda m: self._hold("KEY", m.group(0)), text)
        text = _URL_CREDENTIALS.sub(lambda m: m.group("scheme") + self._hold("CRED", m.group("cred")) + "@", text)
        text = _ASSIGNMENT.sub(self._assignment, text)
        text = _ENV_ASSIGNMENT.sub(self._env_assignment, text)
        text = _YAML_LINE.sub(self._yaml_line, text)
        text = _LOOSE.sub(self._loose, text)
        for value in self._paths:
            if value in text:
                text = text.replace(value, self._hold("PATH", value))
        for pattern in _HOME_PATHS:
            text = pattern.sub(lambda m: m.group("prefix") + self._hold("USER", m.group("user")), text)
        if _flag("HUB_REDACT_EMAIL"):
            text = _EMAIL.sub(self._email, text)
        if _flag("HUB_REDACT_PHONE"):
            text = _PHONE_VN.sub(lambda m: self._hold("PHONE", m.group(0)), text)
        for term in self._terms:
            text = re.sub(re.escape(term), lambda m: self._hold("TERM", m.group(0)), text, flags=re.IGNORECASE)
        if _flag("HUB_REDACT_ENTROPY"):
            text = _TOKEN.sub(lambda m: self._hold("SECRET", m.group(0)) if looks_random(m.group(0)) else m.group(0), text)
        return text

    def _assignment(self, match: re.Match) -> str:
        value = match.group("value")
        if PLACEHOLDER.search(value) or _SAFE_VALUE.match(value):
            return match.group(0)
        quote = match.group("quote")
        return f"{match.group('name')}{match.group('sep')}{quote}{self._hold('SECRET', value)}{quote}"

    def _env_assignment(self, match: re.Match) -> str:
        value = match.group("value")
        if PLACEHOLDER.search(value) or _SAFE_VALUE.match(value):
            return match.group(0)
        return f"{match.group('name')}{match.group('sep')}{self._hold('SECRET', value)}"

    def _hold_loose(self, value: str, whole: bool) -> str | None:
        """The placeholder, None when the value is a placeholder already, a variable or a piece of code.
        ``whole``: nothing was cut off, so a bracket that stays open is not a call."""
        if whole and any(value.count(a) > value.count(b) for a, b in ("()", "[]")):
            return self._hold("SECRET", value)
        constant = _SAFE_VALUE.match(value) and not (value.isalnum() and re.search(r"\d", value))
        return None if constant or PLACEHOLDER.search(value) or _CODE_VALUE.match(value) else self._hold("SECRET", value)

    def _yaml_line(self, match: re.Match) -> str:
        held = self._hold_loose(match["value"], whole=True)
        return f"{match['lead']}{match['name']}{match['sep']}{held}" if held else match[0]

    def _loose(self, match: re.Match) -> str:
        value, end = match["value"], match["end"]
        connection = match["sep"] == "=" and bool(end)
        if not connection:                                    # "Password=…;" is a connection string: anything may be in it
            kept = value.rstrip(",.)]}")
            value, end = kept, value[len(kept):] + end
            if len(value) < 6 or not re.search(r"[\d@!$%^&*+~?#]", value):
                return match[0]
        held = self._hold_loose(value, whole=connection)
        return f"{match['name']}{match['sep']}{held}{end}" if held else match[0]

    def _email(self, match: re.Match) -> str:
        value = match.group(0)
        local, _, domain = value.partition("@")
        if local.casefold() == "git" or domain.casefold().endswith(_SAFE_EMAIL_DOMAINS):
            return value
        return self._hold("EMAIL", value)

    def redact_input(self, data: Any) -> Any:
        """Redact a prompt string or a list of chat messages (returns copies, never mutates)."""
        if not self.enabled:
            return data
        if isinstance(data, str):
            return self.redact(data)
        if isinstance(data, (list, tuple)):
            return type(data)(self.redact_input(item) for item in data)
        content = getattr(data, "content", None)
        if content is None:
            return data
        new_content = self._redact_content(content)
        if new_content is content:
            return data
        if hasattr(data, "model_copy"):
            return data.model_copy(update={"content": new_content})
        clone = copy.copy(data)
        clone.content = new_content
        return clone

    def _redact_content(self, content):
        if isinstance(content, str):
            new = self.redact(content)
            return content if new == content else new
        if isinstance(content, list):
            changed = False
            blocks = []
            for block in content:
                if isinstance(block, str):
                    new = self.redact(block)
                elif isinstance(block, dict) and isinstance(block.get("text"), str):
                    new = {**block, "text": self.redact(block["text"])}
                else:
                    new = block
                changed = changed or new != block
                blocks.append(new)
            return blocks if changed else content
        return content

    # -- restore -----------------------------------------------------------
    def restore(self, text: str) -> str:
        if not self.mapping or not isinstance(text, str) or "⟦" not in text:
            return text

        def put_back(match: re.Match) -> str:
            return self.mapping.get(f"⟦{match.group(1)}_{match.group(2)}⟧", match.group(0))

        return PLACEHOLDER.sub(put_back, text)

    def restore_obj(self, obj: Any) -> Any:
        """Restore placeholders inside a model answer: str, list, dict, message or pydantic object."""
        if not self.mapping:
            return obj
        if isinstance(obj, str):
            return self.restore(obj)
        if isinstance(obj, list):
            return [self.restore_obj(item) for item in obj]
        if isinstance(obj, tuple):
            return tuple(self.restore_obj(item) for item in obj)
        if isinstance(obj, dict):
            return {key: self.restore_obj(value) for key, value in obj.items()}
        fields = getattr(type(obj), "model_fields", None)
        if fields is not None and hasattr(obj, "model_copy"):
            update = {name: self.restore_obj(getattr(obj, name)) for name in fields if hasattr(obj, name)}
            return obj.model_copy(update=update)
        if hasattr(obj, "content"):
            clone = copy.copy(obj)
            try:
                clone.content = self.restore_obj(obj.content)
            except (AttributeError, TypeError):
                return obj
            return clone
        return obj


def has_placeholder(text: str) -> bool:
    return isinstance(text, str) and bool(PLACEHOLDER.search(text))


def redact_text(text: str) -> tuple[str, Counter]:
    """One-shot helper (no restore needed): returns (redacted text, counts by kind)."""
    redactor = Redactor()
    return redactor.redact(text), redactor.counts
