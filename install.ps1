<#
Agent Hub installer for Windows (PowerShell 5.1+).

One line, defaults (folder $HOME\agent-hub):
    irm https://raw.githubusercontent.com/MinhTrietPhan/multiagent-free/main/install.ps1 | iex

With options:
    & ([scriptblock]::Create((irm https://raw.githubusercontent.com/MinhTrietPhan/multiagent-free/main/install.ps1))) -Dir D:\agent-hub -Full

From a folder you already cloned:
    .\install.ps1

Messages are Vietnamese without accents: this file must stay ASCII (PowerShell 5.1 misreads UTF-8
without a BOM, and `irm | iex` breaks on a BOM).

What it does: git clone (or git pull), a Python virtual environment in <Dir>\.venv, pip install -e,
.env from .env.example (never overwritten), the VS Code extension when Node.js is there, and <Dir>\.venv\Scripts
on your user PATH so `hub` works in any new terminal. Run it again at any time: every step is safe to repeat.
#>
param(
    [string]$Dir = "",
    [string]$Repo = "https://github.com/MinhTrietPhan/multiagent-free.git",
    [string]$Source = "",                 # clone from this folder/URL instead of $Repo (offline, tests)
    [switch]$Full,                        # + browser (Playwright/Chromium), voice, MCP server, exact token counts
    [switch]$NoExtension,                 # skip the VS Code extension
    [switch]$NoPath                       # do not add hub to the user PATH
)
# Native tools (git, pip, npm) write progress to stderr; PowerShell 5.1 turns that into errors under "Stop".
# So errors are checked by exit code (Run) and cmdlets that must not fail get -ErrorAction Stop.
$ErrorActionPreference = "Continue"

function Step([string]$Text) { Write-Host "==> $Text" -ForegroundColor Cyan }
function Ok([string]$Text) { Write-Host "    $Text" -ForegroundColor Green }
function Warn([string]$Text) { Write-Host "    $Text" -ForegroundColor Yellow }
function Fail([string]$Text) { Write-Host "LOI: $Text" -ForegroundColor Red; throw $Text }
function Has([string]$Name) { return [bool](Get-Command $Name -ErrorAction SilentlyContinue) }
function Run([string]$Exe, [string[]]$Arguments, [string]$What) {
    & $Exe @Arguments 2>&1 | ForEach-Object { Write-Host "    $_" -ForegroundColor DarkGray }
    if ($LASTEXITCODE -ne 0) { Fail "$What (ma loi $LASTEXITCODE)" }
}

# Run from inside a checkout: install that checkout.
if (-not $Dir) {
    if ($PSScriptRoot -and (Test-Path (Join-Path $PSScriptRoot "pyproject.toml")) -and (Test-Path (Join-Path $PSScriptRoot ".git"))) {
        $Dir = $PSScriptRoot
    } else {
        $Dir = Join-Path $HOME "agent-hub"
    }
}
$Dir = [System.IO.Path]::GetFullPath($Dir)

Step "Kiem tra phan mem can co"
if (-not (Has "git")) { Fail "Chua co Git. Cai tu https://git-scm.com roi mo PowerShell moi va chay lai." }
Ok ("git: " + (git --version))

$python = $null
$candidates = @(@("py", "-3.12"), @("py", "-3.13"), @("py", "-3.11"), @("python"), @("python3"))
foreach ($cand in $candidates) {
    if (-not (Has $cand[0])) { continue }
    $extra = @($cand | Select-Object -Skip 1)
    $version = & $cand[0] @extra -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
    if ($LASTEXITCODE -eq 0 -and $version) {
        $parts = $version.Trim().Split(".")
        if ([int]$parts[0] -eq 3 -and [int]$parts[1] -ge 11) { $python = $cand; break }
    }
}
if (-not $python) { Fail "Can Python 3.11 tro len. Cai tu https://www.python.org/downloads/ (tick 'Add python.exe to PATH') roi chay lai." }
$pyExe = $python[0]; $pyArgs = @($python | Select-Object -Skip 1)
Ok ("Python: " + (& $pyExe @pyArgs --version))

Step "Lay ma nguon vao $Dir"
if (Test-Path (Join-Path $Dir ".git")) {
    Run "git" @("-C", $Dir, "pull", "--ff-only") "git pull"
    Ok "Da co san, da cap nhat."
} elseif ((Test-Path $Dir) -and (Get-ChildItem $Dir -Force | Select-Object -First 1)) {
    Fail "$Dir da co file nhung khong phai ban clone cua agent-hub. Chon thu muc khac bang -Dir."
} else {
    $from = if ($Source) { $Source } else { $Repo }
    Run "git" @("clone", $from, $Dir) "git clone"
}

Step "Tao moi truong Python (.venv) va cai hub"
$venvPy = Join-Path $Dir ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPy)) { Run $pyExe ($pyArgs + @("-m", "venv", (Join-Path $Dir ".venv"))) "tao .venv" }
$extras = "research,telegram,docs,images"
if ($Full) { $extras = "research,research-browser,telegram,docs,images,voice,mcp,tokens" }
Push-Location $Dir
try {
    Run $venvPy @("-m", "pip", "install", "--disable-pip-version-check", "-q", "--upgrade", "pip") "nang pip"
    Run $venvPy @("-m", "pip", "install", "--disable-pip-version-check", "-q", "-c", "constraints.txt", "-e", ".[$extras]") "pip install"
} finally { Pop-Location }
Ok "Da cai: agent-hub[$extras]"
if ($Full) {
    Step "Tai Chromium cho /browse (Playwright)"
    Run $venvPy @("-m", "playwright", "install", "chromium") "playwright install chromium"
}
$info = @{ extras = $extras; python = $venvPy; installed = (Get-Date -Format "yyyy-MM-dd HH:mm") } | ConvertTo-Json
[System.IO.File]::WriteAllText((Join-Path $Dir ".hub-install.json"), $info, (New-Object System.Text.UTF8Encoding($false)))

Step "File cau hinh .env"
$envFile = Join-Path $Dir ".env"
if (Test-Path $envFile) { Ok ".env da co: giu nguyen." }
else { Copy-Item (Join-Path $Dir ".env.example") $envFile -ErrorAction Stop; Ok "Da tao .env tu .env.example." }

if (-not $NoExtension) {
    Step "Extension VS Code"
    if (-not (Has "npm")) {
        Warn "Khong co Node.js/npm: bo qua. Cai Node.js LTS (https://nodejs.org) roi chay lai script nay."
    } else {
        Push-Location (Join-Path $Dir "vscode-extension")
        try {
            Run "npm" @("install", "--no-audit", "--no-fund") "npm install"
            Run "npm" @("run", "package") "npm run package"
        } finally { Pop-Location }
        $version = (Get-Content (Join-Path $Dir "vscode-extension\package.json") -Raw | ConvertFrom-Json).version
        $vsix = Join-Path $Dir "vscode-extension\agent-hub-vscode-$version.vsix"
        if (Has "code") {
            Run "code" @("--install-extension", $vsix, "--force") "cai extension"
            Ok "Da cai extension. Trong VS Code: Developer: Reload Window."
        } else {
            Warn "Khong co lenh 'code': trong VS Code chon Extensions -> ... -> Install from VSIX -> $vsix"
        }
        Write-Host "    Trong VS Code Settings (JSON) dat:" -ForegroundColor Gray
        Write-Host ("      `"agentHub.pythonPath`": `"" + ($venvPy -replace '\\', '/') + "`",") -ForegroundColor Gray
        Write-Host ("      `"agentHub.hubDir`": `"" + ($Dir -replace '\\', '/') + "`"") -ForegroundColor Gray
    }
}

$scripts = Join-Path $Dir ".venv\Scripts"
if (-not $NoPath) {
    Step "Them lenh hub vao PATH cua ban"
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    $parts = @(); if ($userPath) { $parts = $userPath.Split(";") | Where-Object { $_ } }
    if ($parts -contains $scripts) { Ok "Da co trong PATH." }
    else {
        [Environment]::SetEnvironmentVariable("Path", (($parts + $scripts) -join ";"), "User")
        Ok "Da them $scripts (mo terminal moi de dung)."
    }
}

Write-Host ""
Write-Host "Agent Hub da cai xong." -ForegroundColor Green
Write-Host "  1. Mo $envFile, dien GOOGLE_API_KEY (lay o https://aistudio.google.com/apikey)."
Write-Host "  2. Mo terminal MOI, go: hub     (roi /doctor de kiem tra)"
if ($NoPath) { Write-Host "     (khong co PATH: chay $scripts\hub.exe)" }
Write-Host "  3. Cap nhat sau nay: hub update"
