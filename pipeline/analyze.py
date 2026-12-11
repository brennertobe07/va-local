"""VA Local, phase 3: a short summary and topic flags for each fetched agenda / minutes file.

Picks meet.Document rows with text (FetchStatus OK, HTML or Sparse) that have not been analyzed yet, for meetings
from --days-back days ago onward (default 30). Sends the first HEAD_CHARS characters of each file: many Agenda
Center "agendas" are whole packets, and the agenda itself is at the front. One API call per file, JSON back
(summary + flags), written to Summary / Flags / AnalyzedOn. Token use and estimated cost go to logs\\usage.log.

    python pipeline\\analyze.py --locality 199 --dry-run   # call the API, print, write nothing
    python pipeline\\analyze.py --locality 199             # one locality
    python pipeline\\analyze.py                            # everything not yet analyzed
"""
import argparse, json, os, sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import anthropic

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import collect  # noqa: E402

MODEL = "claude-haiku-5-5"
PRICING = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.0, 10.0)}   # $ per 1M tokens (in, out)
HEAD_CHARS = 12_000
WORKERS = 4
USAGE_LOG = os.path.join(collect.ROOT, "logs", "usage.log")
FLAGS = ["elections", "budget", "landuse", "schools", "appointments"]

SYSTEM = """You summarize Virginia local-government meeting documents (agendas and minutes) for a statewide feed.

Write 2-3 short, plain sentences. Facts only: no opinion, no advice, no "this meeting is important".
- Agenda: name the main business items (public hearings, votes, budget items, rezonings, appointments). Skip routine
  items (call to order, pledge, approval of prior minutes, adjournment) unless nothing else is on it.
- Minutes: say what was decided, with vote outcomes when stated.
Use specific names, places, dollar amounts and case numbers when the text gives them.

Flags (only those that clearly apply; none is fine):
- elections: the electoral board, registrar, polling places, precincts, redistricting, election officers or results
- budget: budget adoption or amendments, appropriations, tax rates, bonds, fees
- landuse: rezoning, special/conditional use permits, comprehensive plan, subdivisions, zoning ordinance changes
- schools: school board business, school construction or school funding
- appointments: naming or reappointing people to boards, commissions, authorities or committees. Not staff hiring,
  personnel policy, reorganizations or closed sessions on personnel.

The text may be cut off; summarize what is there and do not mention that it is cut off. Keep the summary under
400 characters. If it is not a meeting document, or has no readable content, set summary to "" and flags to []."""

SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "flags": {"type": "array", "items": {"type": "string", "enum": FLAGS}},
    },
    "required": ["summary", "flags"],
    "additionalProperties": False,
}


def todo(days_back, codes, limit, redo):
    q = f"""SELECT d.DocumentId, d.DocType, d.DocText, m.LocalityCode, s.LocalityName, m.Body, m.MeetingDate, m.Title
            FROM meet.Document d
            JOIN meet.Meeting m ON m.MeetingId = d.MeetingId
            JOIN boards.SourceInventory s ON s.LocalityCode = m.LocalityCode
            WHERE d.FetchStatus IN ('OK', 'HTML', 'Sparse')
              AND m.MeetingDate >= DATEADD(day, -{int(days_back)}, CAST(GETDATE() AS date))
              AND (d.AnalyzedOn IS NULL OR ? = 1)
            ORDER BY m.LocalityCode, m.MeetingDate DESC"""
    with collect.cn() as c:
        rows = c.cursor().execute(q, 1 if redo else 0).fetchall()
    by = defaultdict(list)
    for r in rows:
        if not codes or r.LocalityCode in codes:
            if not limit or len(by[r.LocalityCode]) < limit:
                by[r.LocalityCode].append(r)
    return [r for v in by.values() for r in v]


def analyze(client, r):
    """(DocumentId, summary, flags, usage) for one document; summary None on failure."""
    head = r.DocText[:HEAD_CHARS]
    cut = " (first part only)" if len(r.DocText) > HEAD_CHARS else ""
    user = (f"Locality: {r.LocalityName}\nBody: {r.Body}\nMeeting date: {r.MeetingDate}\n"
            f"Document: {r.DocType}{cut}\n\n<document>\n{head}\n</document>")
    try:
        resp = client.messages.create(
            model=MODEL, max_tokens=2048, system=SYSTEM,
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
            messages=[{"role": "user", "content": user}])
    except anthropic.APIStatusError as e:
        print(f"  doc {r.DocumentId}: API {e.status_code}: {str(e.message)[:100]}", flush=True)
        return r.DocumentId, None, None, None
    except anthropic.APIConnectionError as e:
        print(f"  doc {r.DocumentId}: connection error: {e}", flush=True)
        return r.DocumentId, None, None, None
    if resp.stop_reason != "end_turn":
        print(f"  doc {r.DocumentId}: stop_reason {resp.stop_reason}", flush=True)
        return r.DocumentId, None, None, resp.usage
    try:
        out = json.loads(next(b.text for b in resp.content if b.type == "text"))
    except (StopIteration, json.JSONDecodeError):
        print(f"  doc {r.DocumentId}: unreadable reply", flush=True)
        return r.DocumentId, None, None, resp.usage
    flags = [f for f in FLAGS if f in out.get("flags", [])]   # fixed order, no repeats
    return r.DocumentId, out["summary"].strip()[:2000], ",".join(flags), resp.usage


def log_usage(n_docs, n_ok, in_tok, out_tok):
    p_in, p_out = PRICING.get(MODEL, (0, 0))
    cost = in_tok / 1e6 * p_in + out_tok / 1e6 * p_out
    os.makedirs(os.path.dirname(USAGE_LOG), exist_ok=True)
    with open(USAGE_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": datetime.now().isoformat(timespec="seconds"), "script": "analyze", "model": MODEL,
                            "docs": n_docs, "ok": n_ok, "input_tokens": in_tok, "output_tokens": out_tok,
                            "est_cost_usd": round(cost, 4)}) + "\n")
    return cost


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--locality", nargs="*", default=[])
    ap.add_argument("--days-back", type=int, default=30)
    ap.add_argument("--limit", type=int, default=0, help="at most N files per locality (testing)")
    ap.add_argument("--redo", action="store_true", help="analyze again files that already have a summary")
    ap.add_argument("--dry-run", action="store_true", help="call the API and print; write nothing to the database")
    a = ap.parse_args()

    rows = todo(a.days_back, set(a.locality), a.limit, a.redo)
    print(f"{len(rows)} files to analyze with {MODEL}", flush=True)
    if not rows:
        return
    client = anthropic.Anthropic()
    with ThreadPoolExecutor(WORKERS) as ex:
        results = list(ex.map(lambda r: analyze(client, r), rows))

    in_tok = sum(u.input_tokens for *_, u in results if u)
    out_tok = sum(u.output_tokens for *_, u in results if u)
    ok = [(d, s, f) for d, s, f, _ in results if s is not None]
    meta = {r.DocumentId: r for r in rows}
    for d, s, f in ok:
        r = meta[d]
        print(f"\n[{r.LocalityCode}] {r.MeetingDate} {r.Body} - {r.DocType} (doc {d})  flags: {f or '-'}\n  {s or '(empty)'}")

    if not a.dry_run:
        with collect.cn() as c:
            cur = c.cursor()
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            for d, s, f in ok:
                cur.execute("UPDATE meet.Document SET Summary = ?, Flags = ?, AnalyzedOn = ? WHERE DocumentId = ?",
                            s, f or None, now, d)
            c.commit()
    cost = log_usage(len(rows), len(ok), in_tok, out_tok)
    print(f"\n{len(ok)} of {len(rows)} analyzed{' (dry run, nothing written)' if a.dry_run else ''}; "
          f"tokens in {in_tok:,} / out {out_tok:,}; est ${cost:.4f}")


if __name__ == "__main__":
    main()
