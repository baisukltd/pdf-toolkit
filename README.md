# pdf-toolkit

A small self-hosted PDF web tool. Upload a PDF in the browser and get back:

- **Info** — page count and metadata (`pdfinfo`)
- **Extract text** — layout-preserving text (`pdftotext`)
- **OCR** — make a scanned PDF searchable (`ocrmypdf`)
- **Pages to images** — PNG per page, DPI 30-300 (`pdftoppm`)
- **Split** — keep a page range such as `1-3` or `1,3,5` (`qpdf`)
- **Merge** — combine 2-20 PDFs (`qpdf`)

Safety limits: 64 MB per file, 300 pages (100 for OCR / images), strict page-range
validation, per-request isolated directories, uploads checked for the `%PDF-` header,
a per-IP rate limit (20 requests/hour), and automatic deletion of files after 2 hours.

## Install

System tools (Debian/Ubuntu):

    sudo apt install poppler-utils qpdf ocrmypdf

Python (3.10+):

    python3 -m venv venv && . venv/bin/activate
    pip install -r requirements.txt

## Run

    python -m pdf_toolkit                 # http://127.0.0.1:8091
    python -m pdf_toolkit --port 9000
    python -m pdf_toolkit --cleanup       # sweep expired files and exit

Production-style serving (still loopback):

    gunicorn --workers 1 --threads 8 -b 127.0.0.1:8091 pdf_toolkit.web:app

Environment: `PDF_TOOLKIT_DATA` (storage dir, default `./data`),
`PDF_TOOLKIT_REDIS_URL` (optional shared rate limit across workers),
`PDF_TOOLKIT_TRUSTED_PROXY_HEADER` (only if your proxy overwrites that header, e.g. `CF-Connecting-IP`).

Test: `python tests/test_smoke.py`

## Security

This binds to **127.0.0.1 only**, by design. It accepts arbitrary uploads from whoever can
reach it. Before exposing it to the internet, put a reverse proxy with TLS (nginx, Caddy,
Cloudflare Tunnel) in front, keep the app on loopback, and consider extra auth. Do not
bind it to `0.0.0.0` directly.

## AI assistance

The code was written with AI assistance and reviewed/tested by the author. Use at your own risk; see LICENSE.

---
Made by B.A.I.S. — custom private AI systems: https://www.baisukltd.co.uk/custom/
