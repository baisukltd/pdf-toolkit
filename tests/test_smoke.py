"""Smoke test: start the app on a free localhost port and POST a tiny PDF to each op.

Run: python tests/test_smoke.py   (needs poppler-utils, qpdf, ocrmypdf installed)
"""
import io
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def make_pdf(text: str) -> bytes:
    stream = f"BT /F1 24 Tf 72 700 Td ({text}) Tj ET".encode()
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = b"%PDF-1.4\n"
    offs = []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for o in offs:
        out += b"%010d 00000 n \n" % o
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return out


def post(url, fields, files):
    b = uuid.uuid4().hex
    body = b""
    for k, v in fields.items():
        body += f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    for name, data in files:
        body += (f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
                 f'Content-Type: application/pdf\r\n\r\n').encode() + data + b"\r\n"
    body += f"--{b}--\r\n".encode()
    req = urllib.request.Request(url, body, {"Content-Type": f"multipart/form-data; boundary={b}"})
    with urllib.request.urlopen(req, timeout=180) as r:
        return r.status, r.read().decode()


def main():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    data = tempfile.mkdtemp()
    env = dict(os.environ, PDF_TOOLKIT_DATA=data, PYTHONPATH=ROOT)
    proc = subprocess.Popen([sys.executable, "-m", "pdf_toolkit", "--port", str(port)],
                            cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    fails = 0
    try:
        for _ in range(50):
            try:
                urllib.request.urlopen(base + "/", timeout=1); break
            except Exception:
                time.sleep(0.2)
        pdf = make_pdf("Hello smoke test")
        pdf2 = make_pdf("Second file")
        cases = [
            ("info", {}, [("a.pdf", pdf)], None),
            ("extract", {}, [("a.pdf", pdf)], None),
            ("ocr", {}, [("a.pdf", pdf)], None),
            ("to_images", {"dpi": "60"}, [("a.pdf", pdf)], None),
            ("split", {"pages": "1-1"}, [("a.pdf", pdf)], None),
            ("merge", {}, [("a.pdf", pdf), ("b.pdf", pdf2)], None),
        ]
        for op, extra, files, _ in cases:
            status, html = post(base + "/process", {"op": op, **extra}, files)
            ok = status == 200 and 'class="msg ok"' in html
            if ok and op != "info":
                m = re.search(r'href="(/download/[^"]+)"', html)
                ok = bool(m)
                if ok:
                    with urllib.request.urlopen(base + m.group(1), timeout=30) as r:
                        d = r.read()
                    if m.group(1).endswith(".pdf"):
                        ok = d.startswith(b"%PDF-")
                    elif m.group(1).endswith(".png"):
                        ok = d.startswith(b"\x89PNG")
                    else:
                        ok = b"Hello" in d
            print(("PASS" if ok else "FAIL"), op)
            fails += 0 if ok else 1
        # guard: non-PDF rejected
        _, html = post(base + "/process", {"op": "info"}, [("x.pdf", b"nope")])
        ok = 'class="msg err"' in html
        print(("PASS" if ok else "FAIL"), "rejects non-PDF")
        fails += 0 if ok else 1
    finally:
        proc.terminate(); proc.wait(timeout=10)
    print("RESULT:", "FAIL" if fails else "ALL PASS")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
