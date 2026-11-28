**pdf-toolkit: a tiny self-hosted PDF tool (info, text extract, OCR, PDF to images, split, merge)**

A small Flask web app wrapping poppler, qpdf and ocrmypdf, so you can process PDFs privately on your own box instead of using online converters. Limits on file size and pages, per-IP rate limit, files auto-deleted after 2 hours. Binds to 127.0.0.1 by default; put a TLS reverse proxy in front before exposing it.

Self-host:
1. `sudo apt install poppler-utils qpdf ocrmypdf`
2. `python3 -m venv venv && . venv/bin/activate && pip install -r requirements.txt`
3. `python -m pdf_toolkit` then open http://127.0.0.1:8091

Disclosure: the code was written with AI assistance and tested by me. MIT licensed.

https://github.com/baisukltd/pdf-toolkit
