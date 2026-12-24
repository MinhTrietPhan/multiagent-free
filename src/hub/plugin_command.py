"""/plugin: install, switch and remove plugins from any chat (the same work as Cài đặt > Plugin, ``hub.plugins``).

    /plugin                                 what is installed
    /plugin <link GitHub | chủ/repo | thư mục>   look inside, nothing is installed yet; then /plugin cài (or the button)
    /plugin <số> · /plugin tìm <từ>         choose from a repository that lists several plugins
    /plugin bật|tắt <tên>                   a plugin, or one skill
    /plugin cập nhật <tên> · /plugin gỡ <tên>

0 requests. Only the user starts it: the chat model has no such command (``act.ACTIONS``), a schedule may only list, and
on Telegram it asks for the PIN.
"""
from __future__ import annotations

import re
import unicodedata

from . import plugins
from .guard import needs_pin
from .progress import report as progress
from .schedules import fold

HELP = ("- `/plugin <link GitHub hoặc thư mục>` xem bên trong rồi mới cài\n- `/plugin bật <tên>` · `/plugin tắt <tên>` (plugin hoặc một skill)\n"
        "- `/plugin cập nhật <tên>` · `/plugin gỡ <tên>`")
SHOWN, BUTTONS = 20, 8
_last: dict[tuple, dict] = {}                 # what each chat looked at last: {"token", "choices"}
_TOKEN = re.compile(r"[0-9a-f]{16}")
_VERBS = [(name, re.compile(rf"(?:{words})(?:\s+(.*))?", re.DOTALL)) for name, words in (
    ("sure", "go-luon"), ("remove", "go bo|go|xoa|remove|uninstall"), ("update", "cap nhat|update"), ("on", "bat|on|enable"), ("off", "tat|off|disable"),
    ("pick", "chon"), ("search", "tim|search|find"), ("install", "cai dat|cai|install|them|add"), ("list", "xem|list|danh sach"))]


def _reply(text: str, buttons=(), ok: bool = True):
    from .quick import Reply
    return Reply(text, buttons=buttons, ok=ok)


def _short(text: str, limit: int = 110) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


# ------------------------------------------------------------------ what is shown
def _installed() -> str:
    rows, buttons = [], []
    for item in plugins.state():
        servers = f", {len(item['servers'])} kết nối" if item["servers"] else ""
        rows.append(f"- {'🟢' if item['on'] else '⚪'} **{item['name']}** · {len(item['skills'])} skill{servers}"
                    + (f": {_short(item['description'], 90)}" if item["description"] else ""))
        buttons.append([(f"{'Tắt' if item['on'] else 'Bật'} {item['name']}"[:30], f"/plugin {'tắt' if item['on'] else 'bật'} {item['name']}")])
    return _reply("🧩 **Plugin**\n" + ("\n".join(rows) or "Chưa cài plugin nào.") + "\n\n" + HELP, buttons[:BUTTONS])


def _plugin(found: dict, key: tuple) -> str:
    _last[key] = {**_last.get(key, {}), "token": found["token"]}
    skills, servers = found["skills"], found["servers"]
    about = " · ".join(x for x in (found["version"] and f"bản {found['version']}", found["author"]) if x)
    lines = [f"🧩 **{found['name']}**" + (f" ({about})" if about else "") + (": " + _short(found["description"], 250) if found["description"] else "")]
    if skills:
        lines += ["", f"{len(skills)} skill:", *(f"- `{s['name']}`: {_short(s['description'])}" for s in skills[:12])]
        lines += [f"- … và {len(skills) - 12} skill nữa"] * (len(skills) > 12)
    if servers:
        lines += ["", "Kết nối kèm theo (cài xong vẫn tắt, bạn tự bật trong Cài đặt):",
                  *(f"- {s['name']}: {'chạy trên máy này: ' if s['local'] else ''}`{_short(s['runs'], 160)}`" for s in servers[:10])]
    if found["unused"]:
        lines += ["", f"Không dùng được ở đây: {', '.join(found['unused'])}."]
    lines += ["", "Chỉ cài từ nguồn bạn tin: skill là chỉ dẫn mà agent sẽ làm theo."
              + (" Plugin này đã cài, cài lại sẽ thay bản cũ." if found["installed"] else "") + " Cài: `/plugin cài`"]
    return _reply("\n".join(lines), [[("📥 Cài lại" if found["installed"] else "📥 Cài", f"/plugin cài {found['token']}")]])


def _choices(items: list[tuple[int, dict]], token: str, total: int) -> str:
    rows = [f"{n}. **{c['name']}**" + (f": {_short(c['description'], 90)}" if c["description"] else "") for n, c in items[:SHOWN]]
    more = f"\n… còn {len(items) - SHOWN} plugin nữa, lọc bằng `/plugin tìm <từ>`" if len(items) > SHOWN else ""
    buttons = [(f"{n}. {c['name']}"[:30], f"/plugin chọn {token} {n}") for n, c in items[:BUTTONS]]
    return _reply(f"📚 Danh sách này có {total} plugin. Xem một cái: `/plugin <số>`\n" + "\n".join(rows) + more, [buttons[i:i + 2] for i in range(0, len(buttons), 2)])


# ------------------------------------------------------------------ what it does
def _look(source: str, key: tuple) -> str:
    progress("Đang xem plugin…")
    found = plugins.look(source)
    if "plugin" in found:
        return _plugin(found["plugin"], key)
    _last[key] = {"list": found["token"], "choices": found["choices"]}
    return _choices(list(enumerate(found["choices"], 1)), found["token"], len(found["choices"]))


def _pick(rest: str, key: tuple) -> str:
    seen, words = _last.get(key) or {}, rest.split()
    if len(words) == 2 and words[0] != seen.get("list"):             # a button of an older list
        raise plugins.PluginError("Danh sách này đã cũ, hãy xem lại link.")
    choices, number = seen.get("choices") or [], int(words[-1]) if words and words[-1].isdigit() else 0
    if not choices:
        raise plugins.PluginError("Chưa xem danh sách nào. Gõ `/plugin <link GitHub>` trước.")
    if not 1 <= number <= len(choices):
        raise plugins.PluginError(f"Danh sách không có số {number}, chỉ từ 1 đến {len(choices)}.")
    choice = choices[number - 1]
    progress(f"Đang xem {choice['name']}…")
    if choice["inside"]:
        return _plugin(plugins.look_inside(seen["list"], choice["inside"])["plugin"], key)
    found = plugins.look(choice["link"])
    if "plugin" not in found:
        raise plugins.PluginError(f"«{choice['name']}» lại là một danh sách khác: `/plugin {choice['link']}`")
    return _plugin(found["plugin"], key)


def _search(words: str, key: tuple) -> str:
    seen, wanted = _last.get(key) or {}, fold(words).split()
    if not seen.get("choices"):
        raise plugins.PluginError("Chưa xem danh sách nào. Gõ `/plugin <link GitHub>` trước.")
    hits = [(n, c) for n, c in enumerate(seen["choices"], 1) if all(w in fold(f"{c['name']} {c['description']}") for w in wanted)]
    if not hits:
        raise plugins.PluginError(f"Trong danh sách không có plugin nào về «{words}».")
    return _choices(hits, seen["list"], len(seen["choices"]))


def _install(token: str, key: tuple) -> str:
    token = token or (_last.get(key) or {}).get("token", "")
    if not token:
        raise plugins.PluginError("Chưa xem plugin nào để cài. Gõ `/plugin <link GitHub hoặc thư mục>` trước.")
    name = plugins.install(token)
    item = next(p for p in plugins.state() if p["name"] == name)
    text = f"✅ Đã cài **{name}**."
    if item["skills"]:
        first = item["skills"][0]["name"]
        text += (f" {len(item['skills'])} skill: chat và `/code` tự dùng khi hợp với yêu cầu, hoặc gọi thẳng `/skill {first} <yêu cầu>`,"
                 f" `/code dùng skill {first} …`.")
    if item["servers"]:
        text += f" {len(item['servers'])} kết nối kèm theo đang tắt: bật trong Cài đặt → Kết nối."
    return _reply(text, [[(f"Tắt {name}"[:30], f"/plugin tắt {name}"), ("Xem plugin", "/plugin")]])


def _switch(name: str, on: bool) -> str:
    from .skills import SkillRegistry
    done, back = ("bật", "tắt") if on else ("tắt", "bật")
    if name in plugins.installed():
        plugins.switch_plugin(name, on)
        text = f"Đã {done} **{name}**."
    elif any(s.name == name for s in SkillRegistry().load_all(everything=True)):
        plugins.switch_skill(name, on)
        text = f"Đã {done} skill **{name}**."
    else:
        raise plugins.PluginError(f"Không có plugin hay skill «{name}». Xem tên: `/plugin`, `/skill`")
    return _reply(text, [[(f"{back.capitalize()} lại", f"/plugin {back} {name}")]] if len(f"/plugin {back} {name}".encode()) <= 62 else [])


def _ask_remove(name: str) -> str:
    item = next((p for p in plugins.state() if p["name"] == name), None)
    if item is None:
        raise plugins.PluginError(f"Không có plugin «{name}».")
    what = f"{len(item['skills'])} skill" + (f", {len(item['servers'])} kết nối và phần đăng nhập của chúng" if item["servers"] else "")
    return _reply(f"🗑 Gỡ **{name}** ({what})? Muốn tạm ngưng thì tắt là đủ. Gỡ hẳn: `/plugin go-luon {name}`",
                  [[("🗑 Gỡ hẳn", f"/plugin go-luon {name}"), ("Chỉ tắt", f"/plugin tắt {name}")]])


@needs_pin("plugin")
def plugin_command(arg: str, ctx) -> str:
    arg, key = unicodedata.normalize("NFC", arg or "").strip(), (getattr(ctx, "interface", ""), getattr(ctx, "chat_id", 0))
    # the verb is read without accents, what follows it stays as it was typed
    verb, rest = next(((name, arg[len(arg) - len(found[1]):].strip() if found[1] else "") for name, words in _VERBS
                       if len(folded := fold(arg)) == len(arg) and (found := words.fullmatch(folded))), ("", arg))
    if not arg or verb == "list":
        return _installed()
    if key[0] == "schedule":
        return _reply("Cài, gỡ hay bật tắt plugin thì bạn phải tự gõ, lịch hẹn không làm thay.", ok=False)
    try:
        if verb == "install" and rest and not _TOKEN.fullmatch(rest):
            verb = ""
        if verb == "pick" or not verb and rest.isdigit():
            return _pick(rest, key)
        if not verb:
            return _look(rest, key)
        if verb == "install":
            return _install(rest, key)
        if verb == "search":
            return _search(rest, key)
        name = rest.strip("`«»\"' ")
        if verb in {"on", "off"}:
            return _switch(name, verb == "on")
        if verb == "remove":
            return _ask_remove(name)
        if verb == "update":
            source = next((p["source"] for p in plugins.state() if p["name"] == name), None)
            if not source:
                raise plugins.PluginError(f"Không có plugin «{name}»." if source is None else f"Không rõ «{name}» được cài từ đâu, hãy xem lại link.")
            return _look(source, key)
        plugins.remove(name)
        return _reply(f"🗑 Đã gỡ **{name}**.")
    except plugins.PluginError as exc:
        return _reply(f"🧩 {exc}", ok=False)


# ------------------------------------------------------------------ plain sentences
_PLEASE = r"(?:hãy |giúp tôi |giùm tôi |cho tôi )?"
_WHAT = r"(?:repo |bộ |các |cái )?(?:plugin|skill)s?"
_END = r"(?: (?:đi|nhé|nha|giúp tôi|giùm tôi|với))*[.!]?"
_ADD = re.compile(rf"{_PLEASE}(?:cài đặt|cài|thêm|install) {_PLEASE}{_WHAT}(?: này| sau)?(?: (?:từ|ở|:))?:? ((?:https?://)?(?:www\.)?github\.com/\S+?|[\w-]+/[\w.-]+?){_END}", re.IGNORECASE)
_ONE = re.compile(rf"{_PLEASE}(gỡ|xoá|xóa|bật|tắt|cập nhật) plugin ([a-z0-9][a-z0-9-]*){_END}", re.IGNORECASE)
_LIST = re.compile(r"(?:xem|liệt kê) (?:danh sách |các |những )?plugin(?: (?:đã|đang) (?:cài|bật|có|dùng))?", re.IGNORECASE)


def as_command(text: str) -> str | None:
    """"cài plugin <link>" → "/plugin <link>" (a look, nothing is installed)."""
    text = " ".join((text or "").split())
    if found := _ADD.fullmatch(text):
        return f"/plugin {found[1]}"
    if found := _ONE.fullmatch(text):
        verb = found[1].casefold()
        return f"/plugin {'gỡ' if verb in {'xoá', 'xóa'} else verb} {found[2]}"
    return "/plugin" if _LIST.fullmatch(text) else None
