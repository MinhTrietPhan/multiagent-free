"""User-facing text: approval prompt, per-file diff pages, final report, and the approval vocabulary.

The approval prompt is a plain string passed to `interrupt()`: the CLI prints it and Telegram sends it
(split at ~3900 chars), so the same flow works on both without interface changes. The prompt stays
well below the Telegram limit and long diffs are paged per file (`diff N`) so code fences never get cut.
"""
from __future__ import annotations

import re
from pathlib import Path

from .tools import display_command

YES = {"y", "yes", "ok", "oke", "okay", "có", "co", "đồng ý", "dong y", "duyệt", "duyet",
       "approve", "apply", "áp dụng", "ap dung"}
_DIFF_ANSWER = re.compile(r"diff(?:\s+(\d+)(?:[\s.](\d+))?|\s+(tiếp|tiep|next))?")
PAGE_CHARS = 3300
PROMPT_CHARS = 3500


def parse_approval(answer) -> tuple[str, int | None]:
    """Strict: anything that is not an explicit yes (or a diff request) means NO."""
    text = str(answer or "").strip().casefold().strip(".! ")
    if text in YES:
        return "yes", None
    match = _DIFF_ANSWER.fullmatch(text)
    if match:
        return "diff", int(match.group(1)) if match.group(1) else 1
    return "no", None


def next_page(state: dict, where: tuple[int, int] | None, answer) -> tuple[int, int]:
    """(file, part) that this answer asks for: "diff", "diff 2", "diff 2.3", or "diff tiếp" after ``where``."""
    match = _DIFF_ANSWER.fullmatch(str(answer or "").strip().casefold().strip(".! "))
    changes = state.get("changes") or []
    if match is None or not match.group(3):
        return (int(match.group(1)), int(match.group(2) or 1)) if match and match.group(1) else (1, 1)
    if where is None or not changes:
        return 1, 1
    file = min(max(where[0], 1), len(changes))
    if where[1] < len(diff_parts(changes[file - 1]["diff"])):
        return file, where[1] + 1
    return file % len(changes) + 1, 1


def diff_parts(diff_text: str) -> list[str]:
    """The whole diff in pieces that fit a message: whole lines, an endless line cut into several."""
    parts, lines, size = [], [], 0
    for line in diff_text.split("\n"):
        for piece in [line[i:i + PAGE_CHARS] for i in range(0, len(line), PAGE_CHARS)] or [""]:
            if lines and size + len(piece) + 1 > PAGE_CHARS:
                parts.append("\n".join(lines))
                lines, size = [], 0
            lines.append(piece)
            size += len(piece) + 1
    return [*parts, "\n".join(lines)]


def _clip(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    if len(text) <= limit:
        return text
    cut = text.rfind(" ", 0, limit)                      # never in the middle of a word
    return text[: cut if cut > limit // 2 else limit - 1].rstrip(" ,;:") + "…"


def _fence(text: str) -> str:
    return "```diff\n" + text.replace("```", "'''") + "\n```"


def _preview(diff_text: str, budget: int) -> tuple[str, int]:
    """Whole lines of the diff up to `budget` chars; returns (preview, hidden line count)."""
    lines = diff_text.split("\n")
    out, size = [], 0
    for index, line in enumerate(lines):
        if size + len(line) + 1 > budget:
            return "\n".join(out), len(lines) - index
        out.append(line)
        size += len(line) + 1
    return "\n".join(out), 0


def explored_line(state: dict, limit: int = 240) -> str:
    """'Đã tự xem (5): grep `foo`; read src/a.py; …' or '' when the model used no tool."""
    log = state.get("explore_log") or []
    return f"Đã tự xem ({len(log)}): " + _clip("; ".join(log), limit) if log else ""


def render_approval_prompt(state: dict) -> str:
    proposal = state.get("proposal") or {}
    attempt = state.get("repair_attempts", 0)
    rnd = state.get("round", 1)
    tag = (f" · vòng {rnd}" if rnd > 1 else "") + (f" · sửa lỗi lần {attempt}" if attempt else "")
    head = ["CODE AGENT · cần duyệt trước khi sửa" + tag, f"Project: {state.get('project_root', '')}", ""]
    if state.get("new_project") and not Path(state.get("project_root") or ".").exists():
        head[1:2] = [f"📁 Tạo dự án MỚI tại: {state.get('project_root', '')}",
                     "(thư mục chưa tồn tại; chỉ được tạo khi bạn trả lời y)"]
    if rnd > 1 and state.get("round_goal"):
        head += ["Việc của vòng này: " + _clip(state["round_goal"], 240), ""]
    if proposal.get("analysis"):
        head += ["Phân tích: " + _clip(proposal["analysis"], 400), ""]
    plan = proposal.get("plan") or []
    if plan:
        head.append("Kế hoạch:")
        head += [f"{i}. {_clip(step, 160)}" for i, step in enumerate(plan[:8], 1)]
        head.append("")
    risks = proposal.get("risks") or []
    if risks:
        head.append("Rủi ro: " + _clip("; ".join(risks[:4]), 300))
        head.append("")
    if explored := explored_line(state):
        head += [explored, ""]
    head.append("File bị ảnh hưởng:")
    for change in (state.get("changes") or [])[:12]:
        mark = "+" if change["action"] == "create" else "~"
        head.append(f"  {mark} {change['path']} (+{change['added']}/-{change['removed']})")
    for warning in (state.get("warnings") or [])[:5]:
        head.append(f"Cảnh báo: {_clip(warning, 200)}")
    plan_checks = state.get("checks_plan") or []
    notes = [n for n in state.get("review_notes") or [] if n]
    earlier = [n.split("]", 1)[-1].strip() for n in notes if n.startswith("[bản nháp trước]")]
    if earlier:
        head += ["", "Model thứ hai đã chỉ ra ở bản nháp trước (bản này đã sửa lại): " + _clip("; ".join(earlier), 400)]
    elif notes and notes != ["không thấy lỗi"]:
        head += ["", "Model thứ hai lưu ý: " + _clip("; ".join(notes), 400)]
    elif notes:
        head += ["", "✓ Model thứ hai đã đọc lại patch: không thấy lỗi."]
    dry = state.get("dry_run") or {}
    if why := state.get("not_tried"):
        head += ["", f"⚠ Code này CHƯA được chạy thử ({why}). Trả lời y = áp dụng rồi chạy nó NGAY TRÊN MÁY của bạn: "
                     "đọc kỹ diff trước."]
    elif dry.get("ok"):
        passed = [c["cmd"] for c in dry.get("checks") or [] if not c.get("skipped")]
        head += ["", "✓ Đã chạy thử bản nháp trên một bản sao dự án (file của bạn chưa bị sửa): "
                 + (_clip(", ".join(passed), 300) or "không có kiểm tra nào chạy") + " — đều qua."]
    head.append("")
    head.append("Lệnh sẽ chạy: " + ("; ".join(display_command(c) for c in plan_checks)
                                    if plan_checks else "(không chạy kiểm tra tự động)"))
    head += command_plan_lines(state.get("commands_plan") or [])
    footer = ["", "Trả lời: y = áp dụng · n = huỷ · diff [số file] = xem diff đầy đủ. "
                  "Nội dung khác = huỷ, không file nào bị sửa."]
    fixed = "\n".join(head + footer)
    budget = max(600, PROMPT_CHARS - len(fixed) - 120)
    preview, hidden = _preview(state.get("diff_text", ""), budget)
    note = f"\n(rút gọn, còn {hidden} dòng — gõ `diff` để xem từng file)" if hidden else ""
    return "\n".join([*head, "", "Diff:", _fence(preview) + note, *footer])


_TIER_LABEL = {"auto": "tự chạy", "ask": "sẽ hỏi bạn trước", "deny": "bị chặn"}


def command_plan_lines(plan: list[dict]) -> list[str]:
    if not plan:
        return []
    lines = ["Lệnh agent đề xuất sau khi áp dụng:"]
    for item in plan[:8]:
        shown = item.get("tier") == "deny" or (item.get("tier") == "ask" and item.get("kind") in {"other", "install"})
        extra = f": {item.get('reason')}" if shown and item.get("reason") else ""
        lines.append(f"  - `{item.get('text', '')}` ({_TIER_LABEL.get(item.get('tier'), item.get('tier'))}{extra})")
    return lines


AUTO_DIFF_CHARS = 2000


def auto_repair_lines(state: dict) -> list[str]:
    """What the agent fixed after your approval without asking again, with the diff (short) and how to undo."""
    items = state.get("auto_repairs") or []
    if not items:
        return []
    lines = ["Tự sửa lỗi sau khi bạn duyệt (không hỏi lại):"]
    for item in items:
        lines.append(f"- {item.get('by')}: {', '.join(item.get('files') or [])} "
                     f"(+{item.get('added', 0)}/-{item.get('removed', 0)})")
    preview, hidden = _preview("\n".join(i.get("diff") or "" for i in items).strip("\n"), AUTO_DIFF_CHARS)
    if preview:
        lines.append(_fence(preview) + (f"\n(còn {hidden} dòng — xem bằng git diff)" if hidden else ""))
    groups = list(dict.fromkeys(i.get("group") for i in items if i.get("group")))
    for group in groups[-2:]:
        lines.append(f"Hoàn tác patch đã duyệt cùng các lần tự sửa này: /undo yes {group}")
    return lines + [""]


def with_venv(root: str | Path, command: str) -> str:
    """`python main.py` as the user has to type it: with the project's own .venv when there is one."""
    venv = next((p for p in (".venv/Scripts/python.exe", ".venv/bin/python") if (Path(root) / p).is_file()), None)
    if venv and command.split()[0] in {"python", "python3", "py"}:
        return " ".join([venv.replace("/", "\\") if "Scripts" in venv else venv, *command.split()[1:]])
    return command


def _run_hint(state: dict) -> str | None:
    """'cd <root>' + how to start the program, from the smoke runs that worked."""
    root = state.get("project_root") or ""
    smoke = [r for r in state.get("command_results") or [] if r.get("kind") == "smoke" and r.get("ok") and not r.get("skipped")]
    if not smoke and not state.get("new_project"):
        return None
    command = smoke[-1]["cmd"] if smoke else next(
        (c.get("text") for c in state.get("commands_plan") or [] if c.get("kind") == "smoke"), "")
    if not command:
        return None
    command = with_venv(root, command)
    skipped = [r["cmd"] for r in state.get("command_results") or []
               if r.get("kind") in {"venv", "install", "npm"} and (r.get("skipped") or not r.get("ok"))]
    first = f"cài trước: {' rồi '.join(f'`{c}`' for c in skipped)}, sau đó " if skipped else ""
    return f"Chạy: cd \"{root}\" rồi {first}`{command}`"


def render_diff_page(state: dict, number: int | None, part: int = 1) -> str:
    changes = state.get("changes") or []
    if not changes:
        return "Không có diff để hiển thị. Trả lời y / n."
    index = min(max((number or 1), 1), len(changes)) - 1
    change = changes[index]
    parts = diff_parts(change["diff"])
    part = min(max(part, 1), len(parts))
    which = f" · phần {part}/{len(parts)}" if len(parts) > 1 else ""
    more = "diff tiếp = xem phần sau · " if part < len(parts) else ""
    return (f"Diff file {index + 1}/{len(changes)}: {change['path']}{which}\n{_fence(parts[part - 1])}\n\n"
            f"Trả lời: y = áp dụng · n = huỷ · {more}diff <số> = xem file khác. Nội dung khác = huỷ.")


def latest_results(results: list[dict] | None) -> list[dict]:
    """How every command ended: one that failed, was repaired and passed is not an open problem."""
    last = {r.get("cmd"): n for n, r in enumerate(results or []) if not r.get("skipped")}
    return [r for n, r in enumerate(results or []) if r.get("skipped") or last[r.get("cmd")] == n]


def went_well(state: dict) -> bool:
    """Applied, checks green, nothing left open: the user needs the result, not how it was reached."""
    results = [*(state.get("check_results") or []), *latest_results(state.get("command_results"))]
    return bool(state.get("applied_all")) and all(r["ok"] or r.get("skipped") for r in results) and not any(
        state.get(key) for key in ("error", "need_repair", "cancelled", "stalled", "stopped"))


def render_report(state: dict, git_stat: str | None = None) -> str:
    """Short when all went well (what changed, checks, how to undo); the details only when something needs a look."""
    clean = went_well(state)
    applied = state.get("applied_all") or []
    results = state.get("check_results") or []
    commands = state.get("command_results") or []
    created = [a["path"] for a in applied if a["action"] == "create"]
    modified = [a["path"] for a in applied if a["action"] == "modify"]
    failed = [r for r in [*results, *latest_results(commands)] if not r["ok"]]
    error = state.get("error")

    if error and not applied:
        title = "Code Agent: không hoàn tất"
    elif error:
        title = "Code Agent: dừng giữa chừng (một số file đã được sửa)"
    elif state.get("stopped"):
        title = "Code Agent: hoàn tất phần đã làm (bạn chọn dừng ở câu hỏi tiếp theo)"
    elif state.get("cancelled"):
        title = "Code Agent: đã huỷ" if not applied else "Code Agent: đã huỷ đợt sửa lỗi (đợt trước vẫn còn hiệu lực)"
    elif failed:
        title = "Code Agent: đã áp dụng nhưng kiểm tra CHƯA đạt"
    elif state.get("need_repair"):
        title = "Code Agent: không tạo được patch hợp lệ"
    elif applied and any("chép sẵn đáp án" in w for w in state.get("warnings") or []):
        title = "Code Agent: đã ghi file nhưng CHƯA đáng tin: code chép sẵn đáp án của test, đầu vào khác có thể ra sai"
    elif applied and any("Test chưa gọi tới" in w for w in state.get("warnings") or []):
        title = "Code Agent: đã ghi file nhưng CHƯA kiểm chứng được: test không gọi tới hàm chính"
    elif applied and any("Chính code ghi" in w for w in state.get("warnings") or []):
        title = "Code Agent: đã ghi file, test qua, nhưng code tự ghi là CHƯA đầy đủ" if results else "Code Agent: đã ghi file, nhưng code tự ghi là CHƯA đầy đủ"
    elif applied and any(r.get("skipped") and re.search(r"chưa chạy|thiếu thư viện", str(r.get("note"))) for r in results):
        title = "Code Agent: đã viết xong nhưng CHƯA chạy thử được, chưa biết đúng hay sai"
    elif applied and any(r.get("skipped") and re.match(r"(?:npm|pnpm|yarn|bun) (?:(?:run )?build|install|i|ci)\b", str(r.get("cmd"))) for r in latest_results(commands)):
        title = "Code Agent: đã viết xong nhưng CHƯA build và mở thử, chưa biết chạy đúng không (cần npm install)"
    else:
        title = "Code Agent: hoàn tất"

    lines = [title, f"Project: {state.get('project_root', '(chưa xác định)')}", ""]
    if error:
        lines += [_clip(error, 600), ""]
    elif state.get("need_repair") and state.get("last_errors"):
        lines += ["Lý do:"] + [f"- {e[:500]}" for e in state["last_errors"][:3]]
        if any("không khớp nguyên văn" in e for e in state["last_errors"]):
            lines += ["", "Gợi ý: model chép sai đoạn neo. Thử tăng `/code config max_context_chars`, dùng model mạnh hơn "
                          "(HUB_MODEL_CODE_STRONG hoặc `/code config model_strategy strong`), hoặc nêu rõ tên hàm/class cần chèn gần đó.", ""]
        else:
            lines.append("")
    if state.get("stalled"):
        lines += [f"Dừng tự sửa: {state['stalled']}, nên không gọi thêm Gemini cho cùng một lỗi. Xem lỗi bên dưới, "
                  "rồi chạy lại /code kèm gợi ý nguyên nhân hoặc hướng sửa khác.", ""]
    if state.get("cancelled") and not applied:
        lines += ["Không có file nào bị sửa.", ""]
    if state.get("new_project") and applied:
        lines += [f"📁 Dự án mới: {state.get('project_root')}", ""]
    if created:
        lines += ["Đã tạo: " + ", ".join(created)]
    if modified:
        lines += ["Đã sửa: " + ", ".join(modified)]
    if applied:
        lines.append("")
    log = state.get("summary_log") or []
    plan = (state.get("proposal") or {}).get("plan") or []
    if log and applied:
        lines += [_clip(log[0]["summary"], 300), ""] if len(log) == 1 else [
            "Các bước đã làm:", *(f"- Vòng {e['round']}: {_clip(e['summary'], 160)}" for e in log), ""]
    elif plan and applied:
        lines += ["Thay đổi chính:"] + [f"- {_clip(p, 160)}" for p in plan[:4]] + [""]
    if applied:
        lines += [x for w in state.get("warnings") or [] if re.search(r"chép sẵn đáp án|Chính code ghi|Test chưa gọi tới", w) for x in (f"⚠ {_clip(w, 400)}", "")]
    lines += auto_repair_lines(state)
    if results and all(r["ok"] and not r.get("skipped") and not r.get("note") for r in results):
        lines += ["Kiểm tra: " + " · ".join(f"[OK] {r['cmd']}" for r in results), ""]
    elif results:
        lines.append("Kiểm tra:")
        for r in results:
            status = "bỏ qua" if r.get("skipped") else ("OK" if r["ok"] else "LỖI")
            lines.append(f"- [{status}] {r['cmd']}" + (f" — {_clip(r['note'], 200)}" if r.get("note") else ""))
        lines.append("")
    if commands:
        lines.append("Lệnh đã chạy:")
        for r in commands:
            mark = "–" if r.get("skipped") else ("✓" if r["ok"] else "✗")
            took = f" · {r['seconds']}s" if r.get("seconds") else ""
            detail = r.get("note") or (r.get("output", "") if r.get("skipped") else "")
            box = f" · 🐳 {r['sandbox']}" if r.get("sandbox") else ""
            lines.append(f"- {mark} `{r['cmd']}`{took}{box}" + (f" — {_clip(detail, 160)}" if detail else ""))
        lines.append("")
    if applied and (hint := _run_hint(state)):
        lines += [hint, ""]
    for r in results:
        if r.get("skipped") and "python_path" in r.get("output", ""):
            lines += [_clip(r["output"], 400), ""]
            break
    if failed:
        lines += ["Vấn đề còn tồn tại:", _clip(failed[0]["output"][-700:], 700), ""]
    if git_stat and not clean:
        lines += ["Git diff --stat:", git_stat, ""]
    if git_stat and applied and not state.get("new_project"):         # no stat: not a git folder, the hint would not work
        lines.append("Xem chi tiết: git diff -- " + " ".join((created + modified)[:6]))
    if state.get("new_project") and applied:
        lines.append("Muốn xoá dự án vừa tạo: /undo")
    elif state.get("backup_dirs"):
        lines.append("Hoàn tác: /undo")
    notes = state.get("notes") or []
    for note in notes[:4]:
        lines.append(f"Lưu ý: {_clip(note, 240)}")
    for finding in [] if clean else (state.get("findings") or [])[:3]:
        lines.append(f"Python nhận thấy: {_clip(finding, 240)}")
    if state.get("learned"):
        lines.append(f"Đã lưu công thức cho lần sau: {state['learned']}")
    if clean:                                # the hub adds the cost line; how it searched matters only after a failure
        return "\n".join(lines).strip()
    if explored := explored_line(state, 300):
        lines.append(explored)
    settings = state.get("settings") or {}
    lines.append(f"Gemini: {state.get('llm_calls', 0)}/{settings.get('max_llm_calls', '?')} lần gọi · "
                 f"Tool calls: {state.get('tool_calls', 0)}/{settings.get('max_tool_calls', '?')}")
    return "\n".join(lines).strip()
