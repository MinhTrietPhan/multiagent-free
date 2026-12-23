"""A throw-away copy of the project ("shadow"): try things there, never in the user's files (0 requests).

The Code Agent uses it to
* run checks on a DRAFT patch before showing it to you (a broken draft is repaired first, you approve once),
* insert temporary log lines (JS/TS/Go/Rust/C#/Java) and read the values they print,
* run a reproduction test written in the project's own test framework.

The copy lives in the hub's data dir (code-agent/shadow/<stamp>) and is deleted afterwards. Heavy folders that
only hold installed packages (node_modules, .venv, venv) are LINKED, not copied: junctions on Windows, symlinks
elsewhere. They are unlinked before the copy is deleted, so deleting the copy never reaches into them. Rust builds
keep using the project's target/ (CARGO_TARGET_DIR), caches are skipped. A project too large to copy quickly
(> MAX_FILES files or > MAX_BYTES) simply gets no shadow: callers fall back to their old behaviour.
"""
from __future__ import annotations

import os
import shutil
import stat
import sys
import time
from pathlib import Path

from ...memory.store import data_dir

MAX_FILES = 6000
MAX_BYTES = 150 * 1024 * 1024
LINKED = ("node_modules", ".venv", "venv")
SKIPPED = {".git", ".hg", ".svn", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".nox",
           ".next", ".nuxt", ".turbo", ".parcel-cache", ".gradle", ".idea", ".vs", "target", "coverage", ".cache"}
STALE_SECONDS = 3600


class ShadowError(Exception):
    """The project cannot be copied (too big, disk error): callers skip what needed the shadow."""


def _base() -> Path:
    return data_dir() / "code-agent" / "shadow"


def _is_link(path: Path) -> bool:
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    return bool(getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _unlink(path: Path) -> bool:
    """Remove a link/junction itself, never what it points to."""
    try:
        if sys.platform == "win32" and path.is_dir():
            os.rmdir(path)            # a junction: removes the link only
        else:
            os.unlink(path)
        return True
    except OSError:
        return False


def _link_dir(target: Path, link: Path) -> bool:
    try:
        if sys.platform == "win32":
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
        else:
            os.symlink(target, link, target_is_directory=True)
        return True
    except (OSError, ImportError, AttributeError):
        return False


def remove_tree(path: Path) -> bool:
    """Delete a shadow: links at its top level are unlinked first; a link that will not go stops the delete."""
    path = Path(path)
    if not path.exists():
        return True
    try:
        path.resolve().relative_to(_base().resolve())
    except (ValueError, OSError):
        return False                       # only ever delete inside the shadow folder
    for child in path.iterdir():
        if _is_link(child) and not _unlink(child):
            return False
    for child in path.rglob("*"):          # a link deeper down (copied from the project): never follow it
        if _is_link(child) and not _unlink(child):
            return False
    shutil.rmtree(path, ignore_errors=True)
    return not path.exists()


def clean_stale() -> None:
    base = _base()
    if not base.is_dir():
        return
    now = time.time()
    for child in base.iterdir():
        try:
            if child.is_dir() and now - child.stat().st_mtime > STALE_SECONDS:
                remove_tree(child)
        except OSError:
            continue


def _walk(root: Path):
    """Files to copy (relative), and the heavy folders to link instead."""
    for current, dirs, files in os.walk(root):
        here = Path(current)
        keep = []
        for name in dirs:
            full = here / name
            if name in SKIPPED or _is_link(full):
                continue
            if name in LINKED:
                if here == root:
                    yield "link", full.relative_to(root)
                continue                     # nested node_modules: not needed, not copied
            if name.endswith(".egg-info") or (name in {"bin", "obj"} and any(root.glob("*.csproj"))):
                continue
            keep.append(name)
        dirs[:] = keep
        for name in files:
            yield "file", (here / name).relative_to(root)


def inside(path: Path) -> bool:
    """`path` is (in) one of the copies."""
    try:
        Path(path).resolve().relative_to(_base().resolve())
        return True
    except (ValueError, OSError):
        return False


class Shadow:
    """`with Shadow(root) as sh: sh.write("a.py", text); sh.root`  — run commands with cwd=sh.root, env=sh.env().
    `link=False`: without node_modules/.venv, for a container that has its own."""

    def __init__(self, root: Path, link: bool = True):
        self.source = Path(root).resolve()
        self.link = link
        self.root: Path = Path()
        self.links: list[Path] = []

    def __enter__(self) -> "Shadow":
        clean_stale()
        files, links, size = [], [], 0
        for kind, rel in _walk(self.source):
            if kind == "link":
                links.append(rel)
                continue
            try:
                size += (self.source / rel).stat().st_size
            except OSError:
                continue
            files.append(rel)
            if len(files) > MAX_FILES or size > MAX_BYTES:
                raise ShadowError(f"dự án quá lớn để chép tạm (> {MAX_FILES} file hoặc > {MAX_BYTES // 2**20} MB)")
        stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{os.getpid()}-{time.monotonic_ns() % 100000}"
        self.root = _base() / stamp / self.source.name
        try:
            self.root.mkdir(parents=True)
            for rel in files:
                target = self.root / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(self.source / rel, target)
            for rel in links if self.link else []:
                link = self.root / rel
                if _link_dir(self.source / rel, link):
                    self.links.append(link)
        except OSError as exc:
            self.close()
            raise ShadowError(f"không chép được dự án: {exc}") from None
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        if self.root and self.root != Path():
            for link in self.links:
                _unlink(link)
            remove_tree(self.root.parent)

    def path(self, rel: str) -> Path:
        target = (self.root / rel).resolve()
        target.relative_to(self.root.resolve())          # ValueError outside the copy
        return target

    def write(self, rel: str, text: str) -> None:
        target = self.path(rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="")

    def read(self, rel: str) -> str:
        return self.path(rel).read_text(encoding="utf-8", errors="replace")

    def apply(self, changes: list[dict]) -> None:
        """Changes as built by tools.build_changes (new_text + newline)."""
        for change in changes:
            text = ("\ufeff" if change.get("bom") else "") + change["new_text"]
            if change.get("newline") == "\r\n":
                text = text.replace("\r\n", "\n").replace("\n", "\r\n")
            self.write(change["path"], text)

    def env(self, base: dict[str, str]) -> dict[str, str]:
        """Environment for commands run in the copy: its own code first on sys.path (also over an editable install
        of the original), Rust's build cache shared with the project."""
        env = dict(base)
        extra = [str(self.root), *([str(self.root / "src")] if (self.root / "src").is_dir() else [])]
        if env.get("PYTHONPATH"):
            extra.append(env["PYTHONPATH"])
        env["PYTHONPATH"] = os.pathsep.join(extra)
        if (self.source / "Cargo.toml").is_file():
            env["CARGO_TARGET_DIR"] = str(self.source / "target")
        return env

    def clean_output(self, text: str) -> str:
        """Paths in the output point at the user's project, not at the temporary copy."""
        for form in {str(self.root), self.root.as_posix()}:
            text = text.replace(form + os.sep, "").replace(form + "/", "").replace(form, ".")
        return text
