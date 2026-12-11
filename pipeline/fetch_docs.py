"""VA Local, phase 2: download agenda and minutes files and extract their text into meet.Document.

Picks Agenda / Minutes rows (never packets) for meetings from --days-back days ago onward (default 30) whose FetchStatus
is NULL, an HTTP 5xx or Error. Uses collect.py's Fetcher (robots.txt first, >= 10 s per host); localities run in
parallel. Files are saved to data\\docs\\<code>\\<DocumentId>.pdf (gitignored); --offline re-extracts from them.

    python pipeline\\fetch_docs.py                      # fetch + extract + write
    python pipeline\\fetch_docs.py --locality 199 --limit 3
    python pipeline\\fetch_docs.py --offline            # re-extract saved files only (no requests)
"""
import argparse, io, os, re, sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from bs4 import BeautifulSoup
from pypdf import PdfReader

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import collect  # noqa: E402

DOCS = os.path.join(collect.ROOT, "data", "docs")
MAX_CHARS = 200_000          # a long minutes file is ~60k; anything past this is an attached packet


def extract(data):
    """(pages, text) from PDF bytes; text has NULs and runs of blank space squeezed."""
    rd = PdfReader(io.BytesIO(data))
    parts = []
    for p in rd.pages:
        try:
            parts.append(p.extract_text() or "")
        except Exception:      # one bad page should not lose the file
            parts.append("")
    text = re.sub(r"[ \t]+", " ", "\n".join(parts).replace("\x00", ""))
    return len(rd.pages), re.sub(r"\n\s*\n+", "\n\n", text).strip()[:MAX_CHARS]


def html_text(data):
    """Main text of an HTML agenda page (scripts, styles, nav and footer dropped)."""
    soup = BeautifulSoup(data, "html.parser")
    for tag in soup(["script", "style", "nav", "header", "footer", "noscript"]):
        tag.decompose()
    main = soup.find("main") or soup.find(id=re.compile("content", re.I)) or soup.body or soup
    text = re.sub(r"[ \t]+", " ", main.get_text("\n"))
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()[:MAX_CHARS]


def todo(days_back, codes, limit, retry_notpdf=False):
    q = f"""SELECT d.DocumentId, d.Url, d.DocType, m.LocalityCode
            FROM meet.Document d JOIN meet.Meeting m ON m.MeetingId = d.MeetingId
            WHERE d.DocType IN ('Agenda', 'Minutes')
              AND m.MeetingDate >= DATEADD(day, -{int(days_back)}, CAST(GETDATE() AS date))
              AND (d.FetchStatus IS NULL OR d.FetchStatus LIKE 'HTTP 5%' OR d.FetchStatus = 'Error'
                   OR (d.FetchStatus = 'NotPDF' AND ? = 1))
            ORDER BY m.LocalityCode, m.MeetingDate DESC"""
    with collect.cn() as c:
        rows = c.cursor().execute(q, 1 if retry_notpdf else 0).fetchall()
    by = defaultdict(list)
    for r in rows:
        if not codes or r.LocalityCode in codes:
            if not limit or len(by[r.LocalityCode]) < limit:
                by[r.LocalityCode].append(r)
    return by


def run_locality(code, rows, offline):
    f = collect.Fetcher(code, offline)
    os.makedirs(os.path.join(DOCS, code), exist_ok=True)
    out = []
    for r in rows:
        path = os.path.join(DOCS, code, f"{r.DocumentId}.pdf")
        try:
            if os.path.exists(path):
                status, data = 200, open(path, "rb").read()
            elif offline:
                continue
            else:
                status, _, data = f.get_raw(r.Url)
            if status != 200:
                out.append((r.DocumentId, "Robots" if status == "Robots" else f"HTTP {status}", None, None)); continue
            if not data.startswith(b"%PDF"):
                text = html_text(data)          # Agenda Center's built-in agendas (?html=true) are HTML pages
                if len(text) < 200:
                    out.append((r.DocumentId, "NotPDF", None, None)); continue
                open(path[:-4] + ".html", "wb").write(data)
                out.append((r.DocumentId, "HTML", None, text)); continue
            if not os.path.exists(path):
                open(path, "wb").write(data)
            pages, text = extract(data)
            st = "NoText" if len(text) < 200 else "Sparse" if len(text) < 150 * pages else "OK"   # Sparse: mostly scanned
            out.append((r.DocumentId, st, pages, text))
        except Exception as e:
            print(f"  {code} doc {r.DocumentId}: {type(e).__name__}: {str(e)[:100]}", flush=True)
            out.append((r.DocumentId, "Error", None, None))
    # write this locality's results on its own connection, so finished work is kept if a later locality fails
    with collect.cn() as c:
        cur = c.cursor()
        for doc_id, st, pages, text in out:
            cur.execute("""UPDATE meet.Document SET FetchStatus = ?, FetchedOn = ?, Pages = ?, TextChars = ?, DocText = ?
                           WHERE DocumentId = ?""", st, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), pages,
                        len(text) if text is not None else None, text, doc_id)
        c.commit()
    return code, out, f.requests


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--locality", nargs="*", default=[])
    ap.add_argument("--days-back", type=int, default=30)
    ap.add_argument("--limit", type=int, default=0, help="at most N files per locality (testing)")
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--retry-notpdf", action="store_true", help="fetch NotPDF files again (HTML agendas)")
    a = ap.parse_args()
    by = todo(a.days_back, set(a.locality), a.limit, a.retry_notpdf)
    print(f"{sum(len(v) for v in by.values())} files across {len(by)} localities", flush=True)
    tally = defaultdict(int)
    with ThreadPoolExecutor(12) as ex:
        for code, out, req in ex.map(lambda kv: run_locality(kv[0], kv[1], a.offline), by.items()):
            st = defaultdict(int)
            for _, s, _, _ in out:
                st[s] += 1; tally[s] += 1
            chars = sum(len(t) for *_, t in out if t)
            print(f"{code}: {len(out)} files, req {req}, {dict(st)}, {chars:,} chars", flush=True)
    print(f"\nTotal {dict(tally)}")


if __name__ == "__main__":
    main()
