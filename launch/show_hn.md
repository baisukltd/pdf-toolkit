# Show HN title (under 80 chars)

Show HN: Pdf-toolkit – a tiny self-hosted PDF web tool (OCR, split, merge)

# First comment

I wanted a small private place to split, merge, OCR and extract text from PDFs without uploading client documents to a random website. This is a thin Flask app around poppler, qpdf and ocrmypdf: upload a file, pick an operation, download the result. It binds to localhost by default, enforces file-size and page limits, rate-limits per IP, and deletes uploads after two hours. It is deliberately small and not hardened for the open internet; you should put a TLS reverse proxy in front before exposing it. The code was written with AI assistance and then tested by me, and the repo includes a smoke test that exercises every operation. MIT licensed; feedback and bug reports welcome.

Repo: https://github.com/baisukltd/pdf-toolkit
