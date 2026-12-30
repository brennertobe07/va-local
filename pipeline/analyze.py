"""VA Local, phase 3: a short summary and topic flags for each fetched agenda / minutes file.

Picks meet.Document rows with text (FetchStatus OK, HTML, Sparse or OCR) that have not been analyzed yet, for meetings
from --days-back days ago onward (default 30). Sends the first HEAD_CHARS characters of each file: many Agenda
Center "agendas" are whole packets, and the agenda itself is at the front. One API call per file, JSON back
(summary + flags), written to Summary / Flags / AnalyzedOn. Token use and estimated cost go to logs\\usage.log.

    python pipeline\\analyze.py --locality 199 --dry-run   # call the API, print, write nothing
    python pipeline\\analyze.py --locality 199             # one locality
    python pipeline\\analyze.py                            # everything not yet analyzed

--appointments (phase 5): for files flagged "appointments" and not yet done (AppointmentsOn NULL), one more call that
lists each board-seat action the file states (vacancy, term ending, pending, appointed, reappointed, resigned) into
meet.Appointment. Appointments often sit deep in a packet, so it sends the first 4,000 chars plus windows around
appointment words (up to APPT_CHARS). No date limit; --redo replaces a file's rows.

    python pipeline\\analyze.py --appointments --dry-run   # print what it finds, write nothing
    python pipeline\\analyze.py --appointments

--issues (phase 6): for each analyzed file (non-empty Summary) not yet tagged (IssuesOn NULL), one more call that
lists up to 5 substantive local issues: a category (ISSUE_CATS), a short specific label, the stage and whether it is
major. Into meet.Issue; feeds the page's Issues view. Same first HEAD_CHARS as the summary. No date limit; --redo
replaces a file's rows.

    python pipeline\\analyze.py --issues --dry-run --limit 2   # print, write nothing
    python pipeline\\analyze.py --issues

--topics: each meet.Issue row without a Topic gets a 2-5 word reusable topic one level below its category (e.g.
"Cannabis retail zoning"), for the page's "Rising this month". Labels go in batches of TOPIC_BATCH per category with
the category's topics already in use, so names are reused. --limit N = N issues per category (testing).

    python pipeline\\analyze.py --topics --dry-run --limit 120
    python pipeline\\analyze.py --topics
    python pipeline\\analyze.py --topics --merge [--dry-run]   # fold duplicate names (after a backfill; now and then)
"""
import argparse, json, os, re, sys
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


APPT_CHARS = 40_000
ACTIONS = ["Vacancy", "TermEnding", "Pending", "Appointed", "Reappointed", "Resigned"]
APPT_WORDS = re.compile(r"appoint|vacanc|term(s)? (expir|end)|resign|unexpired term|serve (a|the) term", re.I)

APPT_SYSTEM = """You read Virginia local-government meeting documents and list appointments to citizen boards.

List one row per board seat action the text states, for boards, commissions, authorities and committees whose
members are appointed (Planning Commission, EDA, Board of Zoning Appeals, Social Services Board, library board,
CSB, Wetlands Board, advisory committees, regional authorities and the like). Actions:
- Vacancy: a seat is open or applicants are sought
- TermEnding: a member's term is ending or expiring and no outcome is stated
- Pending: an appointment or reappointment is on the agenda but the outcome is not stated
- Appointed: a new person was appointed (minutes, or a consent item naming the person)
- Reappointed: a sitting member was reappointed
- Resigned: a member resigned or was removed

Do not list: staff hiring or employee positions (county attorney, administrator, clerk, department heads), a board
electing its own chair or officers, elected offices, committee assignments of the governing body's own members,
or closed-session personnel matters that name no board. A closed session (or any item) on appointments to a named
board IS listed: Pending, person "". One row per seat: when a single item fills three seats
and names three people, give three rows.
Board: the board's proper name. person: the name exactly as written, or "" when none. district: magisterial
district, ward or seat type when stated, else "". term_end: as written, else "". detail: under 150 characters, plain
facts from the text. If there is nothing to list, return an empty list."""

APPT_SCHEMA = {
    "type": "object",
    "properties": {"appointments": {"type": "array", "items": {
        "type": "object",
        "properties": {"board": {"type": "string"}, "action": {"type": "string", "enum": ACTIONS},
                       "person": {"type": "string"}, "district": {"type": "string"},
                       "term_end": {"type": "string"}, "detail": {"type": "string"}},
        "required": ["board", "action", "person", "district", "term_end", "detail"],
        "additionalProperties": False}}},
    "required": ["appointments"],
    "additionalProperties": False,
}


ISSUE_CATS = ["Data centers", "Energy", "Housing", "Development and rezoning", "Schools", "Taxes and budget",
              "Water and sewer", "Transportation", "Public safety", "Elections and voting", "Broadband", "Cannabis",
              "Environment and parks", "Health and human services", "Economic development", "Agriculture and rural",
              "Government operations", "Other"]
STAGES = ["Public hearing", "Vote", "Decided", "Discussion", "Presentation"]

ISSUE_SYSTEM = """You list the substantive local issues in a Virginia local-government agenda or minutes.

Return 0-5 issues, most significant first. Skip routine items: approval of minutes, proclamations and recognitions,
consent-agenda bill lists, ordinary board appointments, officer elections, staff reports with no decision.
- category: the closest from the list. Rules:
  - Data centers: only when the text says "data center" (or names a known data center project). A rezoning to
    industrial, a warehouse or an unnamed "prospective business" is Development and rezoning or Economic development.
  - Energy: solar, battery storage, transmission lines, power plants, utility-scale energy.
  - Health and human services: social services, CSA/CPMT, health department, opioid or other settlements.
  - Taxes and budget: budget, appropriations, tax rates and tax ordinances (a cannabis tax is Cannabis).
- label: 4-12 words, specific: name the project, place, size or dollar amount when the text gives them
  (e.g. "Rezoning 420 acres on Route 29 for a data center campus"). Facts only, no opinion.
- stage: what happens at this meeting (Public hearing, Vote, Decided, Discussion, Presentation).
- major: true for a public hearing, a large or contested item (big money, large land, many residents affected) or a
  new local policy or ordinance; false otherwise. A closed session is never major.
If the file is not a meeting document or has nothing substantive, return an empty list."""

ISSUE_SCHEMA = {
    "type": "object",
    "properties": {"issues": {"type": "array", "items": {
        "type": "object",
        "properties": {"category": {"type": "string", "enum": ISSUE_CATS}, "label": {"type": "string"},
                       "stage": {"type": "string", "enum": STAGES}, "major": {"type": "boolean"}},
        "required": ["category", "label", "stage", "major"],
        "additionalProperties": False}}},
    "required": ["issues"],
    "additionalProperties": False,
}


def issue_todo(codes, limit, redo):
    q = """SELECT d.DocumentId, d.DocType, d.DocText, m.LocalityCode, s.LocalityName, m.Body, m.MeetingDate, m.Title
           FROM meet.Document d
           JOIN meet.Meeting m ON m.MeetingId = d.MeetingId
           JOIN boards.SourceInventory s ON s.LocalityCode = m.LocalityCode
           WHERE d.Summary IS NOT NULL AND d.Summary <> '' AND d.DocText IS NOT NULL
             AND (d.IssuesOn IS NULL OR ? = 1)
           ORDER BY m.LocalityCode, m.MeetingDate DESC"""
    with collect.cn() as c:
        rows = c.cursor().execute(q, 1 if redo else 0).fetchall()
    by = defaultdict(list)
    for r in rows:
        if (not codes or r.LocalityCode in codes) and (not limit or len(by[r.LocalityCode]) < limit):
            by[r.LocalityCode].append(r)
    return [r for v in by.values() for r in v]


def extract_issues(client, r):
    """(DocumentId, issues, usage) for one document; issues None on failure."""
    head = r.DocText[:HEAD_CHARS]
    cut = " (first part only)" if len(r.DocText) > HEAD_CHARS else ""
    user = (f"Locality: {r.LocalityName}\nBody: {r.Body}\nMeeting date: {r.MeetingDate}\n"
            f"Document: {r.DocType}{cut}\n\n<document>\n{head}\n</document>")
    try:
        resp = client.messages.create(
            model=MODEL, max_tokens=1500, system=ISSUE_SYSTEM,
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": ISSUE_SCHEMA}},
            messages=[{"role": "user", "content": user}])
    except (anthropic.APIStatusError, anthropic.APIConnectionError) as e:
        print(f"  doc {r.DocumentId}: {type(e).__name__}: {str(e)[:100]}", flush=True)
        return r.DocumentId, None, None
    if resp.stop_reason != "end_turn":
        print(f"  doc {r.DocumentId}: stop_reason {resp.stop_reason}", flush=True)
        return r.DocumentId, None, resp.usage
    try:
        out = json.loads(next(b.text for b in resp.content if b.type == "text"))["issues"]
    except (StopIteration, json.JSONDecodeError, KeyError):
        print(f"  doc {r.DocumentId}: unreadable reply", flush=True)
        return r.DocumentId, None, resp.usage
    rows = [dict(category=i["category"], label=" ".join(str(i["label"]).split())[:200], stage=i["stage"],
                 major=bool(i["major"]))
            for i in out if i.get("category") in ISSUE_CATS and i.get("stage") in STAGES
            and str(i.get("label", "")).strip()]
    return r.DocumentId, rows[:5], resp.usage


def run_issues(a):
    rows = issue_todo(set(a.locality), a.limit, a.redo)
    print(f"{len(rows)} analyzed files to tag for issues with {MODEL}", flush=True)
    if not rows:
        return
    client = anthropic.Anthropic()
    with ThreadPoolExecutor(WORKERS) as ex:
        results = list(ex.map(lambda r: extract_issues(client, r), rows))
    in_tok = sum(u.input_tokens for *_, u in results if u)
    out_tok = sum(u.output_tokens for *_, u in results if u)
    ok = [(d, x) for d, x, _ in results if x is not None]
    meta = {r.DocumentId: r for r in rows}
    if a.dry_run or len(ok) <= 20:
        for d, x in ok:
            r = meta[d]
            print(f"\n[{r.LocalityCode}] {r.MeetingDate} {r.Body} - {r.DocType} (doc {d}): {len(x)} issues")
            for t in x:
                print(f"  {'MAJOR' if t['major'] else '     '} {t['category']:<26} {t['stage']:<14} {t['label']}")
    if not a.dry_run:
        with collect.cn() as c:
            cur = c.cursor()
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            for d, x in ok:
                cur.execute("DELETE meet.Issue WHERE DocumentId = ?", d)
                for n, t in enumerate(x, 1):
                    cur.execute("""INSERT meet.Issue (DocumentId, LocalityCode, Rank, Category, Label, Stage, Major,
                                   ExtractedOn) VALUES (?,?,?,?,?,?,?,?)""",
                                d, meta[d].LocalityCode, n, t["category"], t["label"], t["stage"], int(t["major"]), now)
                cur.execute("UPDATE meet.Document SET IssuesOn = ? WHERE DocumentId = ?", now, d)
            c.commit()
    cost = log_usage(len(rows), len(ok), in_tok, out_tok, "analyze --issues")
    n = sum(len(x) for _, x in ok)
    print(f"\n{len(ok)} of {len(rows)} tagged, {n} issues{' (dry run, nothing written)' if a.dry_run else ''}; "
          f"tokens in {in_tok:,} / out {out_tok:,}; est ${cost:.4f}")


def appt_text(text):
    """The first 4,000 chars plus 1,500-char windows around appointment words, merged, up to APPT_CHARS."""
    if len(text) <= APPT_CHARS:
        return text
    spans = [(0, 4000)]
    for m in APPT_WORDS.finditer(text):
        a, b = max(0, m.start() - 500), min(len(text), m.start() + 1000)
        if a <= spans[-1][1]:
            spans[-1] = (spans[-1][0], max(spans[-1][1], b))
        else:
            spans.append((a, b))
    out, n = [], 0
    for a, b in spans:
        if n + (b - a) > APPT_CHARS:
            b = a + APPT_CHARS - n
        out.append(text[a:b])
        n += b - a
        if n >= APPT_CHARS:
            break
    return "\n[...]\n".join(out)


def appt_todo(codes, limit, redo):
    q = """SELECT d.DocumentId, d.DocType, d.DocText, m.LocalityCode, s.LocalityName, m.Body, m.MeetingDate, m.Title
           FROM meet.Document d
           JOIN meet.Meeting m ON m.MeetingId = d.MeetingId
           JOIN boards.SourceInventory s ON s.LocalityCode = m.LocalityCode
           WHERE d.Flags LIKE '%appointments%' AND d.DocText IS NOT NULL
             AND (d.AppointmentsOn IS NULL OR ? = 1)
           ORDER BY m.LocalityCode, m.MeetingDate DESC"""
    with collect.cn() as c:
        rows = c.cursor().execute(q, 1 if redo else 0).fetchall()
    by = defaultdict(list)
    for r in rows:
        if (not codes or r.LocalityCode in codes) and (not limit or len(by[r.LocalityCode]) < limit):
            by[r.LocalityCode].append(r)
    return [r for v in by.values() for r in v]


def extract_appts(client, r):
    """(DocumentId, rows, usage) for one document; rows None on failure."""
    user = (f"Locality: {r.LocalityName}\nBody: {r.Body}\nMeeting date: {r.MeetingDate}\nDocument: {r.DocType}\n\n"
            f"<document>\n{appt_text(r.DocText)}\n</document>")
    try:
        resp = client.messages.create(
            model=MODEL, max_tokens=16000, system=APPT_SYSTEM,   # annual reorganization minutes list dozens of seats
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": APPT_SCHEMA}},
            messages=[{"role": "user", "content": user}])
    except (anthropic.APIStatusError, anthropic.APIConnectionError) as e:
        print(f"  doc {r.DocumentId}: {type(e).__name__}: {str(e)[:100]}", flush=True)
        return r.DocumentId, None, None
    if resp.stop_reason != "end_turn":
        print(f"  doc {r.DocumentId}: stop_reason {resp.stop_reason}", flush=True)
        return r.DocumentId, None, resp.usage
    try:
        out = json.loads(next(b.text for b in resp.content if b.type == "text"))["appointments"]
    except (StopIteration, json.JSONDecodeError, KeyError):
        print(f"  doc {r.DocumentId}: unreadable reply", flush=True)
        return r.DocumentId, None, resp.usage
    clean = lambda v, n: (" ".join(str(v).split())[:n] or None)
    rows = [dict(board=clean(a["board"], 200), action=a["action"], person=clean(a["person"], 150),
                 district=clean(a["district"], 100), term_end=clean(a["term_end"], 40), detail=clean(a["detail"], 400))
            for a in out if a.get("action") in ACTIONS and clean(a.get("board", ""), 200)]
    return r.DocumentId, rows, resp.usage


def run_appointments(a):
    rows = appt_todo(set(a.locality), a.limit, a.redo)
    print(f"{len(rows)} flagged files to read for appointments with {MODEL}", flush=True)
    if not rows:
        return
    client = anthropic.Anthropic()
    with ThreadPoolExecutor(WORKERS) as ex:
        results = list(ex.map(lambda r: extract_appts(client, r), rows))
    in_tok = sum(u.input_tokens for *_, u in results if u)
    out_tok = sum(u.output_tokens for *_, u in results if u)
    ok = [(d, x) for d, x, _ in results if x is not None]
    meta = {r.DocumentId: r for r in rows}
    for d, x in ok:
        r = meta[d]
        print(f"\n[{r.LocalityCode}] {r.MeetingDate} {r.Body} - {r.DocType} (doc {d}): {len(x)} rows")
        for t in x:
            print(f"  {t['action']:<11} {t['board']} | {t['person'] or '-'} | {t['district'] or '-'} | "
                  f"{t['term_end'] or '-'} | {t['detail'] or ''}")
    if not a.dry_run:
        with collect.cn() as c:
            cur = c.cursor()
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            for d, x in ok:
                cur.execute("DELETE meet.Appointment WHERE DocumentId = ?", d)
                for t in x:
                    cur.execute("""INSERT meet.Appointment (DocumentId, LocalityCode, Board, Action, PersonName, District,
                                   TermEnd, Detail, ExtractedOn) VALUES (?,?,?,?,?,?,?,?,?)""",
                                d, meta[d].LocalityCode, t["board"], t["action"], t["person"], t["district"],
                                t["term_end"], t["detail"], now)
                cur.execute("UPDATE meet.Document SET AppointmentsOn = ? WHERE DocumentId = ?", now, d)
            c.commit()
    cost = log_usage(len(rows), len(ok), in_tok, out_tok, "analyze --appointments")
    n = sum(len(x) for _, x in ok)
    print(f"\n{len(ok)} of {len(rows)} read, {n} appointment rows{' (dry run, nothing written)' if a.dry_run else ''}; "
          f"tokens in {in_tok:,} / out {out_tok:,}; est ${cost:.4f}")


def todo(days_back, codes, limit, redo):
    q = f"""SELECT d.DocumentId, d.DocType, d.DocText, m.LocalityCode, s.LocalityName, m.Body, m.MeetingDate, m.Title
            FROM meet.Document d
            JOIN meet.Meeting m ON m.MeetingId = d.MeetingId
            JOIN boards.SourceInventory s ON s.LocalityCode = m.LocalityCode
            WHERE d.FetchStatus IN ('OK', 'HTML', 'Sparse', 'OCR')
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


TOPIC_BATCH = 120     # issue labels per call
TOPIC_VOCAB = 250     # existing topics (most used first) shown to the model, per category

TOPIC_SYSTEM = """You group Virginia local-government issues into short, reusable topics so they can be counted across
localities and months.

You get one category, the topics already in use in it (with how many issues each has), and a list of issue labels
(id: label). Give every id one topic.
- Reuse an existing topic whenever it fits. Make a new one only for something genuinely different.
- Never make a near-synonym of a topic in use ("Broadband buildout progress update" when "Broadband project status
  update" exists): use the existing one. Status updates and briefings on one subject share one topic.
- A topic is 2-5 words, Title-case first word only, generic across places: no locality, project, company, person,
  road, acreage or dollar amount. E.g. "Cannabis retail zoning", "Battery storage ordinance", "Solar facility permits",
  "School construction funding", "Real estate tax rate", "Short-term rental rules", "Opioid settlement funds".
- As specific as it can be while still likely to recur elsewhere: "Data center rezoning", not "Data centers" or
  "Rezoning for Project X"."""

TOPIC_SCHEMA = {
    "type": "object",
    "properties": {"topics": {"type": "array", "items": {
        "type": "object",
        "properties": {"id": {"type": "integer"}, "topic": {"type": "string"}},
        "required": ["id", "topic"],
        "additionalProperties": False}}},
    "required": ["topics"],
    "additionalProperties": False,
}


def topic_vocab(cur, cat):
    return cur.execute(f"""SELECT TOP {TOPIC_VOCAB} Topic, COUNT(*) n FROM meet.Issue
                           WHERE Category = ? AND Topic IS NOT NULL GROUP BY Topic ORDER BY n DESC, Topic""",
                       cat).fetchall()


def tag_topics(client, cat, batch, vocab):
    """({IssueId: topic}, usage) for one batch of one category; {} on failure."""
    known = "\n".join(f"- {t} ({n})" for t, n in vocab) or "(none yet)"
    labels = "\n".join(f"{r.IssueId}: {r.Label}" for r in batch)
    user = f"Category: {cat}\n\nTopics in use:\n{known}\n\nIssues:\n{labels}"
    try:
        resp = client.messages.create(
            model=MODEL, max_tokens=16000, system=TOPIC_SYSTEM,
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": TOPIC_SCHEMA}},
            messages=[{"role": "user", "content": user}])
    except (anthropic.APIStatusError, anthropic.APIConnectionError) as e:
        print(f"  {cat}: {type(e).__name__}: {str(e)[:100]}", flush=True)
        return {}, None
    if resp.stop_reason != "end_turn":
        print(f"  {cat}: stop_reason {resp.stop_reason}", flush=True)
        return {}, resp.usage
    try:
        out = json.loads(next(b.text for b in resp.content if b.type == "text"))["topics"]
    except (StopIteration, json.JSONDecodeError, KeyError):
        print(f"  {cat}: unreadable reply", flush=True)
        return {}, resp.usage
    ids = {r.IssueId for r in batch}
    got = {}
    for t in out:
        topic = " ".join(str(t.get("topic", "")).split())[:80]
        if t.get("id") in ids and topic:
            got[t["id"]] = topic[0].upper() + topic[1:]
    return got, resp.usage


MERGE_SYSTEM = """You clean up the topic names used to group Virginia local-government issues, so the same subject
is always counted under one name.

You get one category's topics (with issue counts) and the most-used topics across all categories. Find topics in this
category that mean the same thing as another topic (in this category or in the all-categories list) and map each to
the one to keep: usually the most-used, clearest name. Word-order variants, synonyms, "update/briefing/status" variants
and narrower-but-same-subject names are duplicates ("Retail cannabis zoning" -> "Cannabis retail zoning").
Different subjects are not ("Real estate tax rate" vs "Personal property tax rate"). Leave out topics that stay as they
are. Only map to a name that appears in one of the two lists."""

MERGE_SCHEMA = {
    "type": "object",
    "properties": {"merges": {"type": "array", "items": {
        "type": "object",
        "properties": {"from": {"type": "string"}, "to": {"type": "string"}},
        "required": ["from", "to"],
        "additionalProperties": False}}},
    "required": ["merges"],
    "additionalProperties": False,
}


def run_merge(a):
    """--topics --merge: fold duplicate topic names into one. Categories run largest first and one at a time, so smaller
    categories map onto names the larger ones settled. Run after a backfill (names drift while a big run invents them)
    and now and then after; the daily run only adds a handful."""
    client = anthropic.Anthropic()
    with collect.cn() as c:
        cur = c.cursor()
        cats = [r.Category for r in cur.execute("""SELECT Category FROM meet.Issue WHERE Topic IS NOT NULL
                                                   GROUP BY Category ORDER BY COUNT(*) DESC""").fetchall()]
        in_tok = out_tok = n_map = n_rows = 0
        for cat in cats:
            mine = cur.execute("""SELECT Topic, COUNT(*) n FROM meet.Issue WHERE Category = ? AND Topic IS NOT NULL
                                  GROUP BY Topic ORDER BY n DESC, Topic""", cat).fetchall()
            top = cur.execute("""SELECT TOP 400 Topic, COUNT(*) n FROM meet.Issue WHERE Topic IS NOT NULL
                                 GROUP BY Topic ORDER BY n DESC, Topic""").fetchall()
            names = {t for t, _ in mine} | {t for t, _ in top}
            user = (f"Category: {cat}\n\nThis category's topics:\n" + "\n".join(f"- {t} ({n})" for t, n in mine)
                    + "\n\nMost-used topics, all categories:\n" + "\n".join(f"- {t} ({n})" for t, n in top))
            try:
                resp = client.messages.create(
                    model=MODEL, max_tokens=16000, system=MERGE_SYSTEM,
                    output_config={"effort": "low", "format": {"type": "json_schema", "schema": MERGE_SCHEMA}},
                    messages=[{"role": "user", "content": user}])
                out = json.loads(next(b.text for b in resp.content if b.type == "text"))["merges"]
            except (anthropic.APIStatusError, anthropic.APIConnectionError, StopIteration, json.JSONDecodeError,
                    KeyError) as e:
                print(f"  {cat}: {type(e).__name__}", flush=True)
                continue
            in_tok += resp.usage.input_tokens
            out_tok += resp.usage.output_tokens
            have = {t for t, _ in mine}
            maps = {m["from"]: m["to"] for m in out
                    if m["from"] in have and m["to"] in names and m["from"] != m["to"]}
            for f in list(maps):                      # no chains or loops: follow to the end, drop cycles
                seen, t = {f}, maps[f]
                while t in maps and t not in seen:
                    seen.add(t)
                    t = maps[t]
                maps[f] = t
            maps = {f: t for f, t in maps.items() if f != t}
            rows = sum(n for t, n in mine if t in maps)
            if a.dry_run:
                for f, t in sorted(maps.items(), key=lambda x: x[1]):
                    print(f"    {f}  ->  {t}")
            else:
                cur.executemany("UPDATE meet.Issue SET Topic = ? WHERE Category = ? AND Topic = ?",
                                [(t, cat, f) for f, t in maps.items()])
                c.commit()
            n_map += len(maps)
            n_rows += rows
            print(f"  {cat:<28} {len(mine):>4} topics: {len(maps)} merged ({rows} issues)", flush=True)
    cost = log_usage(len(cats), len(cats), in_tok, out_tok, "analyze --topics --merge")
    print(f"\n{n_map} names merged, {n_rows} issues renamed{' (dry run, nothing written)' if a.dry_run else ''}; "
          f"tokens in {in_tok:,} / out {out_tok:,}; est ${cost:.4f}")


def run_topics(a):
    """One category per worker; batches inside a category run in order, so each sees the topics the last one made."""
    if a.merge:
        return run_merge(a)
    codes = set(a.locality)
    with collect.cn() as c:
        rows = c.cursor().execute("""SELECT IssueId, LocalityCode, Category, Label FROM meet.Issue
                                     WHERE Topic IS NULL OR ? = 1 ORDER BY Category, IssueId""",
                                  1 if a.redo else 0).fetchall()
    rows = [r for r in rows if not codes or r.LocalityCode in codes]
    by = defaultdict(list)
    for r in rows:
        by[r.Category].append(r)
    if a.limit:
        by = {k: v[:a.limit] for k, v in by.items()}
    n_all = sum(len(v) for v in by.values())
    print(f"{n_all} issues in {len(by)} categories to give a topic with {MODEL}", flush=True)
    if not n_all:
        return
    client = anthropic.Anthropic()

    def one_cat(cat):
        got, usage, seen = {}, [], defaultdict(int)
        items = by[cat]
        with collect.cn() as c:
            cur = c.cursor()
            for i in range(0, len(items), TOPIC_BATCH):
                vocab = topic_vocab(cur, cat)
                if a.dry_run:                         # nothing written, so carry this run's topics forward by hand
                    have = dict(vocab)
                    for t, n in seen.items():
                        have[t] = have.get(t, 0) + n
                    vocab = sorted(have.items(), key=lambda x: -x[1])[:TOPIC_VOCAB]
                batch = items[i:i + TOPIC_BATCH]
                g, u = tag_topics(client, cat, batch, vocab)
                usage.append(u)
                got.update(g)
                for t in g.values():
                    seen[t] += 1
                if not a.dry_run and g:
                    cur.executemany("UPDATE meet.Issue SET Topic = ? WHERE IssueId = ?",
                                    [(t, k) for k, t in g.items()])
                    c.commit()
        print(f"  {cat:<28} {len(got):>5} of {len(items):<5} -> {len(seen)} topics", flush=True)
        return cat, got, seen, usage

    with ThreadPoolExecutor(WORKERS) as ex:
        results = list(ex.map(one_cat, sorted(by, key=lambda k: -len(by[k]))))
    us = [u for *_, uu in results for u in uu if u]
    in_tok, out_tok = sum(u.input_tokens for u in us), sum(u.output_tokens for u in us)
    n_ok = sum(len(g) for _, g, _, _ in results)
    if a.dry_run:
        for cat, _, seen, _ in results:
            print(f"\n{cat}:")
            for t, n in sorted(seen.items(), key=lambda x: -x[1])[:15]:
                print(f"  {n:>4}  {t}")
    cost = log_usage(n_all, n_ok, in_tok, out_tok, "analyze --topics")
    print(f"\n{n_ok} of {n_all} given a topic{' (dry run, nothing written)' if a.dry_run else ''}; "
          f"tokens in {in_tok:,} / out {out_tok:,}; est ${cost:.4f}")


def log_usage(n_docs, n_ok, in_tok, out_tok, script="analyze"):
    p_in, p_out = PRICING.get(MODEL, (0, 0))
    cost = in_tok / 1e6 * p_in + out_tok / 1e6 * p_out
    os.makedirs(os.path.dirname(USAGE_LOG), exist_ok=True)
    with open(USAGE_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": datetime.now().isoformat(timespec="seconds"), "script": script, "model": MODEL,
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
    ap.add_argument("--appointments", action="store_true", help="list board appointments from flagged files (phase 5)")
    ap.add_argument("--issues", action="store_true", help="tag local issues on analyzed files (phase 6)")
    ap.add_argument("--topics", action="store_true", help="give each issue a short reusable topic (Rising this month)")
    ap.add_argument("--merge", action="store_true", help="with --topics: fold duplicate topic names into one")
    a = ap.parse_args()
    if a.topics:
        return run_topics(a)
    if a.appointments:
        return run_appointments(a)
    if a.issues:
        return run_issues(a)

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
