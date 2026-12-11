"""VA Local, phase 4: render index.html (repo root, served by GitHub Pages) from meet.Meeting / meet.Document.

Meetings from --days-back days ago (default 30) to --days-ahead days ahead (default 60). One entry per meeting with
its file links, the summary (minutes preferred over agenda; an agenda whose text repeats another one in the same
locality is shown once) and the flags of all its files. Single-file HTML, data embedded as JSON; no API calls.

    python pipeline\\render.py
    python pipeline\\render.py --out C:\\somewhere\\index.html
"""
import argparse, json, os, sys
from collections import defaultdict
from datetime import date, datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import collect  # noqa: E402

TEMPLATE = os.path.join(collect.ROOT, "templates", "index.html")
OUT = os.path.join(collect.ROOT, "index.html")   # repo root: GitHub Pages serves it
DOC_ORDER = {"Agenda": 0, "Packet": 1, "Minutes": 2, "Other": 3}


def place(code, name):
    """FIPS 001-199 are counties, 510+ cities."""
    return f"{name} County" if int(code) < 500 and not name.endswith("County") else name


def load(days_back, days_ahead):
    q = f"""SELECT m.MeetingId, m.LocalityCode, s.LocalityName, m.Platform, m.Body, m.BodyGroup, m.MeetingDate,
                   m.MeetingTime, m.Title, m.Cancelled, m.SourceUrl, m.FirstSeen,
                   d.DocumentId, d.DocType, d.Url, d.Summary, d.Flags, d.Pages,
                   CONVERT(varchar(32), HASHBYTES('MD5', d.DocText), 2) AS TextHash
            FROM meet.Meeting m
            JOIN boards.SourceInventory s ON s.LocalityCode = m.LocalityCode
            LEFT JOIN meet.Document d ON d.MeetingId = m.MeetingId
            WHERE m.MeetingDate BETWEEN DATEADD(day, -{int(days_back)}, CAST(GETDATE() AS date))
                                    AND DATEADD(day, {int(days_ahead)}, CAST(GETDATE() AS date))
            ORDER BY m.MeetingDate, m.LocalityCode, m.MeetingId, d.DocumentId"""
    with collect.cn() as c:
        cur = c.cursor()
        rows = cur.execute(q).fetchall()
        n_loc = cur.execute("""SELECT COUNT(DISTINCT LocalityCode) FROM meet.Meeting""").fetchone()[0]
    return rows, n_loc


def build(rows):
    meetings, seen_hash = {}, defaultdict(set)
    for r in rows:
        m = meetings.get(r.MeetingId)
        if m is None:
            m = meetings[r.MeetingId] = {
                "id": r.MeetingId, "code": r.LocalityCode, "loc": place(r.LocalityCode, r.LocalityName),
                "body": r.Body, "group": r.BodyGroup, "date": str(r.MeetingDate)[:10],
                "time": r.MeetingTime or "",
                "title": r.Title or r.Body, "cancelled": bool(r.Cancelled), "src": r.SourceUrl or "",
                "new": str(r.FirstSeen)[:10] if r.FirstSeen else "",
                "docs": [], "flags": set(), "_sum": {}}
        if r.DocumentId is None:
            continue
        m["docs"].append({"t": r.DocType, "u": r.Url, "p": r.Pages})
        if r.Flags:
            m["flags"].update(r.Flags.split(","))
        if r.Summary:
            dup = r.TextHash and r.TextHash in seen_hash[r.LocalityCode]
            if r.TextHash:
                seen_hash[r.LocalityCode].add(r.TextHash)
            if not dup:
                m["_sum"][r.DocType] = r.Summary
    out = []
    for m in meetings.values():
        s = m.pop("_sum")
        m["sum"], m["from"] = next(((s[k], k) for k in ("Minutes", "Agenda", "Other") if k in s), ("", ""))
        # one link per doc type, in a fixed order
        docs, seen = [], set()
        for d in sorted(m["docs"], key=lambda d: DOC_ORDER.get(d["t"], 9)):
            if d["t"] not in seen:
                seen.add(d["t"]); docs.append(d)
        m["docs"] = docs
        m["flags"] = sorted(m["flags"])
        out.append(m)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days-back", type=int, default=30)
    ap.add_argument("--days-ahead", type=int, default=60)
    ap.add_argument("--out", default=OUT)
    ap.add_argument("--min-meetings", type=int, default=0,
                    help="write nothing and exit 2 if fewer meetings than this (daily run guard)")
    a = ap.parse_args()
    rows, n_loc = load(a.days_back, a.days_ahead)
    items = build(rows)
    if len(items) < a.min_meetings:
        print(f"NOT rendering: only {len(items)} meetings (minimum {a.min_meetings}); keeping the current page")
        sys.exit(2)
    today = date.today()
    meta = {"today": today.isoformat(), "built": datetime.now().strftime("%b %d, %Y %I:%M %p").replace(" 0", " "),
            "localities": n_loc, "meetings": len(items)}
    html = open(TEMPLATE, encoding="utf-8").read()
    data = json.dumps(items, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    html = html.replace("__ROWS__", data).replace("__META__", json.dumps(meta))
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    with open(a.out, "w", encoding="utf-8", newline="\n") as f:
        f.write(html)
    with_sum = sum(1 for m in items if m["sum"])
    print(f"{len(items)} meetings ({with_sum} with summaries) from {n_loc} localities -> {a.out} ({len(html):,} bytes)")


if __name__ == "__main__":
    main()
