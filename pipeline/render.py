"""VA Local, phase 4: render index.html (repo root, served by GitHub Pages) from meet.Meeting / meet.Document.

Meetings from --days-back days ago (default 30) to --days-ahead days ahead (default 60). One entry per meeting with
its file links, the summary (minutes preferred over agenda; an agenda whose text repeats another one in the same
locality is shown once) and the flags of all its files. Meetings data embedded as JSON; the Issues view's
data (issues, board openings, Rising this month) goes in issues.json beside the page, loaded when that view opens
(2026-12-29: the page was 1.7 MB, 70% of it issues). No API calls.

Phase 6: the Issues view. meet.Issue rows for meetings in the last --issue-days days (default 90) and ahead, with
near-identical items in one locality + category merged (joint agendas repeat items; the newest is kept), and each
item's "shared" count: how many other localities have a similar label. Board seats open or opening per locality
(meet.Appointment, board names and counts only) for the locality brief. "Rising this month" (load_rising): topics
(meet.Issue.Topic) in a larger share of reporting localities in the last 30 days than the prior three months' average.

    python pipeline\\render.py
    python pipeline\\render.py --out C:\\somewhere\\index.html
"""
import argparse, json, os, sys
import re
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


STOP = set("a an the of for and to on in at by with from about into over under its this that new county city town "
           "public hearing recommended recommendation award approval approve update proposed request".split())


GENERIC = set("rezoning rezone acres acre road drive route street zoning text amendment amendments ordinance budget "
              "fy26 fy27 fy28 plan comprehensive permit conditional special use district property homes lots".split())


def words(s):
    return {w for w in re.sub(r"[^a-z0-9 ]", " ", s.lower()).split() if w not in STOP and len(w) > 2}


def similar(a, b):
    return len(a & b) / max(1, min(len(a), len(b))) >= 0.5


def load_issues(issue_days, days_ahead):
    q = f"""SELECT i.LocalityCode, s.LocalityName, i.Category, i.Label, i.Stage, i.Major, i.Rank, m.MeetingDate,
                   m.Body, m.MeetingId, d.DocType, d.Url
            FROM meet.Issue i
            JOIN meet.Document d ON d.DocumentId = i.DocumentId
            JOIN meet.Meeting m ON m.MeetingId = d.MeetingId
            JOIN boards.SourceInventory s ON s.LocalityCode = i.LocalityCode
            WHERE m.MeetingDate BETWEEN DATEADD(day, -{int(issue_days)}, CAST(GETDATE() AS date))
                                    AND DATEADD(day, {int(days_ahead)}, CAST(GETDATE() AS date))
            ORDER BY m.MeetingDate DESC, CASE d.DocType WHEN 'Minutes' THEN 0 ELSE 1 END, i.Rank"""
    with collect.cn() as c:
        rows = c.cursor().execute(q).fetchall()
    items = []
    for r in rows:                                        # newest first, so the newest of near-duplicates is kept
        w = words(r.Label)
        loc = place(r.LocalityCode, r.LocalityName)
        if any(o["loc"] == loc and o["cat"] == r.Category and similar(w, o["_w"]) for o in items):
            continue
        items.append({"loc": loc, "cat": r.Category, "label": r.Label, "stage": r.Stage, "major": bool(r.Major),
                      "date": str(r.MeetingDate)[:10], "body": r.Body, "mid": r.MeetingId, "dt": r.DocType,
                      "u": r.Url, "_w": w})
    for it in items:                                      # other localities with a similar label (e.g. a statewide settlement)
        it["shared"] = len({o["loc"] for o in items if o["loc"] != it["loc"] and o["cat"] == it["cat"]
                            and len((it["_w"] & o["_w"]) - GENERIC) >= 3 and similar(it["_w"], o["_w"])})
    same = lambda x, y: (x["cat"] == y["cat"] and len((x["_w"] & y["_w"]) - GENERIC) >= 3 and similar(x["_w"], y["_w"]))
    cand = [i for i, it in enumerate(items) if it["shared"] >= 2]
    parent = {i: i for i in cand}                         # connected components: similar labels chain into one group
    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for x in cand:
        for y in cand:
            if x < y and same(items[x], items[y]):
                parent[root(x)] = root(y)
    comps = defaultdict(list)
    for i in cand:
        comps[root(i)].append(i)
    for n, (_, members) in enumerate(sorted(comps.items()), 1):
        if len({items[i]["loc"] for i in members}) >= 3:
            for i in members:
                items[i]["grp"] = n
    for it in items:
        del it["_w"]
    return items


RISE_TOP = 10          # topics shown
RISE_MIN_NOW = 3       # localities this month a topic needs
RISE_LIFT = 1.5        # this month's share of reporting localities vs the prior three months' average share
CYCLE = re.compile(r"budget|capital improvement|audit|tax rate|compensation|meeting schedule|organizational|"
                   r"holiday|legislative (agenda|priorities)|fiscal year", re.I)   # come round every year


def load_rising(days_ahead):
    """Topics (meet.Issue.Topic) raised in more localities in the last 30 days (and posted agendas ahead) than usual.
    Block 0 = the last 30 days + ahead; blocks 1-3 = the three 30-day blocks before. A topic's share in a block =
    localities with it / localities with any tagged issue in that block, so a slow month (holidays, fewer meetings)
    doesn't read as a drop. Rising = at least RISE_MIN_NOW localities now, 2 more than the prior average, and RISE_LIFT
    times the prior average share. Also an up/down mark per category on the same measure."""
    q = f"""SELECT i.Topic, i.Category, i.LocalityCode, s.LocalityName, i.Label, i.Stage, i.Major, m.MeetingDate,
                   d.DocType, d.Url
            FROM meet.Issue i
            JOIN meet.Document d ON d.DocumentId = i.DocumentId
            JOIN meet.Meeting m ON m.MeetingId = d.MeetingId
            JOIN boards.SourceInventory s ON s.LocalityCode = i.LocalityCode
            WHERE i.Topic IS NOT NULL
              AND m.MeetingDate > DATEADD(day, -120, CAST(GETDATE() AS date))
              AND m.MeetingDate <= DATEADD(day, {int(days_ahead)}, CAST(GETDATE() AS date))
            ORDER BY m.MeetingDate DESC, CASE d.DocType WHEN 'Minutes' THEN 0 ELSE 1 END, i.Rank"""
    with collect.cn() as c:
        rows = c.cursor().execute(q).fetchall()
    today = date.today()
    blk = lambda d: 0 if (today - d).days < 30 else min(3, ((today - d).days - 30) // 30 + 1)
    den = defaultdict(set)                                   # block -> localities reporting
    topic = defaultdict(lambda: defaultdict(set))            # topic -> block -> localities
    cat = defaultdict(lambda: defaultdict(set))              # category -> block -> localities
    tcat = defaultdict(lambda: defaultdict(int))             # topic -> category -> issues (its main category)
    ex = defaultdict(dict)                                   # topic -> locality -> newest item this month
    for r in rows:
        d = r.MeetingDate if isinstance(r.MeetingDate, date) else date.fromisoformat(str(r.MeetingDate)[:10])
        b, loc = blk(d), place(r.LocalityCode, r.LocalityName)
        den[b].add(loc)
        topic[r.Topic][b].add(loc)
        cat[r.Category][b].add(loc)
        tcat[r.Topic][r.Category] += 1
        if b == 0 and loc not in ex[r.Topic]:
            ex[r.Topic][loc] = {"loc": loc, "label": r.Label, "stage": r.Stage, "major": bool(r.Major),
                                "date": str(d), "dt": r.DocType, "u": r.Url}
    share = lambda m, b: len(m[b]) / max(1, len(den[b]))

    def measure(m):
        now, prior = share(m, 0), sum(share(m, b) for b in (1, 2, 3)) / 3
        return now, prior, sum(len(m[b]) for b in (1, 2, 3)) / 3

    out = []
    for t, m in topic.items():
        now, prior, prior_k = measure(m)
        k = len(m[0])
        if k >= RISE_MIN_NOW and k >= prior_k + 2 and (prior == 0 or now / prior >= RISE_LIFT):
            locs = sorted(ex[t].values(), key=lambda i: (i["date"] <= str(today), not i["major"], i["loc"]))
            out.append({"topic": t, "cat": max(tcat[t], key=tcat[t].get), "now": k, "prior": round(prior_k, 1),
                        "lift": round(now / prior, 1) if prior else None, "gain": now - prior,
                        "cycle": bool(CYCLE.search(t)), "ahead": sum(i["date"] > str(today) for i in locs),
                        "items": locs})
    out.sort(key=lambda x: -x["gain"])
    cats = {}
    for c_, m in cat.items():
        now, prior, _ = measure(m)
        cats[c_] = {"now": round(now, 3), "prior": round(prior, 3),
                    "dir": 1 if prior and now / prior >= 1.25 else -1 if prior and now / prior <= 0.8 else 0}
    for x in out:
        del x["gain"]
    return {"topics": out[:RISE_TOP], "cats": cats, "reporting": len(den[0]),
            "reportingPrior": round(sum(len(den[b]) for b in (1, 2, 3)) / 3)}


ISSUE_FIELDS = ["loc", "cat", "label", "stage", "major", "date", "body", "dt", "u", "shared", "grp"]
ISSUE_TABLES = ["loc", "cat", "stage", "body", "dt", "u"]   # repeated strings: stored once, rows hold an index


def pack_issues(items):
    """Issues as {"f": field names, "t": {field: [distinct values]}, "r": [[...], ...]}: repeated strings (locality,
    category, body, document URL...) stored once. The page unpacks it into the same objects (template unpack())."""
    tables = {f: [] for f in ISSUE_TABLES}
    idx = {f: {} for f in ISSUE_TABLES}
    rows = []
    for it in items:
        row = []
        for f in ISSUE_FIELDS:
            v = it.get(f)
            if f in idx:
                if v not in idx[f]:
                    idx[f][v] = len(tables[f])
                    tables[f].append(v)
                v = idx[f][v]
            elif f == "major":
                v = 1 if v else 0
            row.append(v)
        while row and row[-1] is None:                       # grp is set only on shared groups
            row.pop()
        rows.append(row)
    return {"f": ISSUE_FIELDS, "t": tables, "r": rows}


DIST_MIN = 100   # voters a locality needs in a district to count as in it (drops address slivers)


def load_districts():
    """{"CD 2": [[locality, part], ...], "SD 6": ..., "HD 100": ...} from meet.LocalityDistrict (registered voters per
    locality x CD x SD x HD, built from the registrar's own district fields in Voter.dbo.RVL; sql/02_locality_district.sql).
    The refresh procedure rebuilds it only after a new monthly RVL load. A locality is in a district when DIST_MIN or
    more of its registered voters are; part = 1 when it also has voters elsewhere."""
    q = """WITH v AS (
               SELECT LocalityCode, d.Kind, d.Num, SUM(Voters) AS n
               FROM meet.LocalityDistrict
               CROSS APPLY (VALUES ('CD', CD), ('SD', SD), ('HD', HD)) d(Kind, Num)
               GROUP BY LocalityCode, d.Kind, d.Num)
           SELECT v.Kind, v.Num, v.LocalityCode AS Code, s.LocalityName, v.n,
                  SUM(v.n) OVER (PARTITION BY v.LocalityCode, v.Kind) AS tot
           FROM v JOIN boards.SourceInventory s ON s.LocalityCode = v.LocalityCode"""
    with collect.cn() as c:
        cur = c.cursor()
        cur.execute("EXEC meet.usp_LocalityDistrict_Refresh")
        c.commit()
        rows = [r for r in cur.execute(q).fetchall() if r.n >= DIST_MIN]
    out = defaultdict(list)
    for r in sorted(rows, key=lambda r: (r.Kind, r.Num, r.LocalityName)):
        out[f"{r.Kind} {r.Num}"].append([place(r.Code, r.LocalityName), 1 if r.n < r.tot - DIST_MIN else 0])
    return dict(out)


def load_openings():
    """{locality: [[board, seats, statuses], ...]} from meet.Appointment: open / opening seats, no names."""
    q = """SELECT a.LocalityCode, s.LocalityName, a.Board, a.Action, a.District
           FROM meet.Appointment a JOIN boards.SourceInventory s ON s.LocalityCode = a.LocalityCode
           WHERE a.Action IN ('Vacancy', 'Resigned', 'TermEnding', 'Pending')"""
    with collect.cn() as c:
        rows = c.cursor().execute(q).fetchall()
    label = {"Vacancy": "open", "Resigned": "open", "TermEnding": "term ending", "Pending": "appointment on agenda"}
    seats = defaultdict(lambda: defaultdict(set))
    for r in rows:
        m = re.match(r"^\s*([A-Z&]{2,8})\s*\((.+)\)\s*$", r.Board)
        board = " ".join((m.group(2) if m else r.Board).split())
        dist = re.sub(r"[^a-z0-9]", "", (r.District or "").lower()).replace("district", "") or f"_{r.Action}"
        seats[place(r.LocalityCode, r.LocalityName)][board].add((dist, label[r.Action]))
    return {loc: [[b, len({d for d, _ in v}), sorted({st for _, st in v})] for b, v in sorted(bs.items())]
            for loc, bs in seats.items()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days-back", type=int, default=30)
    ap.add_argument("--days-ahead", type=int, default=60)
    ap.add_argument("--issue-days", type=int, default=90, help="Issues view: meetings this many days back")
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
    issues = load_issues(a.issue_days, a.days_ahead)
    meta["issueDays"] = a.issue_days
    rising = load_rising(a.days_ahead)
    js = lambda v: json.dumps(v, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    # The Issues view's data goes in issues.json next to the page, fetched when that view opens (or once the page is
    # idle), so the Meetings view doesn't wait for it. META carries what the page needs before then.
    meta["issueLocs"] = sorted({i["loc"] for i in issues})
    meta["issuesV"] = datetime.now().strftime("%Y%m%d%H%M")    # cache-buster for issues.json
    side = {"issues": pack_issues(issues), "open": load_openings(), "rising": rising}
    side_path = os.path.join(os.path.dirname(os.path.abspath(a.out)), "issues.json")
    html = (html.replace("__ROWS__", data).replace("__META__", json.dumps(meta, ensure_ascii=False))
                .replace("__DIST__", js(load_districts())))
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    with open(side_path, "w", encoding="utf-8", newline="\n") as f:   # first, so a page never points at a missing file
        f.write(js(side))
    with open(a.out, "w", encoding="utf-8", newline="\n") as f:
        f.write(html)
    with_sum = sum(1 for m in items if m["sum"])
    print(f"{len(items)} meetings ({with_sum} with summaries) from {n_loc} localities, {len(issues)} issues, "
          f"{len(rising['topics'])} rising topics -> {a.out} ({len(html):,} bytes) + issues.json "
          f"({os.path.getsize(side_path):,} bytes)")


if __name__ == "__main__":
    main()
