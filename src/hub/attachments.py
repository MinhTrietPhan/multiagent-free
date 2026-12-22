"""Files that go with a message: names of uploads, pictures named in an answer."""
from __future__ import annotations

import re
from pathlib import Path

_ATTACHMENT = re.compile(r"^(?:Ảnh chụp|Biểu đồ): (.+\.(?:png|svg|jpe?g))\s*$", re.MULTILINE)


def safe_upload_name(name: str) -> str:
    base = Path(name or "document").name
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", base).strip(" .") or "document"
    return cleaned[-120:]


def attachments_in(text: str) -> list[Path]:
    """Screenshots (/browse) and charts (/data) named in a reply, sent as files after the text.
    Only files the hub itself wrote under its data dir are sent: a path anywhere else is ignored."""
    from .memory.store import data_dir
    base = data_dir().resolve()
    found = []
    for raw in _ATTACHMENT.findall(text or ""):
        path = Path(raw.strip()).resolve()
        if path.is_file() and path.is_relative_to(base) and path.parent.name in {"browser", "charts", "game"}:
            found.append(path)
    return list(dict.fromkeys(found))[:4]
