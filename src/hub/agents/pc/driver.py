"""Hands and eyes for one window of a Windows program: what is in it as numbered elements, and small actions on them.

Uses UI Automation, the interface screen readers use, through the copy that ships with Windows (.NET in PowerShell), so
nothing has to be installed. A button is pressed through its own interface, not with the mouse: it works while the window
is behind others and does not disturb whoever sits at the computer. No picture of the screen goes to a model.

No decisions here: ``policy`` says what may be done, ``graph`` asks the model and the user.
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
from pathlib import Path

from ... import cancel, windows
from ...memory.store import data_dir
from ...progress import report as progress

MAX_ROWS = 260
ANSWER_SECONDS = 12
PATIENCE = 60                            # seconds to wait for the user's hands to leave the mouse


class PcError(RuntimeError):
    pass


class InUse(PcError):
    """Somebody is using the mouse or the keyboard: theirs comes first."""


# Reads one JSON request per line, answers one JSON line. ASCII only: Windows PowerShell reads a file without a mark as ANSI.
_WORKER = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$utf8 = New-Object Text.UTF8Encoding $false
$in = New-Object IO.StreamReader ([Console]::OpenStandardInput()), $utf8
$out = New-Object IO.StreamWriter ([Console]::OpenStandardOutput()), $utf8
$out.AutoFlush = $true
$Element = [System.Windows.Automation.AutomationElement]
$ValueP = [System.Windows.Automation.ValuePattern]
$ToggleP = [System.Windows.Automation.TogglePattern]
$SelectP = [System.Windows.Automation.SelectionItemPattern]
$InvokeP = [System.Windows.Automation.InvokePattern]
$ExpandP = [System.Windows.Automation.ExpandCollapsePattern]
$ScrollP = [System.Windows.Automation.ScrollPattern]
$any = [System.Windows.Automation.Automation]::ControlViewCondition
$acts = 'Button','Edit','ComboBox','CheckBox','RadioButton','Hyperlink','ListItem','MenuItem','TabItem','SplitButton','TreeItem','DataItem'
$script:found = @{}
function Pattern($e, $p) { $o = $null; if ($e.TryGetCurrentPattern($p, [ref]$o)) { $o } else { $null } }
function Cut($s, $n) { $s = ([string]$s) -replace '\s+', ' '; $s = $s.Trim(); if ($s.Length -gt $n) { $s.Substring(0, $n) } else { $s } }
function All($w) {
  $c = New-Object System.Windows.Automation.CacheRequest
  foreach ($p in $Element::NameProperty, $Element::ControlTypeProperty, $Element::IsEnabledProperty, $Element::IsOffscreenProperty, $Element::IsPasswordProperty,
    $Element::AutomationIdProperty, $Element::HelpTextProperty, $Element::IsInvokePatternAvailableProperty, $ValueP::ValueProperty, $ValueP::IsReadOnlyProperty,
    $ToggleP::ToggleStateProperty, $SelectP::IsSelectedProperty) { $c.Add($p) }
  $a = $c.Activate()
  try { $w.FindAll([System.Windows.Automation.TreeScope]::Descendants, $any) } finally { $a.Dispose() }
}
function Have($e, $p) { $v = $e.GetCachedPropertyValue($p, $true); if ($v -eq [System.Windows.Automation.AutomationElement]::NotSupported) { $null } else { $v } }
function Look($h, $max) {
  $w = $Element::FromHandle([IntPtr][int64]$h)
  $script:found = @{}; $rows = New-Object Collections.ArrayList; $n = 0; $left = 0; $last = ''
  foreach ($e in (All $w)) {
    $k = $e.Cached; $type = $k.ControlType.ProgrammaticName.Substring(12); $name = Cut $k.Name 160
    $page = $type -eq 'Document' -and $null -ne (Have $e $ValueP::ValueProperty) -and (Have $e $ValueP::IsReadOnlyProperty) -eq $false
    $act = $page -or ($acts -contains $type) -or ($type -notin 'Text','Document','Pane','Window','Image' -and (Have $e $Element::IsInvokePatternAvailableProperty) -and $name)
    if (-not $act) {
      if ($type -notin 'Text','Document','Image','Header','StatusBar','ProgressBar','Group' -or $type -in 'Image','Group' -and -not $name) { continue }
      $text = $name
      if ($type -eq 'ProgressBar') { $text = Cut ($name + ' ' + [string](Have $e $ValueP::ValueProperty)) 160 }
      if ($type -eq 'Document' -or -not $text -or $last.Contains($text)) { continue }
      if ($rows.Count -ge $max) { $left++; continue }
      [void]$rows.Add(@{ t = $text }); $last = $text; continue
    }
    if ($type -eq 'Button' -and $k.AutomationId -in 'Minimize', 'Maximize', 'Restore', 'Close', 'Minimize-Restore', 'Maximize-Restore') { continue }
    if (-not $name) { $name = Cut $k.HelpText 80 }
    if (-not $name) { $name = Cut $k.AutomationId 60 }
    if (-not $name -and $type -in 'Button','ListItem','DataItem','TreeItem','Hyperlink') { continue }
    if ($rows.Count -ge $max) { $left++; continue }
    $n++; $script:found[$n] = $e
    $value = if ($k.IsPassword) { '' } else { Cut (Have $e $ValueP::ValueProperty) 300 }
    $on = (Have $e $ToggleP::ToggleStateProperty); $sel = (Have $e $SelectP::IsSelectedProperty)
    [void]$rows.Add(@{ n = $n; role = $type; name = $name; value = $value; secret = [bool]$k.IsPassword; disabled = -not $k.IsEnabled
      off = [bool]$k.IsOffscreen; readonly = [bool](Have $e $ValueP::IsReadOnlyProperty); checked = ("$on" -eq 'On') -or ($sel -eq $true) })
    $last = $name
  }
  @{ title = Cut $w.Current.Name 200; enabled = $w.Current.IsEnabled; rows = @($rows); left = $left }
}
function Press($e) {
  if ($p = Pattern $e $InvokeP::Pattern) { $p.Invoke(); return }
  if ($p = Pattern $e $SelectP::Pattern) { $p.Select(); return }
  if ($p = Pattern $e $ToggleP::Pattern) { $p.Toggle(); return }
  if ($p = Pattern $e $ExpandP::Pattern) { if ($p.Current.ExpandCollapseState -eq 'Collapsed') { $p.Expand() } else { $p.Collapse() }; return }
  throw 'NO_PATTERN'
}
function Act($q) {
  if ($q.do -eq 'scroll') {
    $w = $Element::FromHandle([IntPtr][int64]$q.handle)
    $c = New-Object System.Windows.Automation.PropertyCondition $Element::IsScrollPatternAvailableProperty, $true
    foreach ($e in $w.FindAll([System.Windows.Automation.TreeScope]::Descendants, $c)) {
      $p = Pattern $e $ScrollP::Pattern
      if ($p -and $p.Current.VerticallyScrollable) {
        $p.Scroll('NoAmount', $(if ($q.text -eq 'up') { 'LargeDecrement' } else { 'LargeIncrement' })); return }
    }
    throw 'NO_PATTERN'
  }
  $e = $script:found[[int]$q.n]
  if (-not $e) { throw 'GONE' }
  if ((Cut $e.Current.Name 160) -ne $q.name -and $q.named) { throw 'GONE' }
  if (-not $e.Current.IsEnabled) { throw 'DISABLED' }
  if ($e.Current.IsPassword) { throw 'SECRET' }
  switch ($q.do) {
    'click' { Press $e }
    'type' { $p = Pattern $e $ValueP::Pattern; if (-not $p -or $p.Current.IsReadOnly) { throw 'NO_PATTERN' }; $p.SetValue([string]$q.text) }
    'focus' { $e.SetFocus() }
    { $_ -in 'check', 'uncheck' } {
      $want = $q.do -eq 'check'
      if ($p = Pattern $e $ToggleP::Pattern) { if (($p.Current.ToggleState -eq 'On') -ne $want) { $p.Toggle() } }
      elseif ($p = Pattern $e $SelectP::Pattern) { if ($want) { $p.Select() } else { $p.RemoveFromSelection() } }
      else { Press $e } }
    'select' {
      $open = Pattern $e $ExpandP::Pattern
      if ($open) { $open.Expand(); Start-Sleep -Milliseconds 350 }
      $c = New-Object System.Windows.Automation.PropertyCondition $Element::ControlTypeProperty, ([System.Windows.Automation.ControlType]::ListItem)
      $items = @($e.FindAll([System.Windows.Automation.TreeScope]::Descendants, $c))
      if (-not $items.Count) { $items = @($Element::FromHandle([IntPtr][int64]$q.handle).FindAll([System.Windows.Automation.TreeScope]::Descendants, $c)) }
      $want = ([string]$q.text).Trim()
      $hit = $items | Where-Object { $_.Current.Name.Trim() -eq $want } | Select-Object -First 1
      if (-not $hit) { $hit = $items | Where-Object { $_.Current.Name.IndexOf($want, [StringComparison]::OrdinalIgnoreCase) -ge 0 } | Select-Object -First 1 }
      if (-not $hit) { $names = ($items | Select-Object -First 25 | ForEach-Object { Cut $_.Current.Name 60 }) -join ' | '
        if ($open) { try { $open.Collapse() } catch { } }; throw "OPTIONS $names" }
      if ($p = Pattern $hit $SelectP::Pattern) { $p.Select() } else { Press $hit }
      if ($open) { try { $open.Collapse() } catch { } } }
    default { throw 'UNKNOWN' }
  }
}
$out.WriteLine('{"ready":true}')
while ($null -ne ($line = $in.ReadLine())) {
  try {
    $q = $line | ConvertFrom-Json
    if ($q.do -eq 'look') { $r = Look $q.handle $q.max } else { Act $q; $r = @{} }
    $r.ok = $true
  } catch { $r = @{ ok = $false; error = [string]$_.Exception.GetBaseException().Message } }
  $out.WriteLine(($r | ConvertTo-Json -Compress -Depth 4))
}
"""


class Worker:
    """The PowerShell process behind a Driver."""

    def __init__(self):
        script = data_dir() / "uia.ps1"
        script.write_text(_WORKER, encoding="ascii")
        root = os.environ.get("SystemRoot", r"C:\Windows")
        self.process = subprocess.Popen(
            [str(Path(root, r"System32\WindowsPowerShell\v1.0\powershell.exe")), "-NoProfile", "-NonInteractive",
             "-ExecutionPolicy", "Bypass", "-File", str(script)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.lines: queue.Queue = queue.Queue()
        threading.Thread(target=self._read, daemon=True, name="hub-uia").start()
        self._answer(30)

    def _read(self) -> None:
        for line in self.process.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def _answer(self, seconds: float) -> dict:
        try:
            line = self.lines.get(timeout=seconds)
        except queue.Empty:
            self.close()
            raise TimeoutError from None
        if line is None:
            raise PcError("phần đọc cửa sổ của Windows không chạy được")
        return json.loads(line)

    def ask(self, seconds: float = ANSWER_SECONDS, **request) -> dict:
        try:
            self.process.stdin.write(json.dumps(request) + "\n")
            self.process.stdin.flush()
        except (OSError, ValueError) as exc:
            raise PcError("phần đọc cửa sổ của Windows đã dừng") from exc
        return self._answer(seconds)

    def close(self) -> None:
        self.process.kill()


_ERRORS = {"GONE": "nút đó không còn trong cửa sổ, hãy nhìn lại", "DISABLED": "phần tử đang bị khoá, chưa bấm được",
           "SECRET": "ô mật khẩu: người dùng tự nhập", "NO_PATTERN": "ứng dụng không cho làm thao tác này với phần tử đó"}


class Driver:
    """One program. ``handle`` follows the dialogs it opens."""

    def __init__(self, handle: int, pid: int, known: list[int] = (), worker=None):
        self.handle, self.pid, self.known = handle, pid, set(known) | {handle}
        self.main = handle
        self._seen = 0                                   # the window the last look was at
        self._make = worker or Worker
        self._worker = None

    def _ask(self, **request) -> dict:
        if self._worker is None:
            self._worker = self._make()
        try:
            answer = self._worker.ask(**request)
        except TimeoutError:
            self._worker = None
            if request["do"] == "look":
                raise PcError("ứng dụng không trả lời (có thể đang bận hoặc bị treo)") from None
            return {"ok": True}                          # some programs answer only when the dialog they opened is closed
        if not answer.get("ok"):
            error = str(answer.get("error", ""))
            if error.startswith("OPTIONS "):
                raise PcError(f"không có lựa chọn «{request.get('text', '')}»; đang có: {error[8:]}")
            raise PcError(_ERRORS.get(error, f"không làm được ({error[:120]})"))
        return answer

    def _follow(self) -> None:
        """A dialog the program opened comes before its main window; when it closes, back to the main one."""
        mine = [w for w in windows.open_windows() if w.pid == self.pid or w.handle == self.main]
        fresh = next((w for w in mine if w.handle not in self.known), None)
        alive = {w.handle for w in mine}
        self.handle = fresh.handle if fresh else self.main if self.main in alive else next(iter(alive), 0)
        if not self.handle:
            raise PcError("cửa sổ của ứng dụng đã đóng")
        self.handle = windows.blocked_by(self.handle) or self.handle      # a question that was open before the hub came

    def look(self) -> dict:
        self._follow()
        windows.unfold(self.handle)                      # a minimized window shows nothing of its content
        tries, before = 10 if self.handle != self._seen else 1, -1
        for left in reversed(range(tries)):
            try:
                page = self._ask(do="look", handle=self.handle, max=MAX_ROWS)
            except PcError:                              # the logo of a program that starts goes away while it is read
                if not left:
                    raise
                page = {"rows": []}
            if not left or len(page["rows"]) == before and left < tries - 2 and any(r.get("n") for r in page["rows"]):
                break
            before = len(page["rows"])
            cancel.sleep(0.7)                            # a program with a web page inside builds its list when first asked
            self._follow()
        self._seen = self.handle
        page["dialog"] = self.handle != self.main
        return page

    def act(self, do: str, element: dict | None, text: str = "") -> None:
        if do == "wait":
            cancel.sleep(min(20.0, max(1.0, float(text) if str(text).replace(".", "", 1).isdigit() else 3.0)))
            return
        if do == "press":
            self._press(element, text)
            return
        self._ask(do=do, handle=self.handle, text=text, n=(element or {}).get("n", 0), name=(element or {}).get("name", ""),
                  named=bool((element or {}).get("named", False)))
        time.sleep(0.4)

    def _press(self, element: dict | None, key: str) -> None:
        """Real keys go to the window in front, so this one must be there."""
        keys = {"enter": "enter", "escape": "esc", "esc": "esc"}
        if key.casefold() not in keys:
            raise PcError("chỉ nhấn được Enter hoặc Escape")
        if not windows.show(self.handle):
            raise PcError("không đưa được cửa sổ lên trước để nhấn phím" + (" (máy đang khoá màn hình)" if windows.locked() else ""))
        if element:
            self._ask(do="focus", handle=self.handle, n=element["n"], name=element["name"], named=False)
        if not windows.press(self.handle, keys[key.casefold()]):
            raise PcError("cửa sổ khác vừa nhảy lên trước nên tôi không nhấn phím")
        time.sleep(0.4)

    # -- by looking (sight.py): the real mouse and keyboard, so the window must be in front
    def see(self) -> str:
        """A picture of the window as it is now."""
        self._follow()
        windows.unfold(self.handle)
        for _try in range(4):
            if path := windows.picture(self.handle):
                return path
            cancel.sleep(0.7)                            # nothing drawn yet
        raise PcError("không chụp được cửa sổ này (ứng dụng không cho chụp hoặc đang tối đen)")

    def touch(self, do: str, box: list[int] | None = None, text: str = "") -> None:
        """``box``: [top, left, bottom, right] in thousandths of the picture."""
        if do == "wait":
            self.act("wait", None, text)
            return
        for waited in range(2 * PATIENCE):
            if not windows.person_active():
                break
            if waited == 4:
                progress("Chờ bạn ngừng dùng chuột…")
            cancel.sleep(0.5)
        else:
            raise InUse("máy đang có người dùng chuột hoặc bàn phím nên tôi không giành. Khi rảnh tay, nhắn `/pc làm tiếp việc vừa rồi`")
        if windows.locked():
            raise PcError("máy đang khoá màn hình nên không bấm chuột được")
        if windows.front() != self.handle and not windows.show(self.handle):
            raise PcError("không đưa được cửa sổ lên trước để bấm")
        try:
            self._touch(do, box, text)
        finally:
            windows.mark_input()
        cancel.sleep(0.8)

    def _touch(self, do: str, box: list[int] | None, text: str) -> None:
        if do in {"click", "double"}:
            done = windows.click(self.handle, (box[1] + box[3]) / 2000, (box[0] + box[2]) / 2000, twice=do == "double")
            why = "chỗ đó đang bị cửa sổ khác che"
        elif do == "type":
            done, why = windows.write(self.handle, text), "cửa sổ khác vừa nhảy lên trước nên tôi không nhập"
        elif do == "scroll":
            done, why = windows.wheel(self.handle, text.casefold() == "up"), "cửa sổ khác đang che"
        else:
            keys = {"enter": "enter", "escape": "esc", "esc": "esc", "up": "up", "down": "down", "left": "left", "right": "right", "space": "space", "tab": "tab"}
            if text.casefold() not in keys:
                raise PcError(f"không nhấn được phím «{text[:20]}»")
            done, why = windows.press(self.handle, keys[text.casefold()]), "cửa sổ khác vừa nhảy lên trước nên tôi không nhấn phím"
        if not done:
            raise PcError(why)

    def picture(self) -> str:
        """A picture of this window only, for the user; '' when it cannot be taken."""
        return windows.picture(self.handle)

    def close(self) -> None:
        if self._worker is not None:
            self._worker.close()
            self._worker = None
