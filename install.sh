#!/usr/bin/env bash
# Agent Hub installer for macOS, Linux and Git Bash on Windows.
#
# One line, defaults (folder ~/agent-hub):
#   curl -fsSL https://raw.githubusercontent.com/MinhTrietPhan/multiagent-free/main/install.sh | bash
# With options:
#   curl -fsSL https://raw.githubusercontent.com/MinhTrietPhan/multiagent-free/main/install.sh | bash -s -- --dir ~/tools/agent-hub --full
# From a folder you already cloned:
#   ./install.sh
#
# Steps: git clone (or git pull), a Python virtual environment in <dir>/.venv, pip install -e, .env from
# .env.example (never overwritten), the VS Code extension when Node.js is there, and links in ~/.local/bin so
# `hub` works in any new terminal. Safe to run again.
set -euo pipefail

DIR=""
REPO="https://github.com/MinhTrietPhan/multiagent-free.git"
SOURCE=""
FULL=0
NO_EXTENSION=0
NO_PATH=0
while [ $# -gt 0 ]; do
  case "$1" in
    --dir) DIR="$2"; shift 2 ;;
    --repo) REPO="$2"; shift 2 ;;
    --source) SOURCE="$2"; shift 2 ;;
    --full) FULL=1; shift ;;
    --no-extension) NO_EXTENSION=1; shift ;;
    --no-path) NO_PATH=1; shift ;;
    -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
    *) echo "Tuỳ chọn lạ: $1 (xem --help)"; exit 2 ;;
  esac
done

step() { printf '\033[36m==> %s\033[0m\n' "$1"; }
ok() { printf '\033[32m    %s\033[0m\n' "$1"; }
warn() { printf '\033[33m    %s\033[0m\n' "$1"; }
fail() { printf '\033[31mLỖI: %s\033[0m\n' "$1" >&2; exit 1; }
has() { command -v "$1" >/dev/null 2>&1; }

if [ -z "$DIR" ]; then
  here="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)"
  if [ -n "$here" ] && [ -f "$here/pyproject.toml" ] && [ -e "$here/.git" ]; then DIR="$here"; else DIR="$HOME/agent-hub"; fi
fi

step "Kiểm tra phần mềm cần có"
has git || fail "Chưa có Git. Cài git rồi chạy lại."
ok "$(git --version)"
PY=""
for cand in python3.12 python3.13 python3.11 python3 python; do
  if has "$cand" && "$cand" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
    PY="$cand"; break
  fi
done
[ -n "$PY" ] || fail "Cần Python 3.11 trở lên (python3 --version). Cài Python mới rồi chạy lại."
ok "Python: $("$PY" --version 2>&1)"

step "Lấy mã nguồn vào $DIR"
if [ -e "$DIR/.git" ]; then
  git -C "$DIR" pull --ff-only
  ok "Đã có sẵn, đã cập nhật."
elif [ -d "$DIR" ] && [ -n "$(ls -A "$DIR" 2>/dev/null)" ]; then
  fail "$DIR đã có file nhưng không phải bản clone của agent-hub. Chọn thư mục khác bằng --dir."
else
  git clone "${SOURCE:-$REPO}" "$DIR"
fi

step "Tạo môi trường Python (.venv) và cài hub"
if [ -x "$DIR/.venv/bin/python" ]; then BIN="$DIR/.venv/bin"
elif [ -x "$DIR/.venv/Scripts/python.exe" ]; then BIN="$DIR/.venv/Scripts"
else
  "$PY" -m venv "$DIR/.venv"
  if [ -d "$DIR/.venv/bin" ]; then BIN="$DIR/.venv/bin"; else BIN="$DIR/.venv/Scripts"; fi
fi
VPY="$BIN/python"; [ -x "$VPY" ] || VPY="$BIN/python.exe"
EXTRAS="research,telegram,docs,images"
[ "$FULL" = 1 ] && EXTRAS="research,research-browser,telegram,docs,images,voice,mcp,tokens"
( cd "$DIR" && "$VPY" -m pip install --disable-pip-version-check -q --upgrade pip \
    && "$VPY" -m pip install --disable-pip-version-check -q -c constraints.txt -e ".[$EXTRAS]" ) || fail "pip install"
ok "Đã cài: agent-hub[$EXTRAS]"
if [ "$FULL" = 1 ]; then
  step "Tải Chromium cho /browse (Playwright)"
  "$VPY" -m playwright install chromium || fail "playwright install chromium"
fi
printf '{"extras": "%s", "python": "%s", "installed": "%s"}\n' "$EXTRAS" "$VPY" "$(date '+%Y-%m-%d %H:%M')" \
  > "$DIR/.hub-install.json"

step "File cấu hình .env"
if [ -f "$DIR/.env" ]; then ok ".env đã có: giữ nguyên."
else cp "$DIR/.env.example" "$DIR/.env"; chmod 600 "$DIR/.env" 2>/dev/null || true; ok "Đã tạo .env từ .env.example."; fi

if [ "$NO_EXTENSION" = 0 ]; then
  step "Extension VS Code"
  if ! has npm; then
    warn "Không có Node.js/npm: bỏ qua. Cài Node.js LTS (https://nodejs.org) rồi chạy lại script này."
  else
    ( cd "$DIR/vscode-extension" && npm install --no-audit --no-fund && npm run package ) || fail "build extension"
    VERSION="$("$VPY" -c 'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["version"])' \
      "$DIR/vscode-extension/package.json")"
    VSIX="$DIR/vscode-extension/agent-hub-vscode-$VERSION.vsix"
    if has code; then
      code --install-extension "$VSIX" --force && ok "Đã cài extension. Trong VS Code: Developer: Reload Window."
    else
      warn "Không có lệnh 'code': trong VS Code chọn Extensions → … → Install from VSIX → $VSIX"
    fi
    printf '    Trong VS Code Settings (JSON) đặt:\n      "agentHub.pythonPath": "%s",\n      "agentHub.hubDir": "%s"\n' "$VPY" "$DIR"
  fi
fi

if [ "$NO_PATH" = 0 ]; then
  step "Thêm lệnh hub vào PATH (~/.local/bin)"
  mkdir -p "$HOME/.local/bin"
  for name in hub hub-telegram hub-mcp hub-serve hub-eval repo-context; do
    for target in "$BIN/$name" "$BIN/$name.exe"; do
      [ -e "$target" ] && ln -sf "$target" "$HOME/.local/bin/$(basename "$target")" && break
    done
  done
  case ":$PATH:" in
    *":$HOME/.local/bin:"*) ok "~/.local/bin đã có trong PATH." ;;
    *) warn "~/.local/bin chưa có trong PATH: thêm dòng  export PATH=\"\$HOME/.local/bin:\$PATH\"  vào ~/.bashrc hoặc ~/.zshrc" ;;
  esac
fi

echo
printf '\033[32mAgent Hub đã cài xong.\033[0m\n'
echo "  1. Mở $DIR/.env, điền GOOGLE_API_KEY (lấy ở https://aistudio.google.com/apikey)."
echo "  2. Mở terminal MỚI, gõ: hub     (rồi /doctor để kiểm tra)"
[ "$NO_PATH" = 1 ] && echo "     (không có PATH: chạy $BIN/hub)"
echo "  3. Cập nhật sau này: hub update"
