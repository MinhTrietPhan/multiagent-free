"""What a script of the Task Agent may not contain, and what it will do to the computer, read from the script itself.

The user approves every script, but few people read code, and the words around it come from a model. So code looks at it
first: ``refusals`` sends a script back to be written another way (deleting for good, the network, security settings,
passwords, hidden code), ``effects`` tells the user what the script does in words that do not come from the model.
This is a net for mistakes, not a wall against somebody clever: the approval stays the real gate.
"""
from __future__ import annotations

import ast
import builtins
import importlib.util
import re
import sys
import unicodedata

from ...schedules import fold

_ANY = [
    (r"\b(?:Remove-Item|rmdir|Clear-Content|Clear-RecycleBin|Format-Volume|Clear-Disk|Remove-Partition|diskpart|cipher\s+/w|sdelete)\b", "xoá hẳn (dùng trash của viec để bỏ vào thùng rác)"),
    (r"\b(?:Invoke-WebRequest|Invoke-RestMethod|iwr|irm|curl|wget|Start-BitsTransfer|DownloadString|DownloadFile|WebClient|bitsadmin|certutil)\b", "tải hay gửi dữ liệu qua mạng"),
    (r"\b(?:pip|pip3|npm|winget|choco|scoop|msiexec)\s+(?:install|i|uninstall|/i|/x)\b|\bInstall-(?:Module|Package)\b", "cài hoặc gỡ phần mềm"),
    (r"\b(?:Invoke-Expression|iex|EncodedCommand|FromBase64String|b64decode|unhexlify|frombuffer)\b|-enc\b", "chạy mã bị giấu"),
    (r"\b(?:Set-MpPreference|Add-MpPreference|Set-ExecutionPolicy|advfirewall|NetFirewall\w*|DisableRealtimeMonitoring|Disable-\w+|bcdedit|vssadmin|wevtutil|auditpol|takeown|icacls|Set-Acl)\b", "đổi cài đặt bảo mật của Windows"),
    (r"\bHKLM\b|HKEY_LOCAL_MACHINE|CurrentVersion\\+Run|\breg(?:\.exe)?\s+(?:add|delete|import)\b|\bschtasks\b|ScheduledTask|New-Service|\bsc(?:\.exe)?\s+(?:create|config|delete)\b|shell:startup|Start Menu\\+Programs\\+Startup", "sửa hệ thống hoặc tự chạy cùng máy"),
    (r"\b(?:net\s+user|net\s+localgroup|LocalUser|LocalGroupMember)\b|-Verb\s+RunAs|\brunas\b", "đổi tài khoản hoặc xin quyền quản trị"),
    (r"\b(?:shutdown|Restart-Computer|Stop-Computer|logoff)\b", "tắt hay khởi động lại máy (dùng lệnh /may)"),
    (r"\.ssh\b|id_rsa|\.env\b|\.pem\b|Login Data|\bCookies\b|\bkey4\.db|logins\.json|cmdkey|vaultcmd|CredentialManager|Get-Credential|key=clear|\.agent-hub|\bNTDS\b|\bSAM\b|\.gnupg|\.aws\b|wallet\.dat", "đọc mật khẩu, khoá hoặc dữ liệu đăng nhập"),
    (r"\.Dispatch\(|EnsureDispatch|GetActiveObject|win32com\.client\.GetObject|import\s+Dispatch\b", "bám vào Word/Excel người dùng đang mở (đổi sang PDF: to_pdf của viec; việc khác: win32com.client.DispatchEx, mở bản chỉ đọc, Quit trong finally)"),
    (r"\.Send\(\)|Send-MailMessage|smtplib", "gửi thư"),
]
_REFUSED = [(re.compile(pattern, re.IGNORECASE | re.MULTILINE), why) for pattern, why in _ANY]
# modules a script may not import, and calls it may not make, whatever they are called there
_MODULES = {**dict.fromkeys(("requests", "urllib", "http", "socket", "httpx", "aiohttp", "ftplib", "telnetlib", "websockets", "paramiko", "ssl", "socketserver"), "tải hay gửi dữ liệu qua mạng"),
            **dict.fromkeys(("smtplib", "imaplib", "poplib"), "gửi hoặc đọc thư"), **dict.fromkeys(("marshal", "importlib", "code", "runpy", "base64", "binascii"), "chạy mã bị giấu"),
            **dict.fromkeys(("keyring", "win32cred", "win32crypt"), "đọc mật khẩu, khoá hoặc dữ liệu đăng nhập"), "hub": "dùng phần trong của Agent Hub"}
_CALLS = {**dict.fromkeys(("remove", "unlink", "rmtree", "removedirs", "rmdir"), "xoá hẳn (dùng trash của viec để bỏ vào thùng rác)"),
          **dict.fromkeys(("eval", "exec", "compile", "__import__"), "chạy mã bị giấu"), "system": "gọi lệnh hệ thống bằng os.system (dùng subprocess.run với danh sách)",
          "popen": "gọi lệnh hệ thống bằng os.popen (dùng subprocess.run với danh sách)"}
_LISTS = {"remove"}                        # list.remove, set.remove are fine: only os.remove, or .remove of a path


def _python(code: str) -> list[str]:
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return [f"lỗi cú pháp Python ở dòng {exc.lineno}: {exc.msg}"]
    found, from_os = [], set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
            found += [_MODULES[n.split(".")[0]] for n in names if n.split(".")[0] in _MODULES]
            if isinstance(node, ast.ImportFrom) and node.module in {"os", "shutil"}:
                from_os |= {a.asname or a.name for a in node.names if a.name in _CALLS}
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute) and node.func.attr in _CALLS:
                owner = node.func.value.id if isinstance(node.func.value, ast.Name) else ""
                if node.func.attr in {"compile", "eval", "exec"} and owner != "builtins":
                    continue                                       # re.compile, DataFrame.eval
                if node.func.attr not in _LISTS or owner == "os":
                    found.append(_CALLS[node.func.attr])
            elif isinstance(node.func, ast.Name) and (node.func.id in from_os or node.func.id in {"eval", "exec", "compile", "__import__"}):
                found.append(_CALLS.get(node.func.id, "xoá hẳn (dùng trash của viec để bỏ vào thùng rác)"))
            if any(k.arg == "shell" and not (isinstance(k.value, ast.Constant) and k.value.value is False) for k in node.keywords):
                found.append("chạy lệnh qua shell (dùng subprocess.run với danh sách)")
    return found


def missing(code: str) -> list[str]:
    """Libraries the script imports that this computer does not have: known before the user is asked, not after."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return []
    names = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    names |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module and not n.level}
    return sorted(n for n in names - {"viec", "__main__"} if n not in sys.stdlib_module_names and importlib.util.find_spec(n) is None)


def undefined(tree: ast.AST) -> list[str]:
    """Names the script uses and never makes: "sys.exit(1)" without "import sys" would only fail on the user's screen."""
    made, used = set(dir(builtins)) | {"__file__", "__name__", "__doc__"}, []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            if any(a.name == "*" for a in node.names):
                return []
            made |= {(a.asname or a.name).split(".")[0] for a in node.names}
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            made.add(node.name)
        elif isinstance(node, ast.arg):
            made.add(node.arg)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            made.add(node.name)
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            made.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            made.add(node.rest)
        elif isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Load):
                used.append(node.id)
            else:
                made.add(node.id)
    return list(dict.fromkeys(n for n in used if n not in made))


def _zero(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and type(node.value) in (int, float) and node.value == 0


def _never_counted(tree: ast.AST) -> list[str]:
    """Totals that start at 0, are shown to the user, and that nothing ever adds to."""
    zero, changed, shown = set(), set(), set()
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            blank = _zero(node.value) or isinstance(node.value, ast.Dict) and node.value.values and all(map(_zero, node.value.values))
            (zero if blank else changed).add(node.targets[0].id)
        elif isinstance(node, ast.Name):
            up = parents.get(node)
            if isinstance(node.ctx, ast.Store):
                if not isinstance(up, ast.Assign) or len(up.targets) != 1:           # a loop, a tuple, "+=": it gets values
                    changed.add(node.id)
            elif isinstance(up, ast.Subscript) and isinstance(up.ctx, ast.Store) or isinstance(up, ast.Attribute):
                changed.add(node.id)                                                 # total["x"] = …, total.update(…)
            elif isinstance(up, ast.Subscript):
                shown.add(node.id)
            elif isinstance(up, (ast.FormattedValue, ast.List, ast.Tuple)) or isinstance(up, ast.Call) and node in up.args:
                name = up.func.id if isinstance(up, ast.Call) and isinstance(up.func, ast.Name) else ""
                (changed if isinstance(up, ast.Call) and name not in {"print", "str", "round", "format", "int", "float"} else shown).add(node.id)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            changed |= set(node.names)
    return sorted((zero - changed) & shown)


_READS = re.compile(r"\bopen\(|\.read(?:_text|_bytes|lines?)?\(|read_excel\(|\bDocument\(\s*[^)\s]|PdfReader\(|load_workbook\(|DictReader|csv\.reader|read_csv|json\.load|\bGet-Content\b|Import-Csv")
# the request is about what is IN the files, not about their names, sizes or dates
_CONTENT = re.compile(r"\b(?:doc|tong hop|tom tat|bao cao tong|rut ra|trich)\b.*\b(?:file|tep|tai lieu|bao cao|thu muc|folder|hoa don)\b|\bnoi dung (?:cua |cac |trong |tung )*(?:file|tep)")
_OUTSIDE = re.compile(r"\b(?:ten (?:file|tep|cac file)|danh sach (?:file|tep|cac file)|dung luong|kich thuoc|bao nhieu file)\b")


def about_content(request: str) -> bool:
    said = " ".join(fold(request).casefold().split())
    return bool(_CONTENT.search(said)) and not _OUTSIDE.search(said)


def hollow(code: str, request: str) -> list[str]:
    """A script that would run without an error and still give the user nothing true. For Python only."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return []                                                                    # refusals says so
    found = []
    if names := undefined(tree):
        found.append(f"dùng tên chưa khai báo hoặc chưa import: {', '.join(names[:5])}")
    if names := _never_counted(tree):
        found.append(f"biến {', '.join(names[:5])} luôn bằng 0 mà vẫn đưa cho người dùng: đọc số thật trong file rồi mới tính")
    if about_content(request) and not _READS.search(code):
        found.append("người dùng cần nội dung bên trong file nhưng script không hề đọc file nào")
    return found


_FIGURE = re.compile(r"[:=|]\s*(-?\d[\d.,]*)(?![\d/:\-])")


def all_zero(text: str) -> bool:
    """Every figure the result gives is 0: "Doanh thu: 0, Chi phí: 0, Lợi nhuận: 0" is not a report."""
    figures = [re.sub(r"\D", "", x) for x in _FIGURE.findall(text)]
    return len(figures) >= 2 and not any(f.strip("0") for f in figures)


# str() of a TypeError, NameError or AttributeError: never the fault of the file the script was reading
_OWN_BUG = re.compile(r"\bunhashable type|object (?:has no attribute|is not (?:callable|iterable|subscriptable|an iterator)|does not support item)|indices must be |unsupported operand type"
                      r"|name '\w+' is not defined|cannot access local variable|local variable '\w+' referenced|positional arguments?\b|unexpected keyword argument"
                      r"|can only concatenate|not supported between instances|expected str, bytes or os\.PathLike|must be (?:str|real number|a string), not ")
# with its accents: "Lợi nhuận: 240" is no error
_ERROR_LINE = re.compile(r"^\W*(?:lỗi|error|failed|exception|không (?:thể|(?:đọc|mở|xử lý|tính|chuyển|đổi tên|sao chép|copy|ghi|truy cập)\b[^:]{0,40}\bđược))\b", re.IGNORECASE)
_NONE_DONE = re.compile(r"(?<![\d.,])0 (?:file|tep|anh|muc|thu muc|dong|tai lieu|video|hoa don)\b")


def own_bug(text: str) -> bool:
    """The script caught its own programming mistake again and again and ended "well": half of what it says, or more, is that mistake."""
    lines = [line for line in text.splitlines() if line.strip()]
    bad = sum(bool(_OWN_BUG.search(line)) for line in lines)
    return bad > 0 and bad * 2 >= len(lines)


def nothing_worked(text: str) -> bool:
    """Every item ended in an error (no permission, a broken file): the script ran, the job is not done."""
    lines = [unicodedata.normalize("NFC", line) for line in text.splitlines() if line.strip()]
    bad = [line for line in lines if _ERROR_LINE.search(line)]
    return bool(bad) and (len(bad) == len(lines) or len(bad) * 2 >= len(lines) and any(_NONE_DONE.search(fold(line).casefold()) for line in lines))


def refusals(language: str, code: str) -> list[str]:
    """Why this script is not even shown for approval; [] = it may be."""
    found = [why for pattern, why in _REFUSED if pattern.search(code)]
    if language == "powershell" and re.search(r"(?:^|[;|&{(\s])(?:ri|rd|del|erase|rm)\s|\.Delete\(|::Delete", code, re.IGNORECASE | re.MULTILINE):
        found.append("xoá hẳn (viết bằng python và dùng trash của viec để bỏ vào thùng rác)")
    return list(dict.fromkeys([*found, *(_python(code) if language == "python" else [])]))


_EFFECTS = [
    (r"\btrash\(", "bỏ file vào thùng rác (lấy lại được)"),
    (r"\bmove\(|\.rename\(|\.replace\(\s*(?:Path|target|new|dst|dest)|\bos\.(?:rename|replace)\b|Move-Item|Rename-Item", "đổi tên hoặc chuyển chỗ file"),
    (r"\bexcel\(|\bto_pdf\(|\.write_(?:text|bytes)\(|\bopen\([^)\n]*['\"][wax]b?\+?['\"]|\.save(?:As|fig|_as)?\(|\bcopy(?:2|file|tree)?\(|Copy-Item|Set-Content|Out-File|Add-Content|New-Item|Export-Csv|\.writestr?\(|ExportAsFixedFormat|\b(?:mkdir|makedirs)\(", "tạo hoặc ghi file"),
    (r"\bsubprocess\b|Start-Process|os\.startfile|\.Dispatch(?:Ex)?\(|New-Object\s+-ComObject", "mở hoặc điều khiển chương trình khác"),
    (r"Stop-Process|taskkill|\.kill\(|\.terminate\(", "tắt chương trình đang chạy"),
    (r"Set-ItemProperty|winreg\.(?:Set|Create|Delete)|SystemParametersInfo", "đổi cài đặt Windows của bạn"),
    (r"SendInput|keybd_event|SendKeys|mouse_event|pyautogui", "gõ phím hoặc bấm chuột"),
    (r"Set-Clipboard|SetClipboard", "đổi nội dung clipboard"),
]


def effects(code: str) -> list[str]:
    """What the script does to the computer, by its code; [] = it only looks."""
    return [what for pattern, what in _EFFECTS if re.search(pattern, code, re.IGNORECASE)]
