"""Ask about a document (PDF, DOCX, text/code files): Python extracts and trims, Gemini answers once.

Only the passages that matter are sent: the beginning of the document plus the paragraphs that
share the most words with the question, in their original order, within ``HUB_DOC_CHARS``.
Everything still goes through the gateway, so keys/emails/phone numbers inside the document are
redacted before they leave the machine. Files whose *name* looks secret (``.env``, ``id_rsa``,
``credentials.json``...) are refused outright.
"""
from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path

from . import draft
from .model_router import get_llm
from .privacy import is_secret_name, is_secret_path
from .progress import report

DEFAULT_DOC_CHARS = 12000
DEFAULT_QUESTION = "Tóm tắt tài liệu này: ý chính, số liệu quan trọng, việc cần làm hoặc kết luận."
TEXT_SUFFIXES = {".txt", ".md", ".markdown", ".rst", ".csv", ".tsv", ".json", ".yaml", ".yml", ".toml", ".ini",
                 ".cfg", ".log", ".xml", ".html", ".htm", ".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".kt", ".go",
                 ".rs", ".c", ".h", ".cpp", ".hpp", ".cs", ".rb", ".php", ".sql", ".sh", ".ps1", ".bat", ".r", ".ipynb"}
SUPPORTED = TEXT_SUFFIXES | {".pdf", ".docx"}


class DocumentError(RuntimeError):
    pass


def doc_chars() -> int:
    try:
        return max(2000, min(60000, int(os.getenv("HUB_DOC_CHARS", str(DEFAULT_DOC_CHARS)))))
    except ValueError:
        return DEFAULT_DOC_CHARS


def max_upload_bytes() -> int:
    try:
        megabytes = float(os.getenv("HUB_DOC_MAX_MB", "10"))
    except ValueError:
        megabytes = 10
    return int(max(0.1, min(20, megabytes)) * 1024 * 1024)       # Telegram bots cannot download > 20 MB


def check_name(name: str) -> None:
    base = Path(name or "").name
    if not base:
        raise DocumentError("Thiếu tên file.")
    if is_secret_name(base):
        raise DocumentError(f"Từ chối đọc {base}: tên file giống file bí mật (.env, khoá, credentials). "
                            "Nội dung loại file này không bao giờ được gửi lên Gemini.")
    if Path(base).suffix.lower() not in SUPPORTED:
        raise DocumentError(f"Chưa hỗ trợ loại file {Path(base).suffix or '(không đuôi)'}. "
                            "Hỗ trợ: PDF, DOCX và file văn bản/code (txt, md, csv, json, py, ...).")


def _pdf_text(path: Path) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise DocumentError('Cần thư viện đọc PDF: pip install -e ".[docs]"') from exc
    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            raise DocumentError("PDF có mật khẩu: không đọc được.")
        pages = [(page.extract_text() or "").strip() for page in reader.pages]
    except DocumentError:
        raise
    except Exception as exc:
        raise DocumentError(f"Không đọc được PDF: {type(exc).__name__}: {exc}") from exc
    text = "\n\n".join(f"[Trang {i}]\n{page}" for i, page in enumerate(pages, 1) if page)
    if not text.strip():
        raise DocumentError("PDF không có lớp chữ (có thể là ảnh scan): cần OCR, hiện chưa hỗ trợ.")
    return text


def _docx_text(path: Path) -> str:
    try:
        import docx
    except ImportError as exc:
        raise DocumentError('Cần thư viện đọc DOCX: pip install -e ".[docs]"') from exc
    try:
        document = docx.Document(str(path))
    except Exception as exc:
        raise DocumentError(f"Không đọc được DOCX: {type(exc).__name__}: {exc}") from exc
    parts = [p.text.strip() for p in document.paragraphs if p.text.strip()]
    for table in document.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells]
            if any(cells):
                parts.append(" | ".join(cells))
    return "\n\n".join(parts)


def extract_text(path: str | Path) -> str:
    path = Path(path).expanduser()
    check_name(path.name)
    if is_secret_path(path.as_posix()):
        raise DocumentError(f"Từ chối đọc {path.name}: file nằm trong thư mục bí mật (.ssh, .aws, .gnupg, .kube).")
    if not path.is_file():
        raise DocumentError(f"Không tìm thấy file: {path}")
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        text = _pdf_text(path)
    elif suffix == ".docx":
        text = _docx_text(path)
    else:
        data = path.read_bytes()
        if b"\x00" in data[:4096]:
            raise DocumentError("File có vẻ là nhị phân, không phải văn bản.")
        text = data.decode("utf-8", "replace")
    text = text.replace("\r\n", "\n").strip()
    if not text:
        raise DocumentError("File không có nội dung chữ.")
    return text


def _words(text: str) -> set[str]:
    plain = "".join(ch for ch in unicodedata.normalize("NFD", text) if unicodedata.category(ch) != "Mn").casefold()
    return {w for w in re.findall(r"\w+", plain) if len(w) >= 3}


def select_passages(text: str, question: str, budget: int | None = None) -> str:
    """Beginning of the document + the paragraphs closest to the question, in document order."""
    budget = budget or doc_chars()
    if len(text) <= budget:
        return text
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    chunks: list[str] = []
    for paragraph in paragraphs:          # very long paragraphs (PDF pages without blank lines) are split
        while len(paragraph) > 1500:
            cut = paragraph.rfind(". ", 0, 1500)
            cut = cut + 1 if cut > 500 else 1500
            chunks.append(paragraph[:cut].strip())
            paragraph = paragraph[cut:].strip()
        if paragraph:
            chunks.append(paragraph)
    terms = _words(question)
    chosen: set[int] = set()
    used = 0
    for index, chunk in enumerate(chunks):        # the opening usually says what the document is
        if used + len(chunk) > budget * 0.25 and chosen:
            break
        chosen.add(index)
        used += len(chunk) + 2
    ranked = sorted((i for i in range(len(chunks)) if i not in chosen),
                    key=lambda i: (-len(terms & _words(chunks[i])), i))
    for index in ranked:
        size = len(chunks[index]) + 2
        if used + size > budget:
            continue
        chosen.add(index)
        used += size
    out: list[str] = []
    previous = -1
    for index in sorted(chosen):
        if previous >= 0 and index != previous + 1:
            out.append("[…]")
        out.append(chunks[index])
        previous = index
    return "\n\n".join(out)


def build_doc_prompt(name: str, question: str, passages: str, total_chars: int, shown_chars: int) -> str:
    partial = (f"(Tài liệu dài {total_chars:,} ký tự; dưới đây là {shown_chars:,} ký tự liên quan nhất, "
               "[…] là phần bị lược.)\n" if shown_chars < total_chars else "")
    return (
        f"Người dùng gửi tài liệu \"{Path(name).name}\" và hỏi: {question}\n{partial}\n"
        "<document>\n" + passages + "\n</document>\n\n"
        "Trả lời tiếng Việt, chỉ dựa trên tài liệu (không bịa). Trả lời thẳng câu hỏi trước, sau đó các ý "
        "chính dạng gạch đầu dòng; giữ số liệu, tên riêng, ngày tháng; ghi số trang [Trang n] nếu có. "
        "Nếu tài liệu không có thông tin được hỏi, nói rõ điều đó."
    )


def answer_document(name: str, text: str, question: str = "", llm_factory=get_llm) -> str:
    question = " ".join((question or "").split()) or DEFAULT_QUESTION
    passages = select_passages(text, question)
    report(f"Đọc {Path(name).name} ({len(text):,} ký tự)…")
    with draft.showing():
        response = llm_factory("docs").invoke(build_doc_prompt(name, question, passages, len(text), len(passages)))
    content = getattr(response, "content", response)
    if isinstance(content, list):
        content = "\n".join(b if isinstance(b, str) else b.get("text", "") for b in content)
    note = "" if len(passages) >= len(text) else f" · đã gửi {len(passages):,}/{len(text):,} ký tự liên quan"
    return f"## 📄 {Path(name).name}\n*{len(text):,} ký tự{note}*\n\n{str(content).strip()}"


def ask_file(path: str | Path, question: str = "", llm_factory=get_llm) -> str:
    """CLI helper: one local file + one question → answer (errors are returned as text). Images go to vision, videos to hub.video."""
    from .images import ImageError, answer_images, is_image_path, load_image
    from .video import VideoError, is_video_path, watch_file
    if is_video_path(path):
        try:
            return watch_file(path, question, llm_factory=llm_factory)
        except VideoError as exc:
            return f"🎬 {exc}"
        except Exception as exc:
            return f"Xem video thất bại: {type(exc).__name__}: {exc}"
    if is_image_path(path):
        try:
            return answer_images([load_image(path)], question, llm_factory)
        except ImageError as exc:
            return f"Không đọc được ảnh: {exc}"
        except Exception as exc:
            return f"Hỏi ảnh thất bại: {type(exc).__name__}: {exc}"
    try:
        text = extract_text(path)
        return answer_document(Path(path).name, text, question, llm_factory)
    except DocumentError as exc:
        return f"Không đọc được tài liệu: {exc}"
    except Exception as exc:
        return f"Hỏi tài liệu thất bại: {type(exc).__name__}: {exc}"
