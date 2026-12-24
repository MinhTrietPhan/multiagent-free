"""What a script of the Task Agent may not contain, and what it will do to the computer, read from the script itself.

The user approves every script, but few people read code, and the words around it come from a model. So code looks at it
first: ``refusals`` sends a script back to be written another way (deleting for good, the network, security settings,
passwords, hidden code), ``effects`` tells the user what the script does in words that do not come from the model.
This is a net for mistakes, not a wall against somebody clever: the approval stays the real gate.
"""
from __future__ import annotations

import ast
import importlib.util
import re
import sys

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
