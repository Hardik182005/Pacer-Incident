"""Render REPORT.md in a fixed layout and check the page limits (6 pages, Part D <= 1.5).

    pip install markdown pypdf          # docs tooling only; the service and tests do not need them
    python docs/render_report.py        # writes out/report.html, out/report.pdf, out/part_d.pdf

Layout: A4, 14 mm top/bottom and 13 mm side margins, Segoe UI (Arial fallback) 9.5 pt body,
7.8 pt tables. The PDF comes from headless Chrome or Edge ("print to PDF", no header/footer).
Set CHROME to the browser executable if it is not found. Part D is rendered on its own and
measured as full pages plus the text-line share of its last page, which is an estimate.

Why the dependencies: Markdown tables need a real parser (python-markdown), and counting PDF
pages needs a PDF reader (pypdf). Both are used only for this check.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import markdown
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "out"
CSS = """@page{size:A4;margin:14mm 13mm}
body{font-family:'Segoe UI',Arial,sans-serif;font-size:9.5pt;line-height:1.32;color:#111}
h1{font-size:15pt;margin:0 0 6px}h2{font-size:12pt;margin:12px 0 4px;border-bottom:1px solid #999}
p,ul{margin:4px 0}li{margin:1px 0}
table{border-collapse:collapse;width:100%;font-size:7.8pt;margin:5px 0;line-height:1.22}
th,td{border:1px solid #bbb;padding:2px 4px;vertical-align:top}th{background:#eee}
code{font-family:Consolas,monospace;font-size:0.92em}"""
BROWSERS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
]


def browser() -> str:
    for c in [os.environ.get("CHROME", "")] + BROWSERS:
        if c and Path(c).exists():
            return c
    for name in ("google-chrome", "chromium", "chromium-browser", "chrome", "msedge"):
        if shutil.which(name):
            return shutil.which(name)
    sys.exit("No Chrome/Edge found; set CHROME to its executable.")


def to_pdf(md_text: str, stem: str) -> Path:
    html = OUT / f"{stem}.html"
    pdf = OUT / f"{stem}.pdf"
    body = markdown.markdown(md_text, extensions=["tables"])
    html.write_text(f"<!doctype html><meta charset=utf-8><style>{CSS}</style>{body}", encoding="utf-8")
    subprocess.run([browser(), "--headless=new", "--disable-gpu", "--no-pdf-header-footer",
                    f"--print-to-pdf={pdf}", html.resolve().as_uri()],
                   check=True, capture_output=True, timeout=120)
    return pdf


def pages(pdf: Path) -> float:
    reader = PdfReader(str(pdf))
    n = len(reader.pages)
    if n == 1:
        return 1.0
    lines = [len([ln for ln in p.extract_text().splitlines() if ln.strip()]) for p in reader.pages]
    full = max(lines[:-1])
    return n - 1 + min(lines[-1] / full, 1.0)


def main():
    OUT.mkdir(exist_ok=True)
    md = (ROOT / (sys.argv[1] if len(sys.argv) > 1 else "REPORT.md")).read_text(encoding="utf-8")
    whole = to_pdf(md, "report")
    start = md.index("\n## 5.")
    end = md.find("\n## ", start + 5)
    part_d = to_pdf(md[start:end if end > 0 else None], "part_d")
    total = len(PdfReader(str(whole)).pages)
    d = pages(part_d)
    print(f"{whole}: {total} pages (limit 6)")
    print(f"{part_d}: Part D ~{d:.2f} pages (limit 1.5)")
    sys.exit(0 if total <= 6 and d <= 1.5 else 1)


if __name__ == "__main__":
    main()
