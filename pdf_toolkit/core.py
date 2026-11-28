"""Core PDF operations: info, extract text, OCR, to-images, split, merge.

Thin, hardened wrappers around poppler-utils (pdfinfo, pdftotext, pdftoppm),
qpdf and ocrmypdf. Every request gets its own isolated directory under
DATA_ROOT (env PDF_TOOLKIT_DATA, default ./data); storage names are always
generated here, never taken from the client. No web dependency.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

DATA_ROOT = Path(os.environ.get("PDF_TOOLKIT_DATA", "./data")).resolve()
REQUESTS_DIR = DATA_ROOT / "requests"

MAX_BYTES = 64 * 1024 * 1024   # 64 MiB per uploaded file
MAX_PAGES = 300                # refuse OCR/rasterize beyond this — decompression-bomb guard
MAX_DPI = 300                  # pdftoppm at high dpi on a huge page count is a memory-exhaustion vector
MAX_MERGE_FILES = 20
REQUEST_TTL_SECONDS = 2 * 60 * 60   # 2 hours — files older than this are swept


class PdfGigError(Exception):
    """A caller-facing, safe-to-display error (bad input, not a crash)."""


def _which(name: str) -> Optional[str]:
    return shutil.which(name)


def _run(cmd: Sequence[str], timeout: int) -> Tuple[int, str, str]:
    try:
        r = subprocess.run(list(cmd), capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()
    except subprocess.TimeoutExpired:
        return 124, "", f"timed out after {timeout}s"
    except FileNotFoundError as e:
        return 127, "", str(e)


def new_request_dir() -> Path:
    DATA_ROOT.mkdir(parents=True, exist_ok=True)
    REQUESTS_DIR.mkdir(parents=True, exist_ok=True)
    req_id = uuid.uuid4().hex
    d = REQUESTS_DIR / req_id
    (d / "in").mkdir(parents=True)
    (d / "out").mkdir(parents=True)
    return d


def request_id_of(req_dir: Path) -> str:
    return req_dir.name


def _safe_name(name: str, default: str = "file.pdf") -> str:
    """Never trust the client-supplied filename for anything except a display
    label and an extension hint — storage names are always our own."""
    stem = re.sub(r"[^\w\-]+", "_", Path(name or default).stem)[:60] or "file"
    return stem


def save_upload(req_dir: Path, original_name: str, data: bytes) -> Path:
    if len(data) == 0:
        raise PdfGigError("Uploaded file is empty.")
    if len(data) > MAX_BYTES:
        raise PdfGigError(
            f"File is {len(data) / 1e6:.1f} MB — the limit is {MAX_BYTES / 1e6:.0f} MB."
        )
    if not data.startswith(b"%PDF-"):
        raise PdfGigError("That doesn't look like a PDF (missing %PDF- header).")
    # Unique per request: two merge uploads both named e.g. "scan.pdf" used to
    # land on the same path, the second overwriting the first — the merge then
    # silently contained one document twice.
    stem = _safe_name(original_name)
    dest = req_dir / "in" / f"{stem}.pdf"
    n = 2
    while dest.exists():
        dest = req_dir / "in" / f"{stem}_{n}.pdf"
        n += 1
    dest.write_bytes(data)
    return dest


def _page_count(path: Path) -> int:
    if not _which("pdfinfo"):
        raise PdfGigError("Server misconfigured: pdfinfo not installed.")
    _rc, out, _err = _run(["pdfinfo", str(path)], timeout=30)
    if _rc != 0:
        raise PdfGigError("That file isn't a valid or readable PDF.")
    for line in out.splitlines():
        if line.lower().startswith("pages:"):
            try:
                return int(line.split(":", 1)[1].strip())
            except ValueError:
                pass
    raise PdfGigError("Could not read page count from this PDF.")


def validate(path: Path, max_pages: int = MAX_PAGES) -> int:
    """Raises PdfGigError on anything unsafe/invalid. Returns page count."""
    pages = _page_count(path)
    if pages <= 0:
        raise PdfGigError("PDF reports zero pages.")
    if pages > max_pages:
        raise PdfGigError(f"PDF has {pages} pages — the limit is {max_pages}.")
    return pages


@dataclass
class OpResult:
    message: str
    output_files: List[Path]


def op_info(req_dir: Path, path: Path) -> OpResult:
    validate(path)
    _rc, out, _err = _run(["pdfinfo", str(path)], timeout=30)
    if _rc != 0:
        raise PdfGigError("pdfinfo failed on this file.")
    return OpResult(out, [])


def op_extract(req_dir: Path, path: Path, max_chars: int = 20000) -> OpResult:
    validate(path)
    if not _which("pdftotext"):
        raise PdfGigError("Server misconfigured: pdftotext not installed.")
    _rc, out, _err = _run(["pdftotext", "-layout", str(path), "-"], timeout=60)
    if _rc != 0:
        raise PdfGigError("Text extraction failed on this file.")
    text = out or ""
    clipped = text[:max_chars]
    out_path = req_dir / "out" / "extracted.txt"
    out_path.write_text(clipped, encoding="utf-8")
    note = f" (truncated to {max_chars} chars)" if len(text) > max_chars else ""
    return OpResult(f"Extracted {len(clipped)} chars{note}.", [out_path])


def _ocr_timeout(pages: int) -> int:
    # Generous on purpose: the page cap (100) is the real guard, not the clock.
    return min(1800, 180 + pages * 15)


def op_ocr(req_dir: Path, path: Path) -> OpResult:
    pages = validate(path, max_pages=100)  # OCR is the most CPU-expensive op — tighter cap
    if not _which("ocrmypdf"):
        raise PdfGigError("Server misconfigured: ocrmypdf not installed.")
    out_path = req_dir / "out" / "ocr.pdf"
    _rc, _, _err = _run(
        ["ocrmypdf", "--skip-text", "--optimize", "1", str(path), str(out_path)],
        timeout=_ocr_timeout(pages),
    )
    if not out_path.exists():
        _rc, _, _err = _run(
            ["ocrmypdf", "--force-ocr", "--optimize", "1", str(path), str(out_path)],
            timeout=_ocr_timeout(pages),
        )
    if not out_path.exists():
        raise PdfGigError("OCR failed on this file.")
    return OpResult(f"OCR complete ({pages} pages).", [out_path])


def op_to_images(req_dir: Path, path: Path, dpi: int = 120) -> OpResult:
    pages = validate(path, max_pages=100)
    dpi = max(30, min(int(dpi), MAX_DPI))
    if not _which("pdftoppm"):
        raise PdfGigError("Server misconfigured: pdftoppm not installed.")
    prefix = req_dir / "out" / "page"
    _rc, _, _err = _run(["pdftoppm", "-png", "-r", str(dpi), str(path), str(prefix)], timeout=180)
    imgs = sorted((req_dir / "out").glob("page*.png"))
    if not imgs:
        raise PdfGigError("Rendering pages to images failed.")
    return OpResult(f"Rendered {len(imgs)} page(s) at {dpi} DPI.", imgs)


def op_split(req_dir: Path, path: Path, pages_spec: str) -> OpResult:
    validate(path)
    if not _which("qpdf"):
        raise PdfGigError("Server misconfigured: qpdf not installed.")
    if not re.fullmatch(r"[0-9,\-]+", pages_spec or ""):
        raise PdfGigError("Page range must look like '1-3' or '1,3,5'.")
    out_path = req_dir / "out" / "split.pdf"
    _rc, _, _err = _run(["qpdf", str(path), "--pages", ".", pages_spec, "--", str(out_path)], timeout=60)
    if _rc != 0 or not out_path.exists():
        raise PdfGigError(f"Split failed — check the page range ({pages_spec}).")
    return OpResult(f"Split pages {pages_spec}.", [out_path])


def op_merge(req_dir: Path, paths: List[Path]) -> OpResult:
    if len(paths) < 2:
        raise PdfGigError("Merge needs at least two PDFs.")
    if len(paths) > MAX_MERGE_FILES:
        raise PdfGigError(f"Merge is capped at {MAX_MERGE_FILES} files.")
    total_pages = 0
    for p in paths:
        total_pages += validate(p)
    if total_pages > MAX_PAGES:
        raise PdfGigError(f"Combined page count {total_pages} exceeds the {MAX_PAGES}-page limit.")
    if not _which("qpdf"):
        raise PdfGigError("Server misconfigured: qpdf not installed.")
    out_path = req_dir / "out" / "merged.pdf"
    cmd = ["qpdf", "--empty", "--pages"] + [str(p) for p in paths] + ["--", str(out_path)]
    _rc, _, _err = _run(cmd, timeout=120)
    if _rc != 0 or not out_path.exists():
        raise PdfGigError("Merge failed.")
    return OpResult(f"Merged {len(paths)} PDFs.", [out_path])


def sweep_expired(ttl_seconds: int = REQUEST_TTL_SECONDS) -> int:
    """Delete request directories older than ttl_seconds. Returns count removed."""
    if not REQUESTS_DIR.exists():
        return 0
    now = time.time()
    removed = 0
    for d in REQUESTS_DIR.iterdir():
        try:
            if d.is_dir() and (now - d.stat().st_mtime) > ttl_seconds:
                shutil.rmtree(d, ignore_errors=True)
                removed += 1
        except OSError:
            continue
    return removed
