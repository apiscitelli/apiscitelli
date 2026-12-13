"""Read transcripts and agendas from .txt, .docx and .pdf files."""

from __future__ import annotations

import re
from pathlib import Path

SUPPORTED_EXTENSIONS = (".txt", ".md", ".docx", ".pdf")


class ReadError(Exception):
    pass


def read_document(path: str | Path) -> str:
    """Return the plain text of a .txt, .md, .docx or .pdf file."""
    path = Path(path)
    if not path.exists():
        raise ReadError(f"File not found: {path}")
    ext = path.suffix.lower()
    if ext in (".txt", ".md"):
        text = _read_text(path)
    elif ext == ".docx":
        text = _read_docx(path)
    elif ext == ".pdf":
        text = _read_pdf(path)
    else:
        raise ReadError(
            f"Unsupported file type '{ext}'. Use one of: {', '.join(SUPPORTED_EXTENSIONS)}"
        )
    text = _tidy(text)
    if not text.strip():
        raise ReadError(
            f"No text could be read from {path.name}. "
            "(If it is a scanned PDF, it needs to be converted to text first.)"
        )
    return text


def _read_text(path: Path) -> str:
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return path.read_text(encoding=encoding)
        except UnicodeDecodeError:
            continue
    raise ReadError(f"Could not decode {path.name}")


def _read_docx(path: Path) -> str:
    try:
        import docx  # python-docx
    except ImportError as exc:  # pragma: no cover
        raise ReadError("python-docx is not installed. Run: pip install -r requirements.txt") from exc
    document = docx.Document(str(path))
    lines: list[str] = []
    for para in document.paragraphs:
        text = para.text.strip()
        if not text:
            continue
        # Keep Word's automatic list numbering visible as a hint for agendas.
        style = (para.style.name or "").lower() if para.style is not None else ""
        if "list" in style and not re.match(r"^\s*[\dA-Za-z]{1,3}[.)]", text):
            text = "- " + text
        lines.append(text)
    for table in document.tables:
        for row in table.rows:
            cells = []
            for cell in row.cells:
                value = cell.text.strip()
                if value and value not in cells:
                    cells.append(value)
            if cells:
                lines.append(" | ".join(cells))
    return "\n".join(lines)


def _read_pdf(path: Path) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover
        raise ReadError("pypdf is not installed. Run: pip install -r requirements.txt") from exc
    reader = PdfReader(str(path))
    pages = [(page.extract_text() or "") for page in reader.pages]
    return "\n".join(pages)


def _tidy(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace(" ", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")]
    out: list[str] = []
    blank = False
    for line in lines:
        if not line:
            if not blank and out:
                out.append("")
            blank = True
        else:
            out.append(line)
            blank = False
    return "\n".join(out).strip()
