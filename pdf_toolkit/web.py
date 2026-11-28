"""Web wrapper around core.py: a single upload form for the PDF operations.

Binds to 127.0.0.1 only. Going public needs a reverse proxy with real TLS in
front of it (not the Flask dev server directly, not a raw port-forward).

  python -m pdf_toolkit.web             # http://127.0.0.1:8091
  python -m pdf_toolkit.web --cleanup   # sweep expired requests and exit
"""

from __future__ import annotations

import html
import logging
import os
import time
from urllib.parse import quote

from flask import Flask, request, send_file, abort

from . import core

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = core.MAX_BYTES + (1024 * 1024)  # small margin for multipart overhead

PORT = 8091
logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s pdf_toolkit %(levelname)s %(message)s")
logger = logging.getLogger("pdf_toolkit")

BIND = "127.0.0.1"  # deliberately not 0.0.0.0 — put a TLS reverse proxy in front to go public

# Per-IP rate limit: N requests per window.
#
# Optional Redis backend (set PDF_TOOLKIT_REDIS_URL, e.g. redis://127.0.0.1:6379/0)
# so the budget is shared across gunicorn workers. Without it the limit is a
# process-local dict, so keep --workers 1. If Redis is configured but
# unreachable it falls back to the in-memory dict (fail-open) and logs a warning.
_RATE_LIMIT_MAX = 20
_RATE_LIMIT_WINDOW_SEC = 3600
_rate_log: dict[str, list[float]] = {}

_REDIS_URL = os.environ.get("PDF_TOOLKIT_REDIS_URL", "").strip()
_REDIS_PREFIX = "pdf_toolkit:rl:"
_redis_client = None
_redis_checked = False


def _redis():
    """The shared Redis client, or None. Probed once, then cached."""
    global _redis_client, _redis_checked
    if _redis_checked:
        return _redis_client
    _redis_checked = True
    if not _REDIS_URL:
        return None
    try:
        import redis  # imported lazily so the tool still runs without the package
        client = redis.Redis.from_url(_REDIS_URL, socket_connect_timeout=1,
                                      socket_timeout=1, decode_responses=True)
        client.ping()
        _redis_client = client
        logger.info("pdf_toolkit rate limiter: Redis at %s (shared across workers)", _REDIS_URL)
    except Exception as e:
        _redis_client = None
        logger.warning("pdf_toolkit rate limiter: Redis unavailable (%s: %s) — falling back "
                       "to per-process memory. Keep --workers 1.", type(e).__name__, e)
    return _redis_client


def rate_backend() -> str:
    return "redis" if _redis() is not None else "memory"


# Which proxy header, if any, may be believed. EMPTY BY DEFAULT.
#
# Never trust X-Forwarded-For from the client: a different value per request
# would buy a fresh rate-limit budget every time. Set PDF_TOOLKIT_TRUSTED_PROXY_HEADER
# only when a proxy you control OVERWRITES that header (e.g. CF-Connecting-IP
# behind Cloudflare). The rightmost value is used.
_TRUSTED_PROXY_HEADER = os.environ.get("PDF_TOOLKIT_TRUSTED_PROXY_HEADER", "").strip()


def _client_ip() -> str:
    if _TRUSTED_PROXY_HEADER:
        forwarded = request.headers.get(_TRUSTED_PROXY_HEADER, "")
        if forwarded:
            return forwarded.split(",")[-1].strip()
    return request.remote_addr or "unknown"


def _rate_limited(ip: str) -> bool:
    client = _redis()
    if client is not None:
        # Fixed window via INCR + EXPIRE. EXPIRE is set only on the first hit
        # of a window (the INCR that returns 1), so the window does not slide
        # forward on every request and a busy IP cannot hold its key alive
        # forever.
        key = f"{_REDIS_PREFIX}{ip}"
        try:
            count = client.incr(key)
            if count == 1:
                client.expire(key, _RATE_LIMIT_WINDOW_SEC)
            return count > _RATE_LIMIT_MAX
        except Exception as e:
            # Do not lock everyone out because Redis hiccuped mid-request.
            logger.warning("pdf_toolkit rate limiter: Redis call failed (%s) — this request "
                           "falls back to memory", type(e).__name__)

    now = time.time()
    hits = [t for t in _rate_log.get(ip, []) if now - t < _RATE_LIMIT_WINDOW_SEC]
    hits.append(now)
    _rate_log[ip] = hits
    return len(hits) > _RATE_LIMIT_MAX


PAGE_HEAD = """<!doctype html><html><head><meta charset="utf-8">
<title>PDF Toolkit</title>
<style>body{font-family:system-ui,sans-serif;max-width:640px;margin:40px auto;padding:0 16px}
label{display:block;margin-top:14px;font-weight:600}
input,select{margin-top:4px;padding:6px;width:100%;box-sizing:border-box}
button{margin-top:18px;padding:10px 18px;font-size:1rem;cursor:pointer}
.msg{margin-top:16px;padding:12px;border-radius:6px}
.ok{background:#e6f4ea;color:#1a5e1a}.err{background:#fbeaea;color:#8a1f1f}
a.dl{display:inline-block;margin-top:8px}</style></head><body>
<h2>PDF Toolkit</h2>
<p>Upload a PDF (max __MAX_MB__ MB). Info / extract text / OCR / to-images / split
one file at a time; merge takes 2 or more.</p>
"""

PAGE_FORM = """
<form method="post" action="/process" enctype="multipart/form-data">
  <label>Operation
    <select name="op">
      <option value="info">Info</option>
      <option value="extract">Extract text</option>
      <option value="ocr">OCR (make searchable)</option>
      <option value="to_images">Convert pages to images</option>
      <option value="split">Split (page range)</option>
      <option value="merge">Merge (multiple files)</option>
    </select>
  </label>
  <label>PDF file(s)
    <input type="file" name="file" accept="application/pdf" multiple>
  </label>
  <label>Page range (split only, e.g. 1-3)
    <input type="text" name="pages" placeholder="1-3">
  </label>
  <label>DPI (to-images only, default 120)
    <input type="text" name="dpi" placeholder="120">
  </label>
  <button type="submit">Run</button>
</form>
</body></html>
"""


@app.route("/")
def index() -> str:
    removed = core.sweep_expired()
    if removed:
        app.logger.info("swept %d expired request dir(s)", removed)
    return PAGE_HEAD.replace("__MAX_MB__", f"{core.MAX_BYTES / 1e6:.0f}") + PAGE_FORM


@app.route("/process", methods=["POST"])
def process():
    ip = _client_ip()
    if _rate_limited(ip):
        return _result_page(False, "Rate limit reached — try again in a while."), 429

    op = (request.form.get("op") or "").strip()
    files = request.files.getlist("file")
    if not files or not any(f.filename for f in files):
        return _result_page(False, "No file uploaded.")

    req_dir = core.new_request_dir()
    try:
        saved = []
        for f in files:
            data = f.read()
            saved.append(core.save_upload(req_dir, f.filename or "file.pdf", data))

        if op == "info":
            result = core.op_info(req_dir, saved[0])
        elif op == "extract":
            result = core.op_extract(req_dir, saved[0])
        elif op == "ocr":
            result = core.op_ocr(req_dir, saved[0])
        elif op == "to_images":
            dpi = request.form.get("dpi") or "120"
            result = core.op_to_images(req_dir, saved[0], dpi=int(dpi) if dpi.isdigit() else 120)
        elif op == "split":
            result = core.op_split(req_dir, saved[0], request.form.get("pages") or "")
        elif op == "merge":
            result = core.op_merge(req_dir, saved)
        else:
            return _result_page(False, f"Unknown operation: {html.escape(op)}")

        req_id = core.request_id_of(req_dir)
        links = "".join(
            f'<br><a class="dl" href="/download/{quote(req_id)}/{quote(p.name)}">⬇ {html.escape(p.name)}</a>'
            for p in result.output_files
        )
        # Escaped: `info` embeds pdfinfo output, i.e. the uploader's own PDF
        # metadata (Title/Author…) — unescaped, that was stored XSS on our page.
        body = html.escape(result.message)
        if op == "info":
            body = body.replace("\n", "<br>")
        return _result_page(True, body + links)

    except core.PdfGigError as e:
        return _result_page(False, html.escape(str(e)))
    except Exception as e:  # noqa: BLE001 — never leak a traceback to a public form
        app.logger.exception("unhandled error in /process")
        return _result_page(False, "Something went wrong processing that file.")


@app.route("/download/<req_id>/<filename>")
def download(req_id: str, filename: str):
    # Both segments are Flask route params, already barred from containing "/";
    # still verify the resolved path stays inside that request's own out/ dir.
    out_dir = (core.REQUESTS_DIR / req_id / "out").resolve()
    target = (out_dir / filename).resolve()
    if not str(target).startswith(str(out_dir) + "/") or not target.is_file():
        abort(404)
    return send_file(target, as_attachment=True, download_name=filename)


def _result_page(ok: bool, body: str) -> str:
    cls = "ok" if ok else "err"
    return (
        PAGE_HEAD.replace("__MAX_MB__", f"{core.MAX_BYTES / 1e6:.0f}")
        + f'<div class="msg {cls}">{body}</div>'
        + f'<p><a href="/">← back</a></p></body></html>'
    )


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Self-hosted PDF toolkit web app.")
    ap.add_argument("--cleanup", action="store_true",
                    help="sweep expired request dirs and exit (starts no server)")
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--bind", default=BIND,
                    help="default 127.0.0.1; do not set 0.0.0.0 to go public, "
                         "put a TLS reverse proxy in front instead")
    args = ap.parse_args(argv)

    if args.cleanup:
        n = core.sweep_expired()
        print(f"Swept {n} expired request dir(s).")
        return 0

    print(f"PDF Toolkit — http://{args.bind}:{args.port} (Flask dev server; "
          f"use gunicorn behind TLS for real traffic)")
    app.run(host=args.bind, port=args.port, debug=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
