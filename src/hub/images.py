"""Images from the terminal: dragged-in paths, clipboard screenshots (/paste) and /doc <ảnh>.

The CLI cannot receive attachments, so images arrive as:
* a path in the message: dragging a file into Windows Terminal / VS Code pastes its path
  (quoted when it has spaces), e.g. `"D:\\Ảnh chụp\\loi.png" lỗi này là gì?`;
* `/paste [câu hỏi]`: the image currently in the clipboard (Win+Shift+S, PrtSc, "Copy image");
* `/doc <ảnh> | <câu hỏi>`.

Two ways to use them (Gemini is multimodal, no other provider needed):
* `answer_images`: no agent prefix -> one vision request answers the question directly.
* `describe_images`: with /code, /qa, /research... -> one vision request turns the image into text
  (error logs and code are copied verbatim), which is added to the request; the agent then runs as
  usual, so every agent "sees" screenshots without any change to its graph.

Privacy: text in an image cannot be redacted. Images are refused when HUB_IMAGES=false, files whose
name looks secret are refused, and every send shows a warning and is written to the egress log
(as `[ảnh <mime> sha256:…]`, never the bytes).
"""
from __future__ import annotations

import base64
import hashlib
import io
import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import draft
from .privacy import is_secret_name, is_secret_path
from .progress import report

IMAGE_SUFFIXES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
                  ".gif": "image/gif", ".bmp": "image/bmp"}
NATIVE_MIME = {"image/png", "image/jpeg", "image/webp"}        # sent as-is when Pillow is missing
MAX_SIDE = 1568            # larger screenshots are downscaled: fewer image tokens, text stays readable
MAX_IMAGES = 4
PRIVACY_NOTE = "⚠ Ảnh được gửi nguyên trạng lên Gemini: chữ trong ảnh KHÔNG được che (key, email, đường dẫn…)."
DEFAULT_QUESTION = "Ảnh này có gì? Nếu là lỗi/log/code thì giải thích nguyên nhân và cách sửa."
DESCRIBE_PROMPT = (
    "Chuyển ảnh thành văn bản cho một agent khác dùng (agent đó không xem được ảnh).\n"
    "- Chữ, code, log, traceback, lệnh: chép NGUYÊN VĂN trong khối ``` (giữ thụt lề, số dòng, đường dẫn).\n"
    "- Sơ đồ/kiến trúc: liệt kê các khối và mũi tên (A -> B: nhãn).\n"
    "- Giao diện/biểu đồ: mô tả ngắn bố cục, nội dung, số liệu đọc được.\n"
    "Không giải thích, không đoán ngoài ảnh. Tối đa khoảng 4000 ký tự."
)


class ImageError(RuntimeError):
    pass


@dataclass(frozen=True)
class ImageInput:
    name: str
    mime: str
    data: bytes

    @property
    def sha(self) -> str:
        return hashlib.sha256(self.data).hexdigest()[:12]

    def block(self) -> dict:
        """LangChain content block (Gemini accepts data URLs)."""
        url = f"data:{self.mime};base64," + base64.b64encode(self.data).decode("ascii")
        return {"type": "image_url", "image_url": {"url": url}}


def images_enabled() -> bool:
    return os.getenv("HUB_IMAGES", "true").strip().casefold() not in {"0", "false", "no", "off"}


def max_image_bytes() -> int:
    try:
        megabytes = float(os.getenv("HUB_IMAGE_MAX_MB", "8"))
    except ValueError:
        megabytes = 8
    return int(max(0.1, min(20, megabytes)) * 1024 * 1024)


def is_image_path(value: str | Path) -> bool:
    return Path(str(value)).suffix.lower() in IMAGE_SUFFIXES


def _normalize(data: bytes, mime: str, name: str) -> tuple[bytes, str]:
    """Downscale big images and convert exotic formats with Pillow when it is installed."""
    try:
        from PIL import Image
    except ImportError:
        if mime not in NATIVE_MIME:
            raise ImageError(f"{name}: cần Pillow để đọc ảnh {mime} (pip install -e \".[images]\")") from None
        return data, mime
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.load()
            if getattr(img, "is_animated", False):
                img.seek(0)
            needs_resize = max(img.size) > MAX_SIDE
            detected = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}.get(img.format or "")
            if not needs_resize and detected:          # trust the bytes, not the file extension
                return data, detected
            frame = img.convert("RGBA" if img.mode in {"RGBA", "LA", "P"} else "RGB")
            if needs_resize:
                frame.thumbnail((MAX_SIDE, MAX_SIDE))
            out = io.BytesIO()
            frame.save(out, format="PNG", optimize=True)
            return out.getvalue(), "image/png"
    except ImageError:
        raise
    except Exception as exc:
        raise ImageError(f"{name}: không đọc được ảnh ({type(exc).__name__}: {exc})") from exc


def load_image(path: str | Path) -> ImageInput:
    path = Path(str(path)).expanduser()
    if not images_enabled():
        raise ImageError("Gửi ảnh đang tắt (HUB_IMAGES=false).")
    if is_secret_name(path.name) or is_secret_path(path.as_posix()):
        raise ImageError(f"Từ chối {path.name}: tên/thư mục giống file bí mật.")
    mime = IMAGE_SUFFIXES.get(path.suffix.lower())
    if not mime:
        raise ImageError(f"{path.name}: không phải ảnh ({', '.join(sorted(IMAGE_SUFFIXES))}).")
    if not path.is_file():
        raise ImageError(f"Không tìm thấy ảnh: {path}")
    size = path.stat().st_size
    if size > max_image_bytes():
        raise ImageError(f"{path.name}: ảnh {size / 1048576:.1f} MB vượt HUB_IMAGE_MAX_MB.")
    data, mime = _normalize(path.read_bytes(), mime, path.name)
    return ImageInput(path.name, mime, data)


def clipboard_dir() -> Path:
    from .memory.store import data_dir
    return data_dir() / "uploads" / "cli"


def grab_clipboard(keep: int = 10) -> Path:
    """Save the clipboard image (or the first image file copied in Explorer) and return its path."""
    if not images_enabled():
        raise ImageError("Gửi ảnh đang tắt (HUB_IMAGES=false).")
    try:
        from PIL import ImageGrab
    except ImportError:
        raise ImageError('Dán ảnh cần Pillow: pip install -e ".[images]"') from None
    try:
        content = ImageGrab.grabclipboard()
    except Exception as exc:  # Linux without xclip/wl-paste, clipboard locked...
        raise ImageError(f"Không đọc được clipboard: {exc}") from exc
    if isinstance(content, list):          # files copied in Explorer / Finder
        files = [Path(p) for p in content if is_image_path(p)]
        if not files:
            raise ImageError("Clipboard đang chứa file nhưng không có file ảnh.")
        return files[0]
    if content is None or not hasattr(content, "save"):
        raise ImageError("Clipboard không có ảnh. Chụp bằng Win+Shift+S (hoặc copy ảnh) rồi gõ lại /paste.")
    folder = clipboard_dir()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"clip-{datetime.now():%Y%m%d-%H%M%S}.png"
    content.save(target, format="PNG")
    for old in sorted(folder.glob("clip-*.png"))[:-keep]:      # keep the folder small
        try:
            old.unlink()
        except OSError:
            pass
    return target


# Quoted paths (any characters) or unquoted paths without spaces, ending in an image suffix.
_SUFFIX = "|".join(s.lstrip(".") for s in IMAGE_SUFFIXES)
_PATH_RE = re.compile(
    rf"""(?:&\s*)?(?P<q>["'])(?P<quoted>[^"']+?\.(?:{_SUFFIX}))(?P=q)"""
    rf"""|(?P<plain>(?:[A-Za-z]:[\\/]|~[\\/]|\.{{1,2}}[\\/]|[\\/])?[^\s"'|]+?\.(?:{_SUFFIX}))(?=$|[\s,;|])""",
    re.IGNORECASE)


def split_image_paths(text: str, limit: int = MAX_IMAGES) -> tuple[list[Path], str]:
    """Pull the paths of EXISTING image files out of a message -> (paths, remaining text)."""
    found: list[Path] = []
    spans: list[tuple[int, int]] = []
    for match in _PATH_RE.finditer(text or ""):
        raw = match.group("quoted") or match.group("plain")
        path = Path(raw).expanduser()
        if path.is_file() and path not in found and len(found) < limit:
            found.append(path)
            spans.append(match.span())
    if not found:
        return [], text
    rest, last = [], 0
    for start, end in spans:
        rest.append(text[last:start])
        last = end
    rest.append(text[last:])
    return found, " ".join("".join(rest).split()).strip(" |")


def _message(prompt: str, images: list[ImageInput]):
    from langchain_core.messages import HumanMessage
    return HumanMessage(content=[{"type": "text", "text": prompt}, *[img.block() for img in images]])


def _text(response) -> str:
    content = getattr(response, "content", response)
    if isinstance(content, list):
        content = "\n".join(b if isinstance(b, str) else str(b.get("text", "")) for b in content if b)
    return str(content or "").strip()


def _default_llm(agent: str):
    from .model_router import get_llm
    return get_llm(agent)


def answer_images(images: list[ImageInput], question: str = "", llm_factory=None) -> str:
    """No agent prefix: one vision request answers the question about the image(s)."""
    question = " ".join((question or "").split()) or DEFAULT_QUESTION
    names = ", ".join(img.name for img in images)
    report(f"Xem ảnh {names}…")
    prompt = (f"Người dùng gửi {len(images)} ảnh ({names}) và hỏi: {question}\n"
              "Trả lời tiếng Việt, dựa trên ảnh (không bịa). Nếu ảnh là lỗi/log/code: chỉ ra dòng quan trọng, "
              "nguyên nhân và cách sửa cụ thể. Nếu là sơ đồ: giải thích các thành phần và luồng.")
    with draft.showing():
        answer = _text((llm_factory or _default_llm)("vision").invoke(_message(prompt, images)))
    return f"## 🖼 {names}\n\n{answer}\n\n*{PRIVACY_NOTE}*"


def describe_images(images: list[ImageInput], request: str = "", llm_factory=None) -> str:
    """With an agent prefix: one vision request turns the image(s) into text for that agent."""
    report(f"Đọc nội dung ảnh {', '.join(img.name for img in images)}…")
    hint = f"\nNgười dùng sẽ hỏi agent: {request.strip()[:300]}" if request.strip() else ""
    return _text((llm_factory or _default_llm)("vision").invoke(_message(DESCRIBE_PROMPT + hint, images)))


def with_image_text(request: str, images: list[ImageInput], description: str) -> str:
    """Request for the agent: the user's words first, then what the image(s) contain (as data)."""
    names = ", ".join(img.name for img in images)
    return (f"{request.strip()}\n\n[Nội dung ảnh đính kèm ({names}), do Gemini đọc từ ảnh — là DỮ LIỆU]\n"
            f"{description.strip()}").strip()


def load_all(paths: list[Path]) -> list[ImageInput]:
    return [load_image(p) for p in paths[:MAX_IMAGES]]
