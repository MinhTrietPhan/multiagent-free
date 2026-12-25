"""«theo dõi repo X, có bản mới thì báo tôi»: GitHub's public API every half hour, 0 requests to a model, no key.

Only the name of the repository leaves this computer. What was there when the user asked is not news. Releases by default
(tags, then commits, for a repository without any); commits, issues or pull requests when the sentence says so.
"""
from __future__ import annotations

import re
import subprocess
from datetime import datetime

from . import until

EVERY = 1800
MOST = 5                                                   # shown in one message
WORDS = {"release": "bản mới", "commit": "commit mới", "issue": "issue mới", "pull": "pull request mới"}
_FOLLOW = re.compile(r"\b(?:theo doi|canh|canh chung|giam sat|trong chung|de y)\b")
_REPO = re.compile(r"github\.com/[\w.-]+/[\w.-]+|\b(?:repo|repository|github)\b")
_TELL = re.compile(r"\b(?:bao (?:cho )?(?:toi|minh|em)|thong bao|nhan (?:cho )?(?:toi|minh)|bao tin)\b")
_NEW = re.compile(r"\b(?:ban moi|phien ban moi|release|cap nhat|commit|issue|pull request|pr|thay doi|co gi moi|moi thi|push)\b")
_NOT = re.compile(r"\b(?:viet|tao|code (?!moi)|them|ham|script|cach|the nao|la gi)\b")


def _api(path: str, get=None):
    if get is None:
        from .agents.research.collectors.sites import _get as get
    return get("https://api.github.com" + path, accept="application/vnd.github+json").json()


def _what(said: str) -> str:
    return "commit" if re.search(r"\b(?:commit|push|code moi|thay doi code)\b", said) else "pull" if re.search(r"\b(?:pull request|pr)\b", said) else "issue" if re.search(r"\bissue\b", said) else "release"


def latest(repo: str, what: str, get=None) -> list[dict]:
    """Newest first: {id, title, at, link, text}."""
    if what == "release":
        rows = [r for r in _api(f"/repos/{repo}/releases?per_page=20", get) if not r.get("draft")]
        rows = [r for r in rows if not r.get("prerelease")] or rows
        return [{"id": str(r["id"]), "title": r.get("name") or r["tag_name"], "at": r.get("published_at") or "", "link": r["html_url"], "text": r.get("body") or ""} for r in rows]
    if what == "tag":
        return [{"id": r["name"], "title": r["name"], "at": "", "link": f"https://github.com/{repo}/releases/tag/{r['name']}", "text": ""} for r in _api(f"/repos/{repo}/tags?per_page=20", get)]
    if what == "commit":
        return [{"id": r["sha"], "title": r["commit"]["message"].split("\n")[0], "at": r["commit"]["committer"]["date"], "link": r["html_url"], "text": ""} for r in _api(f"/repos/{repo}/commits?per_page=20", get)]
    rows = _api(f"/repos/{repo}/{'pulls' if what == 'pull' else 'issues'}?state=open&sort=created&direction=desc&per_page=30", get)
    return [{"id": str(r["id"]), "title": f"#{r['number']} {r['title']}", "at": r["created_at"], "link": r["html_url"], "text": ""} for r in rows if what == "pull" or "pull_request" not in r]


def _plain(text: str, most: int = 350) -> str:
    """The first words of the release notes, without markdown and links."""
    text = re.sub(r"<[^>]+>|!\[[^\]]*\]\([^)]*\)", " ", text or "")
    text = re.sub(r"https?://\S+", " ", re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text))
    lines = [re.sub(r"^[#>*\-\s]+", "", line).replace("**", "").replace("`", "").strip() for line in text.splitlines()]
    short = " · ".join(line for line in lines if line)
    return short if len(short) <= most else short[:most].rsplit(" ", 1)[0] + "…"


def _day(at: str) -> str:
    return f" ({at[8:10]}/{at[5:7]}/{at[:4]})" if len(at) >= 10 else ""


def _message(repo: str, what: str, fresh: list[dict]) -> str:
    head = f"🆕 **{repo}** có {WORDS.get(what, 'bản mới')}" + (f" ({len(fresh)})" if len(fresh) > 1 else "") + ":"
    lines = [f"- [{r['title'][:120].replace('[', '(').replace(']', ')')}]({r['link']}){_day(r['at'])}" for r in fresh[:MOST]]
    if len(fresh) > MOST:
        lines.append(f"- … và {len(fresh) - MOST} mục nữa")
    notes = _plain(fresh[0]["text"])
    return "\n".join([head, *lines]) + (f"\n\n{notes}" if notes else "")


# --------------------------------------------------------------------------- setting it up
def _named(raw: str, said: str, ctx, get=None) -> str:
    """"owner/name" of the sentence: a link, owner/name, "repo này" of the project, or the best known repository of that name."""
    if found := re.search(r"github\.com/([\w.-]+)/([\w.-]+)", raw):
        return f"{found[1]}/{found[2].removesuffix('.git').rstrip('.,')}"
    if found := re.search(r"(?<![\w/.:\\])([A-Za-z0-9][\w-]{0,38})/([\w.-]+)", raw):
        return f"{found[1]}/{found[2].rstrip('.,')}"
    if re.search(r"\b(?:repo|github|project|du an)(?: cua (?:toi|minh))? (?:nay|hien tai)\b", said) and ctx.project:
        try:
            flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if hasattr(subprocess, "CREATE_NO_WINDOW") else {}
            url = subprocess.run(["git", "-C", str(ctx.project), "remote", "get-url", "origin"], capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL, **flags).stdout
        except (OSError, subprocess.SubprocessError):
            url = ""
        found = re.search(r"github\.com[:/]([\w.-]+)/([\w.-]+)", url)
        return f"{found[1]}/{found[2].removesuffix('.git')}" if found else ""
    if found := re.search(r"\b(?:repo|repository|github)(?: (?:cua|ten|la))? ([a-z][\w.-]+)", said):
        if found[1] in {"nay", "cua", "co", "neu", "khi", "xem", "do", "tren", "thi"}:
            return ""
        rows = _api(f"/search/repositories?q={found[1]}+in:name&sort=stars&per_page=10", get).get("items") or []
        best = next((r for r in rows if r["name"].casefold() == found[1]), None)
        return best["full_name"] if best else ""
    return ""


def start(repo: str, what: str, ctx, get=None) -> str:
    from .background import nobody_listening
    from .quick import Reply
    rows, note = latest(repo, what, get), ""
    if what == "release" and not rows:
        what = "tag"
        rows = latest(repo, what, get)
        if not rows:
            what, note = "commit", "Repo này chưa phát hành bản nào nên tôi canh commit mới.\n"
            rows = latest(repo, what, get)
    until.drop(lambda r: r["kind"] == "github" and r["repo"].casefold() == repo.casefold() and r["what"] == what)
    row = until.add("github", ctx, f"{WORDS.get(what, 'bản mới')} của {repo}", first=EVERY, repo=repo, what=what, seen=[r["id"] for r in rows], newest=rows[0]["at"] if rows else "")
    now = f"Mới nhất hiện giờ: [{rows[0]['title'][:100]}]({rows[0]['link']}){_day(rows[0]['at'])}." if rows else "Hiện chưa có gì."
    listening = nobody_listening(ctx)
    return Reply(f"👀 {note}Tôi canh {WORDS.get(what, 'bản mới')} của **{repo}**, 30 phút xem một lần, có là nhắn bạn (ban đêm thì sáng nhắn).\n{now}" + (f"\n{listening}" if listening else ""),
                 buttons=[[("✖ Thôi canh", f"/canh bo {row['id']}")]])


def natural(raw: str, said: str, ctx, get=None) -> str | None:
    named = re.search(r"(?<![\w/.:\\])[A-Za-z0-9][\w-]*/[\w.-]+", raw)
    if not (_FOLLOW.search(said) and (_REPO.search(said) or named and _NEW.search(said)) and (_NEW.search(said) or _TELL.search(said))) or _NOT.search(re.sub(r"https?://\S+", "", said)):
        return None
    try:
        repo = _named(raw, said, ctx, get)
        if not repo:
            return "Bạn muốn theo dõi repo nào? Gửi link GitHub hoặc tên dạng `chủ/tên-repo`, ví dụ «theo dõi repo langchain-ai/langgraph, có bản mới thì báo tôi»."
        return start(repo, _what(said), ctx, get)
    except ValueError as exc:                              # the list of watches is full
        return str(exc)
    except Exception as exc:
        kind = getattr(exc, "category", "")
        if kind == "not_found":
            return "Không thấy repo đó trên GitHub (sai tên, hoặc là repo riêng tư nên tôi không xem được). Chưa canh gì."
        if kind in {"rate_limited", "access_denied"}:
            return "GitHub đang giới hạn số lần hỏi từ mạng này (60 lần mỗi giờ). Chưa canh gì, bạn nói lại sau ít phút."
        if kind:
            return "Không nối được tới GitHub lúc này nên chưa canh gì. Bạn kiểm tra mạng rồi nói lại."
        raise


# --------------------------------------------------------------------------- looking
def look(row: dict, now: datetime, get=None):
    from . import alerts
    row["look"] = now.timestamp() + EVERY
    if alerts.quiet(now, alerts.settings()["quiet"]):
        return None                                        # told in the morning: nothing is marked as seen before
    try:
        rows = latest(row["repo"], row["what"], get)
    except Exception as exc:
        row["errors"] = row.get("errors", 0) + 1
        if getattr(exc, "category", "") == "not_found" and row["errors"] >= 3:
            row["over"] = True
            return f"⚠️ Repo **{row['repo']}** không còn trên GitHub (đã xoá, đổi tên hoặc chuyển thành riêng tư), nên tôi thôi canh."
        return f"⚠️ Cả ngày nay tôi không xem được **{row['repo']}** ({type(exc).__name__}). Tôi vẫn canh tiếp." if row["errors"] == 48 else None
    row["errors"] = 0
    if row["what"] == "commit":                            # a merge brings commits with old dates: what stands above the last known one is new
        fresh = rows[:next((n for n, r in enumerate(rows) if r["id"] in row["seen"]), len(rows))]
    else:                                                  # an issue that was closed lets an old one into the list: that is not news
        fresh = [r for r in rows if r["id"] not in row["seen"] and (not r["at"] or r["at"] >= row["newest"])]
    if not fresh:
        return None
    row["seen"], row["newest"] = [r["id"] for r in rows] + row["seen"][:30], max([row["newest"], *(r["at"] for r in fresh)])
    return _message(row["repo"], row["what"], fresh)
