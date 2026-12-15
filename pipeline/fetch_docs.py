"""VA Local, phase 2: download agenda and minutes files and extract their text into meet.Document.

Picks Agenda / Minutes rows (never packets) for meetings from --days-back days ago onward (default 30) whose FetchStatus
is NULL, an HTTP 5xx or Error. Uses collect.py's Fetcher (robots.txt first, >= 10 s per host); localities run in
parallel. Files are saved to data\\docs\\<code>\\<DocumentId>.pdf (gitignored); --offline re-extracts from them.

    python pipeline\\fetch_docs.py                      # fetch + extract + write
    python pipeline\\fetch_docs.py --locality 199 --limit 3
    python pipeline\\fetch_docs.py --offline            # re-extract saved files only (no requests)
    python pipeline\\fetch_docs.py --ocr                # scanned files (NoText): the model reads the saved PDF

--ocr: a file with no text layer (FetchStatus NoText) is a scan. Its saved PDF (first OCR_PAGES pages) goes to
OCR_MODEL as a PDF document, which returns a plain transcription; that becomes DocText with FetchStatus 'OCR', and
analyze.py treats it like any other text. No request to the locality's site. About $0.01 a file.

Laserfiche WebLink documents (DocView.aspx URLs, Virginia Beach) are scanned pages with the repository's own OCR text:
the text is read one page at a time with the portal's GetTextHtmlForPage call (POST, robots + 10 s like every request),
up to LF_PAGES pages (agenda files are whole packets, 300-600 pages). The text is saved as <DocumentId>.txt.
"""
import argparse, io, os, re, sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from bs4 import BeautifulSoup
from pypdf import PdfReader, PdfWriter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import collect  # noqa: E402

DOCS = os.path.join(collect.ROOT, "data", "docs")
MAX_CHARS = 200_000          # a long minutes file is ~60k; anything past this is an attached packet
OCR_MODEL = "claude-haiku-5-5"
OCR_PAGES = 20               # analyze reads the first 12k chars of an agenda: 20 pages is plenty, and caps the cost
LF_PAGES = {"Agenda": 6, "Minutes": 15}   # analyze reads the first 12k chars (~4 pages); minutes run ~3k chars a page
OCR_SYSTEM = ("You transcribe scanned local-government meeting documents (agendas and minutes). Return the document's "
              "text in reading order as plain text: keep headings, item numbers, names, motions and vote counts. "
              "Mark unreadable words as [illegible]. Leave out page headers or footers repeated on every page. No "
              "commentary, no summary, no markdown.")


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


def laserfiche_text(f, url, kind):
    """(pages read, text) of a Laserfiche DocView document: page text until the document ends (the call answers 500
    past the last page) or LF_PAGES."""
    q = dict(p.split("=", 1) for p in url.split("?", 1)[1].split("&"))
    call = url.split("DocView.aspx")[0] + "DocumentService.aspx/GetTextHtmlForPage"
    parts = []
    for n in range(1, LF_PAGES.get(kind, 6) + 1):
        data = f.post_json(call, {"repoName": q["repo"], "documentId": int(q["id"]), "pageNum": n,
                                  "showAnn": False, "searchUuid": ""})
        if not data:
            break
        parts.append(((data.get("data") or {}).get("text") or "").replace("\x00", ""))
    text = re.sub(r"[ \t]+", " ", "\n".join(parts))
    return len(parts), re.sub(r"\n\s*\n+", "\n\n", text).strip()[:MAX_CHARS]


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
            if "/DocView.aspx?" in r.Url:          # Laserfiche page text, not a file
                txt = path[:-4] + ".txt"
                if os.path.exists(txt):
                    text, pages = open(txt, encoding="utf-8").read(), None
                elif offline:
                    continue
                else:
                    pages, text = laserfiche_text(f, r.Url, r.DocType)
                    if pages:
                        open(txt, "w", encoding="utf-8").write(text)
                if pages == 0:
                    out.append((r.DocumentId, "Error", None, None)); continue
                out.append((r.DocumentId, "NoText" if len(text) < 200 else "OK", pages, text)); continue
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


def ocr_todo(days_back, codes, limit):
    q = f"""SELECT d.DocumentId, d.DocType, m.LocalityCode
            FROM meet.Document d JOIN meet.Meeting m ON m.MeetingId = d.MeetingId
            WHERE d.FetchStatus = 'NoText'
              AND m.MeetingDate >= DATEADD(day, -{int(days_back)}, CAST(GETDATE() AS date))
            ORDER BY m.LocalityCode, m.MeetingDate DESC"""
    with collect.cn() as c:
        rows = c.cursor().execute(q).fetchall()
    out, per = [], defaultdict(int)
    for r in rows:
        path = os.path.join(DOCS, r.LocalityCode, f"{r.DocumentId}.pdf")
        if (not codes or r.LocalityCode in codes) and os.path.exists(path) and (not limit or per[r.LocalityCode] < limit):
            per[r.LocalityCode] += 1
            out.append((r, path))
    return out


def first_pages(path, n):
    """The PDF itself, or its first n pages as a new PDF; and the page count sent."""
    reader = PdfReader(path)
    if len(reader.pages) <= n:
        return open(path, "rb").read(), len(reader.pages)
    w = PdfWriter()
    for page in reader.pages[:n]:
        w.add_page(page)
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue(), n


def ocr_one(client, r, path):
    import anthropic, base64
    try:
        data, pages = first_pages(path, OCR_PAGES)
        with client.messages.stream(
                model=OCR_MODEL, max_tokens=32000, system=OCR_SYSTEM,
                output_config={"effort": "low"},
                messages=[{"role": "user", "content": [
                    {"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                                    "data": base64.b64encode(data).decode("ascii")}},
                    {"type": "text", "text": f"Transcribe this {r.DocType.lower()} file."}]}]) as stream:
            resp = stream.get_final_message()
    except (anthropic.APIStatusError, anthropic.APIConnectionError) as e:
        return r, None, f"API {type(e).__name__}: {str(e)[:120]}", 0, 0
    except Exception as e:
        return r, None, f"{type(e).__name__}: {str(e)[:120]}", 0, 0
    if resp.stop_reason not in ("end_turn", "max_tokens"):
        return r, None, f"stop_reason {resp.stop_reason}", resp.usage.input_tokens, resp.usage.output_tokens
    text = "".join(b.text for b in resp.content if b.type == "text").strip()
    if resp.stop_reason == "max_tokens":
        text += "\n[transcription cut off]"
    return r, text, None, resp.usage.input_tokens, resp.usage.output_tokens


def run_ocr(days_back, codes, limit):
    import anthropic
    work = ocr_todo(days_back, codes, limit)
    print(f"{len(work)} scanned files to transcribe with {OCR_MODEL}", flush=True)
    if not work:
        return
    client = anthropic.Anthropic()
    tin = tout = done = 0
    with ThreadPoolExecutor(4) as ex, collect.cn() as c:
        cur = c.cursor()
        for r, text, err, i, o in ex.map(lambda w: ocr_one(client, *w), work):
            tin += i; tout += o
            if err or not text or len(text) < 200:
                print(f"  {r.LocalityCode} doc {r.DocumentId}: {err or 'little or no text read'}", flush=True)
                continue
            cur.execute("""UPDATE meet.Document SET FetchStatus = 'OCR', FetchedOn = ?, TextChars = ?, DocText = ?
                           WHERE DocumentId = ? AND FetchStatus = 'NoText'""",
                        datetime.now().strftime("%Y-%m-%d %H:%M:%S"), len(text), text[:MAX_CHARS], r.DocumentId)
            c.commit()
            done += 1
    cost = tin / 1e6 * 0.10 + tout / 1e6 * 0.50          # OCR_MODEL pricing, prompts under 100K tokens
    print(f"\n{done} of {len(work)} transcribed; tokens in {tin:,} / out {tout:,}; est ${cost:.4f}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--locality", nargs="*", default=[])
    ap.add_argument("--days-back", type=int, default=30)
    ap.add_argument("--limit", type=int, default=0, help="at most N files per locality (testing)")
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--retry-notpdf", action="store_true", help="fetch NotPDF files again (HTML agendas)")
    ap.add_argument("--ocr", action="store_true", help="transcribe scanned (NoText) files")
    a = ap.parse_args()
    if a.ocr:
        return run_ocr(a.days_back, set(a.locality), a.limit)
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
