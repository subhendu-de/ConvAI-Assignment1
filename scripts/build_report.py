"""Build docs/report/report.pdf from docs/report/report.md.

    python scripts/build_report.py                  # refresh the included blocks, check the numbers, print the PDF
    python scripts/build_report.py --check          # only check: fail if an included block is out of date
    python scripts/build_report.py --ref <tag>      # link repository files to another branch or tag on GitHub
    python scripts/build_report.py --doc docs/contribution_matrix.md --ref <tag>   # print another doc to PDF

1. Included blocks. The appendices hold copies of sections of the generated evidence files, between
   `<!-- include: <file> "<heading>" shift=<n> -->` and `<!-- /include -->` (file relative to the report). The script
   copies the section under that heading again (without the heading line, sub-headings moved n levels down, relative
   links rebased to docs/report/), so the appendices always show what the evidence scripts last built from the logs.
2. Number check. Every number in the main body (before `<!-- appendices -->`) is looked up in the generated evidence
   files (docs/task*_evidence.md), then in the hand-written docs and the test data. Numbers found only in the second
   group, or nowhere, are listed with their line in report.md for a check by hand.
3. PDF. markdown-it-py (installed with transformers, through rich) turns the Markdown into HTML with an A4 print
   style, and headless Chrome or Edge prints it. Links to repository files point to GitHub at the branch main
   (`--ref`). The main body is also printed on its own to count its pages against the limit of 10.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote

from markdown_it import MarkdownIt

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "docs" / "report" / "report.md"
PDF = ROOT / "docs" / "report" / "report.pdf"
REPO_URL = "https://github.com/subhendu-de/ConvAI-Assignment1"
APPENDICES = "<!-- appendices -->"
PAGE_LIMIT = 10

INCLUDE = re.compile(r'<!-- include: (?P<file>\S+) "(?P<heading>[^"]+)"(?: shift=(?P<shift>-?\d+))? -->\n'
                     r'(?P<body>.*?)<!-- /include -->', re.S)
LINK = re.compile(r'(!?\[[^\]]*\]\()(<[^>]+>|[^)\s]+)((?:\s+"[^"]*")?\))')
HEADING = re.compile(r"^(#{1,6}) ")

CSS = """
@page { size: A4; margin: 13mm 14mm 13mm 14mm;
        @bottom-center { content: counter(page); font: 8pt Calibri, Arial, sans-serif; color: #555; } }
body { font-family: Calibri, "Segoe UI", Arial, sans-serif; font-size: 10pt; line-height: 1.24; color: #111; }
h1 { font-size: 16pt; margin: 0 0 3pt; }
h2 { font-size: 12.5pt; margin: 9pt 0 3pt; padding-bottom: 1pt; border-bottom: 0.6pt solid #888;
     break-after: avoid; }
h3 { font-size: 10.5pt; margin: 6pt 0 2pt; break-after: avoid; }
h4 { font-size: 10pt; margin: 5pt 0 2pt; break-after: avoid; }
p { margin: 2.5pt 0; }
ul, ol { margin: 2pt 0; padding-left: 15pt; }
li { margin: 0.5pt 0; }
li > p { margin: 0; }
table { border-collapse: collapse; width: 100%; font-size: 8.5pt; line-height: 1.18; margin: 4pt 0 1pt; }
th, td { border: 0.5pt solid #aaa; padding: 1.3pt 3pt; vertical-align: top; text-align: left; }
th { background: #ececec; }
tr { break-inside: avoid; }
code { font-family: Consolas, "Courier New", monospace; font-size: 8.6pt; }
pre { font-size: 7.4pt; line-height: 1.18; background: #f6f6f6; border: 0.5pt solid #ddd; padding: 3pt 4pt;
      white-space: pre-wrap; overflow-wrap: anywhere; margin: 3pt 0; }
pre code { font-size: inherit; }
img { max-width: 100%; display: block; margin: 3pt auto 0; }
p.caption { font-size: 8.6pt; color: #333; margin: 1pt 0 6pt; }
a { color: #1a4f9c; text-decoration: none; }
.appendices { break-before: page; }
.id { white-space: nowrap; }
.front table { font-size: 9pt; }
"""


# ------------------------------------------------------------------------------------------------ included blocks
def section(path: Path, heading: str) -> list[str]:
    """The lines under `heading` in a Markdown file, up to the next heading of the same or a higher level."""
    lines = path.read_text(encoding="utf-8").splitlines()
    level = len(heading) - len(heading.lstrip("#"))
    try:
        start = lines.index(heading) + 1
    except ValueError:
        raise SystemExit(f"{path.name}: heading not found: {heading}")
    out, fence = [], False
    for line in lines[start:]:
        if line.startswith("```"):
            fence = not fence
        m = None if fence else HEADING.match(line)
        if m and len(m.group(1)) <= level:
            break
        out.append(line)
    while out and not out[0].strip():
        out.pop(0)
    while out and not out[-1].strip():
        out.pop()
    return out


def rebase(target: str, src_dir: Path, dst_dir: Path, src_file: Path) -> str:
    """A link target written for a file in src_dir, rewritten for a file in dst_dir."""
    bracket = target.startswith("<")
    raw = target[1:-1] if bracket else target
    if re.match(r"^[a-z][a-z0-9+.-]*:", raw, re.I):
        return target
    path, _, anchor = raw.partition("#")
    full = src_file if not path else (src_dir / path)
    new = Path(os.path.relpath(full.resolve(), dst_dir)).as_posix() + (f"#{anchor}" if anchor else "")
    return f"<{new}>" if bracket or " " in new else new


def included(block: re.Match, report_dir: Path) -> str:
    src = (report_dir / block["file"]).resolve()
    shift = int(block["shift"] or 0)
    out, fence = [], False
    for line in section(src, block["heading"]):
        if line.startswith("```"):
            fence = not fence
        elif not fence:
            m = HEADING.match(line)
            if m and shift:
                line = "#" * min(6, len(m.group(1)) + shift) + line[len(m.group(1)):]
            line = LINK.sub(lambda l: l[1] + rebase(l[2], src.parent, report_dir, src) + l[3], line)
        out.append(line)
    return "\n".join(out)


def refresh(text: str, report_dir: Path) -> tuple[str, list[str]]:
    stale = []

    def put(block: re.Match) -> str:
        body = included(block, report_dir) + "\n"
        if body != block["body"]:
            stale.append(f'{block["file"]} "{block["heading"]}"')
        start, end = block.start("body") - block.start(), block.end("body") - block.start()
        return block[0][:start] + body + block[0][end:]

    return INCLUDE.sub(put, text), stale


# ------------------------------------------------------------------------------------------------ number check
NUMBER = re.compile(r"(?<![\w.,/#-])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?(?![\w])")
NOT_A_RESULT = re.compile(r"\b(?:Table|Figure|Task|Tasks|Appendix|section|Section|sections|step|steps|page|pages|"
                          r"rule|rules|criterion|item)\s+\d+(?:\.\d+)?(?:\s*(?:-|–|to|and)\s*\d+(?:\.\d+)?)?|"
                          r"\[\d+(?:[,–-]\s*\d+)*\]|\b\d\([a-e]\)|\b\d+(?:st|nd|rd|th)\b")


def corpus(paths: list[Path]) -> str:
    return "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in paths if p.exists())


def found(number: str, text: str) -> bool:
    """The number as written, or with its thousands separators dropped or added, or without its % sign."""
    forms = {number, number.replace(",", "")}
    plain = number.rstrip("%")
    if "," not in plain and "." not in plain and len(plain) > 3:
        forms.add(f"{int(plain):,}" + number[len(plain):])
    if number.endswith("%"):
        forms |= {f[:-1] for f in list(forms) if f.endswith("%")}
    return any(re.search(r"(?<![\d.,])" + re.escape(f) + r"(?![\d]|[.,]\d)", text) for f in forms)


def number_check(text: str) -> tuple[int, list[str], list[str]]:
    body = text.split(APPENDICES)[0]
    evidence = corpus(sorted((ROOT / "docs").glob("task*_evidence.md")))
    other = corpus([*sorted((ROOT / "docs").glob("task*_*.md")), *sorted((ROOT / "docs").glob("task*.json")),
                    ROOT / "README.md", *sorted((ROOT / "test-data").rglob("*.md")),
                    *sorted((ROOT / "test-data").rglob("*.json"))])
    checked, only_docs, missing, fence = 0, [], [], False
    for n, line in enumerate(body.splitlines(), 1):
        if line.startswith("```"):
            fence = not fence
        if fence or line.startswith("<!--"):
            continue
        clean = LINK.sub(lambda l: l[1] + l[3], line)
        clean = re.sub(r"`[^`]*`", " ", clean)
        clean = re.sub(r"<[^>]+>", " ", clean)
        clean = NOT_A_RESULT.sub(" ", clean)
        for num in NUMBER.findall(clean):
            if len(num.rstrip("%")) == 1 and not num.endswith("%"):
                continue
            checked += 1
            if found(num, evidence):
                continue
            (only_docs if found(num, other) else missing).append(f"line {n}: {num}")
    return checked, only_docs, missing


# ------------------------------------------------------------------------------------------------ HTML and PDF
def slug(text: str, seen: dict[str, int]) -> str:
    """GitHub's heading anchors: lower case, punctuation dropped, spaces to hyphens, repeats numbered."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text).replace("`", "")
    s = re.sub(r"[^\w\- ]", "", text.strip().lower()).replace(" ", "-")
    k = seen.get(s, 0)
    seen[s] = k + 1
    return s if k == 0 else f"{s}-{k}"


def to_url(href: str, report_dir: Path, ref: str, doc: Path = REPORT) -> str:
    if re.match(r"^[a-z][a-z0-9+.-]*:", href, re.I) or href.startswith("#"):
        return href
    path, _, anchor = href.partition("#")
    full = (report_dir / path).resolve()
    if full == doc.resolve():
        return f"#{anchor}" if anchor else "#"
    rel = full.relative_to(ROOT).as_posix()
    kind = "tree" if full.is_dir() else "blob"
    return f"{REPO_URL}/{kind}/{ref}/{quote(rel)}" + (f"#{anchor}" if anchor else "")


def html(text: str, ref: str, doc: Path = REPORT) -> str:
    md = MarkdownIt("commonmark", {"html": True}).enable(["table", "strikethrough"])
    tokens = md.parse(text)
    seen: dict[str, int] = {}
    for i, tok in enumerate(tokens):
        if tok.type == "heading_open":
            tok.attrSet("id", slug(tokens[i + 1].content, seen))
        elif tok.type == "paragraph_open":
            content = tokens[i + 1].content.strip()
            if re.match(r"^\*(Table|Figure) [\w.]+\.", content) and content.endswith("*"):
                tok.attrSet("class", "caption")
        if tok.type == "inline":
            for child in tok.children or []:
                if child.type == "link_open":
                    child.attrSet("href", to_url(child.attrGet("href"), doc.parent, ref, doc))
                elif child.type == "image":
                    src = child.attrGet("src")
                    if not re.match(r"^[a-z]+:", src):
                        child.attrSet("src", (doc.parent / src).resolve().as_uri())
    body = md.renderer.render(tokens, md.options, {})
    body = re.sub(r'(<img\s[^>]*?src=")(?![a-z]+:)([^"]+)"',
                  lambda m: m[1] + (doc.parent / m[2]).resolve().as_uri() + '"', body)
    # Keep IDs such as FAQ-01, RC-S1 or BK-0008 on one line (text between tags only, never inside an attribute).
    body = re.sub(r">([^<]+)<", lambda m: ">" + re.sub(r"\b([A-Z][A-Z0-9]{0,4}-[A-Z0-9]{2,4})\b",
                                                       r'<span class="id">\1</span>', m[1]) + "<", body)
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>ServiceMate report</title>'
            f"<style>{CSS}</style></head><body>{body}</body></html>")


def browser() -> str:
    for c in (os.environ.get("CHROME"), shutil.which("chrome"), shutil.which("google-chrome"),
              shutil.which("chromium"), shutil.which("msedge"),
              r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if c and Path(c).exists():
            return c
    raise SystemExit("Chrome or Edge not found: set CHROME to the browser's path")


def print_pdf(page: str, out: Path, tmp: Path, name: str) -> int:
    src, pdf = tmp / f"{name}.html", tmp / f"{name}.pdf"
    src.write_text(page, encoding="utf-8")
    subprocess.run([browser(), "--headless", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                    f"--user-data-dir={tmp / 'profile'}", "--no-pdf-header-footer", f"--print-to-pdf={pdf}",
                    src.as_uri()], check=True, capture_output=True, timeout=300)
    if out != pdf:
        shutil.copyfile(pdf, out)
    data = pdf.read_bytes().decode("latin-1")
    return len(re.findall(r"/Type\s*/Page(?![s\w])", data))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="fail if an included block is out of date; no PDF")
    parser.add_argument("--ref", default="main", help="the GitHub branch or tag that links point to")
    parser.add_argument("--html", type=Path, help="also save the full HTML here (to preview it in a browser)")
    parser.add_argument("--doc", type=Path, help="print this Markdown file instead, to a PDF next to it, in the "
                        "report's style (no included blocks, number check or page limit)")
    args = parser.parse_args()

    if args.doc:
        doc = args.doc.resolve()
        with tempfile.TemporaryDirectory() as t:
            pages = print_pdf(html(doc.read_text(encoding="utf-8"), args.ref, doc), doc.with_suffix(".pdf"), Path(t),
                              "doc")
        print(f"{doc.with_suffix('.pdf').relative_to(ROOT).as_posix()}: {pages} pages")
        return

    text = REPORT.read_text(encoding="utf-8")
    new, stale = refresh(text, REPORT.parent)
    if args.check:
        print("\n".join(f"out of date: {s}" for s in stale) or "every included block is up to date")
        sys.exit(1 if stale else 0)
    if new != text:
        REPORT.write_text(new, encoding="utf-8", newline="\n")
    print(f"included blocks: {len(INCLUDE.findall(new))} ({len(stale)} refreshed)")

    checked, only_docs, missing = number_check(new)
    print(f"numbers in the main body: {checked}; found only in hand-written docs or test data: {len(only_docs)}; "
          f"found nowhere: {len(missing)}")
    for line in only_docs:
        print(f"  docs only  {line}")
    for line in missing:
        print(f"  NOT FOUND  {line}")

    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        main_pages = print_pdf(html(new.split(APPENDICES)[0], args.ref), tmp / "body.pdf", tmp, "body")
        full = new.replace(APPENDICES, '<div class="appendices"></div>\n')
        page = html(full, args.ref)
        if args.html:
            args.html.write_text(page, encoding="utf-8")
        pages = print_pdf(page, PDF, tmp, "report")
    print(f"{PDF.relative_to(ROOT).as_posix()}: {pages} pages; main body {main_pages} pages "
          f"(limit {PAGE_LIMIT}){'' if main_pages <= PAGE_LIMIT else ': TOO LONG'}")
    sys.exit(0 if main_pages <= PAGE_LIMIT else 1)


if __name__ == "__main__":
    main()
