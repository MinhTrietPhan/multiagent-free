"""/data <file> [| question]: overview, statistics, group/filter/sort and charts of a data file.

* No question (or "tổng quan", "cột") -> overview of every column: type, missing, distinct, min/mean/max, top values,
  duplicates and the first rows. 0 requests.
* A plain question ("tổng doanh thu theo khu vực", "top 5 sản phẩm theo số lượng") -> Python rules. 0 requests.
* Anything with conditions or that the rules do not understand -> ONE request: Gemini sees the column names, types
  and ≤3 example values per column (HUB_DATA_SAMPLES), never the rows, and returns a structured query.
* The file stays remembered in the thread: the next `/data <question>` needs no path.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from langchain_core.messages import AIMessage

from ...progress import report as progress
from . import chart, export, query as dq
from .table import DataError, Table, load, overview, schema_text, sheet_names

_DATA_EXT = r"(?:csv|tsv|txt|json|jsonl|ndjson|xlsx|xlsm)"
_QUOTED = re.compile(rf"[\"'`“”]([^\"'`“”\n]+?\.{_DATA_EXT})[\"'`“”]", re.IGNORECASE)
_ABSOLUTE = re.compile(rf"(?<![\w./\\])(?:[A-Za-z]:[\\/]|~[\\/]|/)[^|\"'\n]*?\.{_DATA_EXT}(?=$|[\s|,;:])", re.IGNORECASE)
_RELATIVE = re.compile(rf"(?<![\w./\\])[\w.\-\\/]+\.{_DATA_EXT}(?=$|[\s|,;:])", re.IGNORECASE)
_SHEET = re.compile(r"\bsheet\s*[:=]?\s*(\"[^\"]+\"|'[^']+'|\S+)", re.IGNORECASE)
OVERVIEW = {"", "tong quan", "mo ta", "describe", "overview", "xem", "cot", "cac cot", "thong tin", "info", "schema",
            "xem qua", "tom tat", "summary", "phan tich", "co gi", "du lieu co gi"}
_CACHE: dict[tuple, Table] = {}


def _last_user_text(state) -> str:
    for message in reversed(state.get("messages", [])):
        if getattr(message, "type", "") == "human":
            return message.content if isinstance(message.content, str) else str(message.content)
    return ""


def samples() -> int:
    try:
        return max(0, min(10, int(os.getenv("HUB_DATA_SAMPLES", "3"))))
    except ValueError:
        return 3


def llm_enabled() -> bool:
    return os.getenv("HUB_DATA_LLM", "true").strip().casefold() not in {"0", "false", "no", "off"}


def _named_sheet(text: str, names: list[str]) -> re.Match | None:
    """"sheet Quý 2 | …" without quotes, for a file that has a sheet of this name (also typed without accents)."""
    plain = dq.fold(text)
    if not names or len(plain) != len(text):
        return None
    known = "|".join(re.escape(dq.fold(n)) for n in sorted(names, key=len, reverse=True) if n)
    return re.search(rf"\bsheet\s*[:=]?\s*[\"']?({known})[\"']?(?!\w)", plain)


def parse_request(text: str, sheets: list[str] | None = None) -> tuple[str, str, str]:
    """(path or '', question, sheet) from '/data D:\\x\\sales.xlsx sheet Q1 | tổng doanh thu theo tháng'.
    ``sheets``: the names in that file, for one of several words."""
    value = re.sub(r"^/?data\b\s*", "", str(text or "").strip(), flags=re.IGNORECASE)
    path = ""
    for pattern in (_QUOTED, _ABSOLUTE, _RELATIVE):
        match = pattern.search(value)
        if match:
            path = (match.group(1) if pattern is _QUOTED else match.group(0)).strip()
            value = (value[:match.start()] + " " + value[match.end():]).strip()
            break
    sheet = ""
    found = _named_sheet(value, sheets or []) or _SHEET.search(value)
    if found and path:
        sheet = value[found.start(1):found.end(1)].strip("\"'")
        value = (value[:found.start()] + value[found.end():]).strip()
    question = value.strip().lstrip("|:,-").strip()
    return path, question, sheet


def resolve(path: str, state) -> Path:
    candidate = Path(path).expanduser()
    if candidate.is_absolute():
        return candidate
    bases = [Path(state["active_project_root"])] if state.get("active_project_root") else []
    bases.append(Path.cwd())
    for base in bases:
        if (base / candidate).is_file():
            return (base / candidate).resolve()
    return (bases[0] / candidate) if bases else candidate


_FILES = {".csv", ".tsv", ".xlsx", ".xlsm"}
_MENTION = re.compile(r"\b(?:trong|ở|o)\s+(?:thư mục\s+|thu muc\s+)?(?:documents|downloads|desktop|tài liệu|màn hình)\b|\b(?:có|co|của|cua|trong|từ|tu|ở|o|đọc|doc|mở|mo)?\s*(?:file|tệp|tep|bảng|bang)\s*$", re.IGNORECASE)


_CHART = re.compile(r"\b(?:bieu do|do thi|ve|chart|plot|graph)\b")


def tables_named(text: str) -> tuple[list[Path], str]:
    """(the tables in Documents, Downloads, Desktop… whose name is said in the text, the text without that name)."""
    from ...find_files import search
    plain = re.sub(r"[_\-]", " ", dq.fold(text))
    if len(plain) != len(text):
        return [], text
    best: list[Path] = []
    at = None
    for path in search([], kinds=_FILES):
        stem = " ".join(re.sub(r"[_\-]+", " ", dq.fold(path.stem)).split())
        found = re.search(rf"(?<!\w){re.escape(stem)}(?:\.\w{{3,4}})?(?!\w)", plain) if len(stem) >= 3 else None
        if not found or at and len(found.group(0)) < at[1] - at[0]:
            continue
        best = [*best, path] if at == found.span() else [path]
        at = found.span()
    if at is None:
        return [], text
    left = _MENTION.sub(" ", text[:at[0]].rstrip()).strip(" ,.:")
    return best, " ".join(f"{left} {text[at[1]:].strip(' ,.:')}".split())


def _saved_to(columns: list, rows: list, name: str) -> AIMessage:
    from ...find_files import roots
    places = roots()
    folder = next((p for n in ("Documents", "Desktop", "Downloads") for p in places.get(n, [])), None) or Path.home()
    path = export.write(Path(folder), name, columns, rows)
    return AIMessage(content=f"📊 Đã lưu {len(rows)} dòng vào {path.name} (thư mục {path.parent.name}).", name="data", additional_kwargs={"hub_reply": {"files": [str(path)], "buttons": []}})


# what is said around the question once the file is known: "đọc file … ngoài desktop, thống kê doanh thu theo khu vực"
_AROUND = re.compile(r"^(?:(?:hay|ban|giup|giup toi|cho toi|mo|doc|xem|lay|trong|tu|voi|file|tep|bang|excel|nay)[ ,:]+)+(?=\S)|\b(?:(?:ngoai|o|tren|trong|nam|tai)(?: (?:thu muc|folder|man hinh))?) (?:desktop|documents|downloads|tai lieu|man hinh chinh)\b")
_TWO = re.compile(r"^(?P<what>.+?) (?P<one>theo (?:tung )?.+?) va (?P<two>theo (?:tung )?.+)$")


def the_question(question: str) -> tuple[list[str], bool]:
    """(the questions about the table alone, save the answer as Excel too): places and "đọc file" say nothing about the numbers."""
    text = " ".join(question.split()).strip(" ,.:;")
    plain = dq.fold(text)
    if len(plain) != len(text):
        return [question], False
    save = export.THEN.search(plain)
    if save:
        text, plain = text[:save.start()].strip(" ,"), plain[:save.start()].strip(" ,")
    for _ in range(4):
        around = _AROUND.search(plain)
        if not around:
            break
        text = f"{text[:around.start()].rstrip(' ,')} {text[around.end():].lstrip(' ,')}".strip()
        text = " ".join(text.split())
        plain = dq.fold(text)
    if two := _TWO.match(plain):
        what = text[:two.end("what")]
        return [f"{what} {text[two.start('one'):two.end('one')]}", f"{what} {text[two.start('two'):two.end('two')]}"], bool(save)
    return [text], bool(save)


def load_cached(path: Path, sheet: str) -> Table:
    stat = path.stat()
    key = (str(path.resolve()).casefold(), stat.st_mtime_ns, stat.st_size, sheet.casefold())
    if key not in _CACHE:
        progress(f"Đọc {path.name}…")
        if len(_CACHE) >= 2:
            _CACHE.pop(next(iter(_CACHE)))
        _CACHE[key] = load(path, sheet)
    return _CACHE[key]


def known_columns(path: str) -> list[str]:
    """The columns of a table already read, [] when it is not in memory (nothing is read from the disk here)."""
    wanted = str(Path(path)).casefold()
    return next((table.columns for key, table in _CACHE.items() if key[0] == wanted), [])


USAGE = ("Cách dùng: `/data <đường dẫn file> [| câu hỏi]` (CSV, TSV, JSON, Excel .xlsx).\n"
         "- Không có câu hỏi: tổng quan từng cột (0 request).\n"
         "- Vd: `/data D:\\so-lieu\\ban-hang.xlsx | tổng doanh thu theo khu vực`, `/data top 5 sản phẩm theo số lượng`, "
         "`/data doanh thu trung bình theo tháng, vẽ biểu đồ`.\n"
         "- File được nhớ trong cuộc trò chuyện: lần sau chỉ cần `/data <câu hỏi>`.")


def build_data_node(llm_factory=None):
    def ask_model(prompt: str) -> dq.Query:
        if llm_factory is not None:
            model = llm_factory("data")
        else:
            from ...model_router import get_llm
            model = get_llm("data")
        result = model.with_structured_output(dq.Query).invoke(prompt)
        return result if isinstance(result, dq.Query) else dq.Query(**(result or {}))

    def reply(text: str, dataset: dict | None = None) -> dict:
        update = {"messages": [AIMessage(content=text, name="data")]}
        if dataset:
            update["active_dataset"] = dataset
        return update

    def node(state) -> dict:
        raw, question, sheet = parse_request(_last_user_text(state))
        remembered = state.get("active_dataset") or {}
        if export.WANTS.fullmatch(dq.fold(question).strip(" .!")) and remembered.get("result"):
            last = remembered["result"]
            return {"messages": [_saved_to(last["columns"], last["rows"], f"{Path(remembered['path']).stem} - {last['title']}")]}
        if (not raw or not resolve(raw, state).is_file()) and (not remembered or re.search(r"\b(?:file|tep|bang)\b", dq.fold(question)) or raw):
            named, rest = tables_named(f"{raw} {question}".strip())
            if len(named) > 1:
                return reply("Có nhiều file cùng tên, bạn dùng file nào? Gửi lại câu hỏi kèm đường dẫn:\n" + "\n".join(f"- `{p}`" for p in named[:5]))
            if named:
                raw, question = str(named[0]), rest
        if not raw and not remembered:
            return reply("Chưa có file dữ liệu nào trong cuộc trò chuyện này. Nói tên file (trong Documents, Downloads, Desktop) hoặc gửi file vào đây, "
                         "ví dụ «file ban hang: tổng doanh thu theo khu vực».")
        path = resolve(raw, state) if raw else Path(remembered["path"])
        if raw and sheet:
            _, question, sheet = parse_request(_last_user_text(state), sheet_names(path))
        sheet = sheet or ("" if raw else remembered.get("sheet", ""))
        try:
            table = load_cached(path, sheet)
        except DataError as exc:
            return reply(f"{exc}\n\n{USAGE}")
        except (OSError, ValueError) as exc:
            return reply(f"Không đọc được {path.name}: {type(exc).__name__}: {exc}")
        dataset = {"path": str(path), "sheet": table.sheet}
        folded = dq.fold(question).strip(" ?.!")
        if export.WANTS.fullmatch(folded):
            return {**reply("", dataset), "messages": [_saved_to(table.columns, table.rows, f"{path.stem} - bảng")]}
        if folded in OVERVIEW:
            return reply(overview(table) + "\n\n_0 request · hỏi tiếp: `/data <câu hỏi>`_", dataset)

        parts, save = the_question(question)
        if len(parts) > 1 and all(dq.rule_query(table, p) for p in parts):       # "theo sản phẩm và theo khu vực": two tables, not one of both
            told = [(dq.rule_query(table, p), dq.execute(table, dq.rule_query(table, p))) for p in parts]
            dataset["result"] = {"title": dq.describe(told[-1][0])[:60], "columns": list(told[-1][1][0]), "rows": [[export.plain(v) for v in row] for row in told[-1][1][1][:2000]]}
            return reply("\n\n".join(dq.render(table, spec, *found) for spec, found in told) + "\n\n_0 request (Python hiểu câu hỏi)_", dataset)
        question = question if len(parts) > 1 else parts[0]
        if dq.fold(question).strip(" ?.!") in OVERVIEW and not save:
            return reply(overview(table) + "\n\n_0 request · hỏi tiếp: `/data <câu hỏi>`_", dataset)
        spec, requests = dq.rule_query(table, question), 0
        if spec is None:
            if not llm_enabled():
                return reply("Câu này cần Gemini để hiểu (có điều kiện lọc hoặc cách hỏi lạ) nhưng HUB_DATA_LLM=false. "
                             "Hỏi dạng `tổng <cột số> theo <cột>`, `top 5 <cột> theo <cột số>`, `đếm theo <cột>`.",
                             dataset)
            progress("Gemini đọc câu hỏi (chỉ thấy tên cột và vài giá trị mẫu)…")
            try:
                spec, requests = ask_model(dq.query_prompt(schema_text(table, samples()), question)), 1
            except Exception as exc:
                return reply(f"Không hỏi được Gemini ({type(exc).__name__}: {exc}).", dataset)
            if spec.unsupported.strip():
                return reply(f"Bảng `{table.name}` không trả lời được câu này: {spec.unsupported.strip()}\n\n"
                             f"Các cột: {', '.join(table.columns)}", dataset)
        try:
            columns, rows, matched = dq.execute(table, spec)
        except dq.QueryError as exc:
            who = "Truy vấn Gemini đưa ra" if requests else "Câu hỏi"
            return reply(f"{who} không chạy được: {exc}.\nHiểu là: {dq.describe(spec)}", dataset)
        text = dq.render(table, spec, columns, rows, matched)
        dataset["result"] = {"title": (spec.title or dq.describe(spec))[:60], "columns": list(columns), "rows": [[export.plain(v) for v in row] for row in rows[:2000]]}
        if spec.chart != "none" and (not requests or _CHART.search(dq.fold(question))):       # the model likes to draw when nobody asked
            saved = chart.save_chart(spec.chart, spec.title or dq.describe(spec), columns, rows, len(spec.group_by))
            text += f"\n\nBiểu đồ: {saved}" if saved else "\n\n(Không vẽ được biểu đồ: kết quả không có nhóm nào.)"
        cost = ("0 request (Python hiểu câu hỏi)" if not requests else
                f"1 request: Gemini chỉ thấy tên cột, kiểu và ≤{samples()} giá trị mẫu mỗi cột, không thấy các dòng")
        if save:
            saved = _saved_to(columns, [[export.plain(v) for v in row] for row in rows], f"{path.stem} - {dataset['result']['title']}")
            return {"messages": [AIMessage(content=f"{text}\n\n{saved.content}\n\n_{cost}_", name="data", additional_kwargs=saved.additional_kwargs)], "active_dataset": dataset}
        return reply(f"{text}\n\n_{cost}_", dataset)

    return node
