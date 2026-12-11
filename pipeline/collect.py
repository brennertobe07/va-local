"""VA Local, phase 1: collect meetings and their document links from each locality's meeting platform.

Sources come from boards.SourceInventory (elections\\va-boards): MeetingsPlatform = 'AgendaCenter' (CivicPlus, one page per
locality), 'CivicClerk' (public JSON API, one events call per locality, paged) or 'eSCRIBE' (one calendar data call). Agenda Center localities whose governing
body stopped posting before 2026 (MeetingsGovLatest) are skipped.

Politeness: robots.txt read first for every host and obeyed; at least 10 s between requests to a host (more if
Crawl-delay says so). Raw responses are saved under data\\raw\\<YYYY-MM-DD>\\<code>\\ (gitignored) so --offline can re-parse.

    python pipeline\\collect.py                        # dry run: fetch, parse, print counts per locality; no DB writes
    python pipeline\\collect.py --locality 199 109     # only these localities
    python pipeline\\collect.py --offline              # re-parse today's saved responses
    python pipeline\\collect.py --commit               # write meet.Meeting / meet.Document

Window: meetings from --days-back (default 90) days ago to --days-ahead (default 60) days ahead.
"""
import argparse, hashlib, json, os, re, sys, time, urllib.robotparser
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from urllib.parse import urljoin, urlparse

import pyodbc
import requests
from bs4 import BeautifulSoup

SERVER = "INSTANCE-1"
UA = "va-local-meetings-collector/0.1 (public meeting agendas; respects robots.txt)"
MIN_DELAY = 10.0
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAW = os.path.join(ROOT, "data", "raw", date.today().isoformat())

GROUPS = [   # first match wins; tested against the body name. Work sessions / retreats of the governing body stay Governing.
    ("Other",     re.compile(r"advisory|youth", re.I)),
    ("Electoral", re.compile(r"electoral|registrar|election", re.I)),
    ("School",    re.compile(r"school board", re.I)),
    ("Governing", re.compile(r"supervisors|city council|town council|^council\b|common council", re.I)),
    ("Planning",  re.compile(r"planning|zoning|subdivision", re.I)),
]


def body_group(body):
    return next((g for g, rx in GROUPS if rx.search(body)), "Other")


def cn():
    return pyodbc.connect(f"DRIVER={{SQL Server}};SERVER={SERVER};DATABASE=Elected_VA;Trusted_Connection=yes;")


class Fetcher:
    """One per locality. robots.txt + per-host delay; saves every response; offline mode reads the saved copy only."""

    def __init__(self, code, offline):
        self.dir = os.path.join(RAW, code)
        os.makedirs(self.dir, exist_ok=True)
        self.offline, self.s = offline, requests.Session()
        self.s.headers["User-Agent"] = UA
        self.robots, self.last, self.delay = {}, {}, {}
        self.requests = self.skipped = 0

    def _path(self, url):
        p = urlparse(url)
        name = re.sub(r"[^\w.-]", "_", p.netloc + p.path)[:120]
        if p.query:   # paged API URLs share a long prefix: a hash keeps each page in its own file
            name += "_" + hashlib.md5(p.query.encode()).hexdigest()[:12]
        return os.path.join(self.dir, name + ".txt")

    def _wait(self, host):
        if host in self.last:
            pause = self.last[host] + self.delay.get(host, MIN_DELAY) - time.time()
            if pause > 0:
                time.sleep(pause)
        self.last[host] = time.time()

    def _rp(self, url):
        p = urlparse(url)
        host = p.scheme + "://" + p.netloc
        if host not in self.robots:
            rp = urllib.robotparser.RobotFileParser()
            self._wait(host)
            r = self.s.get(host + "/robots.txt", timeout=30)
            self.requests += 1
            if r.status_code in (401, 403):
                rp.disallow_all = True
            else:
                rp.parse(r.text.splitlines() if r.status_code == 200 else [])
            self.delay[host] = max(float(rp.crawl_delay(UA) or rp.crawl_delay("*") or 0), MIN_DELAY)
            self.robots[host] = rp
        return self.robots[host], host

    def get(self, url):
        path = self._path(url)
        if self.offline:
            return open(path, encoding="utf-8").read() if os.path.exists(path) else None
        rp, host = self._rp(url)
        if not rp.can_fetch(UA, url):
            self.skipped += 1
            return None
        self._wait(host)
        r = self.s.get(url, timeout=60)
        self.requests += 1
        if r.status_code != 200:
            print(f"  {r.status_code} {url}", flush=True)
            return None
        open(path, "w", encoding="utf-8").write(r.text)
        return r.text

    def post_json(self, url, payload):
        """JSON POST to a public read-only data call (eSCRIBE's calendar); robots + delay enforced, response saved
        like get() so --offline works."""
        path = self._path(url + "?" + json.dumps(payload, sort_keys=True))
        if self.offline:
            return json.load(open(path, encoding="utf-8")) if os.path.exists(path) else None
        rp, host = self._rp(url)
        if not rp.can_fetch(UA, url):
            self.skipped += 1
            return None
        self._wait(host)
        r = self.s.post(url, json=payload, timeout=60)
        self.requests += 1
        if r.status_code != 200:
            print(f"  {r.status_code} {url}", flush=True)
            return None
        open(path, "w", encoding="utf-8").write(r.text)
        return r.json()

    def get_raw(self, url):
        """(status, content-type, bytes) for a file, robots + delay enforced; status 'Robots' when disallowed.
        Used by fetch_docs.py, which saves the bytes itself."""
        rp, host = self._rp(url)
        if not rp.can_fetch(UA, url):
            self.skipped += 1
            return "Robots", None, None
        self._wait(host)
        r = self.s.get(url, timeout=120)
        self.requests += 1
        return r.status_code, r.headers.get("Content-Type", ""), r.content


# ---------------------------------------------------------------- Agenda Center (CivicPlus)
def agenda_center(src, f, lo, hi):
    base = src["Website"].rstrip("/")
    html = f.get(src["MeetingsUrl"] or base + "/AgendaCenter")
    if html is None:
        return []
    soup, out = BeautifulSoup(html, "html.parser"), []
    for h2 in soup.select('h2[aria-controls^="category-panel"]'):
        body = " ".join(h2.get_text().split())
        panel = soup.find(id=h2["aria-controls"])
        for tr in (panel.select("tr.catAgendaRow") if panel else []):
            strong, a = tr.find("strong"), tr.select_one("p a[href]")
            if not strong or not a:
                continue
            try:
                d = datetime.strptime(strong.get("aria-label", "").replace("Agenda for ", ""), "%B %d, %Y").date()
            except ValueError:
                continue
            if not lo <= d <= hi:
                continue
            title = " ".join(a.get_text().split())
            agenda = urljoin(base + "/", a["href"])
            docs = [("Agenda", None, agenda)] if "/ViewFile/" in agenda else []
            m = tr.select_one("td.minutes a[href]")
            if m:
                docs.append(("Minutes", None, urljoin(base + "/", m["href"])))
            for li in tr.select("td.downloads a[href]"):
                href = urljoin(base + "/", li["href"])
                if "/ViewFile/" in href and "html=true" not in href and href not in (u for _, _, u in docs):
                    docs.append(("Packet" if "packet" in li.get_text().lower() else "Other", None, href))
            out.append(dict(SourceId=a.get("name") or a.get("id") or agenda, Body=body, MeetingDate=d, MeetingTime=None,
                            Title=title, SourceUrl=agenda, docs=docs))
    return out


# ---------------------------------------------------------------- CivicClerk
DOCTYPE = {"agenda": "Agenda", "agenda packet": "Packet", "minutes": "Minutes"}


def civicclerk(src, f, lo, hi):
    slug = urlparse(src["MeetingsUrl"]).netloc.split(".")[0]
    api, portal = f"https://{slug}.api.civicclerk.com/v1", f"https://{slug}.portal.civicclerk.com"
    url = (f"{api}/Events?$filter=startDateTime ge {lo.isoformat()}T00:00:00Z and startDateTime le "
           f"{hi.isoformat()}T23:59:59Z&$orderby=startDateTime")
    out, pages = [], 0
    while url and pages < 20:
        text = f.get(url)
        if text is None:
            break
        data, pages = json.loads(text), pages + 1
        for e in data.get("value", []):
            start = e.get("startDateTime") or e.get("eventDate")
            body = e.get("categoryName") or ""
            if not body or body.lower() == "general":
                body = e.get("eventName") or body
            docs = []
            for pf in e.get("publishedFiles") or []:
                docs.append((DOCTYPE.get((pf.get("type") or "").lower(), "Other"), pf.get("name"),
                             f"{api}/Meetings/GetMeetingFileStream(fileId={pf['fileId']},plainText=false)"))
            # CivicClerk stores local wall-clock time with a Z suffix; keep the date and time as written
            out.append(dict(SourceId=str(e["id"]), Body=body, MeetingDate=date.fromisoformat(start[:10]),
                            MeetingTime=start[11:16], Title=e.get("eventName") or body,
                            SourceUrl=f"{portal}/event/{e['id']}/files", docs=docs))
        url = data.get("@odata.nextLink")
    return out


# ---------------------------------------------------------------- eSCRIBE
def escribe(src, f, lo, hi):
    """One POST to the public calendar's GetCalendarMeetings (what the calendar page itself calls) returns every meeting
    in the window with its document links. Agenda: the PDF, else the HTML agenda page. eSCRIBE files minutes and
    notices under AdditionalDocuments: a title with "minutes" (or "MIN ") -> Minutes, "agenda" -> Agenda when the meeting
    has none, the rest Other. Word files are Other (fetch_docs reads PDF and HTML only); video and cover pages skipped."""
    base = src["MeetingsUrl"].rstrip("/")
    data = f.post_json(base + "/MeetingsCalendarView.aspx/GetCalendarMeetings",
                       {"calendarStartDate": lo.isoformat(), "calendarEndDate": hi.isoformat()})
    out = []
    for e in (data or {}).get("d", []):
        start = datetime.strptime(e["StartDate"], "%Y/%m/%d %H:%M:%S")
        if not lo <= start.date() <= hi:
            continue
        links = [l for l in e.get("MeetingDocumentLink") or [] if l.get("Url")]
        agenda = ([l for l in links if l["Type"] == "Agenda" and l["Format"] == ".pdf"]
                  or [l for l in links if l["Type"] == "Agenda" and l["Format"] == "HTML"])
        docs = [("Agenda", None, urljoin(base + "/", agenda[0]["Url"]))] if agenda else []
        for l in links:
            if l["Type"] != "AdditionalDocuments":
                continue
            t, url = " ".join(l["Title"].split()), urljoin(base + "/", l["Url"])
            if l["Format"] not in (".pdf", "HTML"):
                kind = "Other"
            elif re.search(r"minutes|\bMIN\b", t, re.I):
                kind = "Minutes"
            elif re.search(r"^.{0,40}agenda$", t, re.I) and not any(k == "Agenda" for k, _, _ in docs):
                kind = "Agenda"
            else:
                kind = "Other"
            docs.append((kind, t, url))
        out.append(dict(SourceId=e["ID"], Body=" ".join(e["MeetingType"].split()), MeetingDate=start.date(),
                        MeetingTime=start.strftime("%H:%M"), Title=" ".join(e["MeetingName"].split()),
                        SourceUrl=f"{base}/Meeting.aspx?Id={e['ID']}", docs=docs))
    return out


READERS = {"AgendaCenter": agenda_center, "CivicClerk": civicclerk, "eSCRIBE": escribe}


def sources(codes):
    """Main platform rows, plus one extra AgendaCenter row (site's /AgendaCenter page) for each locality that lists
    AgendaCenter in MeetingsOther, e.g. Louisa's Electoral Board (phase 5)."""
    q = """SELECT LocalityCode, LocalityName, Website, MeetingsPlatform, MeetingsUrl, MeetingsGovLatest, MeetingsOther
           FROM boards.SourceInventory
           WHERE (MeetingsPlatform IN ('AgendaCenter', 'CivicClerk', 'eSCRIBE')
                  AND (MeetingsGovLatest IS NULL OR MeetingsGovLatest >= '2026-01-01'))
              OR (MeetingsOther LIKE '%AgendaCenter%' AND ISNULL(MeetingsPlatform, '') <> 'AgendaCenter'
                  AND Website IS NOT NULL)
           ORDER BY LocalityCode"""
    with cn() as c:
        cur = c.cursor()
        rows = [dict(zip([d[0] for d in cur.description], r)) for r in cur.execute(q).fetchall()]
    out = []
    for r in rows:
        if r["MeetingsPlatform"] in READERS and (r["MeetingsGovLatest"] is None
                                                 or str(r["MeetingsGovLatest"]) >= "2026-01-01"):
            out.append(r)
        if "AgendaCenter" in (r["MeetingsOther"] or "") and r["MeetingsPlatform"] != "AgendaCenter":
            out.append(dict(r, MeetingsPlatform="AgendaCenter", MeetingsUrl=None))
    return [r for r in out if not codes or r["LocalityCode"] in codes]


def collect_one(src, offline, lo, hi):
    f = Fetcher(src["LocalityCode"], offline)
    try:
        ms = READERS[src["MeetingsPlatform"]](src, f, lo, hi)
        err = None
    except Exception as e:  # one bad site must not stop the run
        ms, err = [], f"{type(e).__name__}: {str(e)[:120]}"
    for m in ms:
        m["Cancelled"] = 1 if re.search(r"cancel", m["Title"], re.I) else 0
        m["BodyGroup"] = body_group(m["Body"])
    return src, ms, f, err


def write(results):
    ins = upd = dins = 0
    with cn() as c:
        cur = c.cursor()
        for src, ms, _, _ in results:
            for m in ms:
                key = (src["LocalityCode"], src["MeetingsPlatform"], m["SourceId"][:60])
                row = cur.execute("SELECT MeetingId FROM meet.Meeting WHERE LocalityCode=? AND Platform=? AND SourceId=?",
                                  *key).fetchone()
                vals = (m["Body"][:200], m["BodyGroup"], m["MeetingDate"].isoformat(),   # old ODBC driver: no date objects
                        m["MeetingTime"], m["Title"][:300],
                        m["Cancelled"], (m["SourceUrl"] or "")[:500])
                if row:
                    mid = row[0]
                    cur.execute("""UPDATE meet.Meeting SET Body=?, BodyGroup=?, MeetingDate=?, MeetingTime=?, Title=?,
                                   Cancelled=?, SourceUrl=?, LastSeen=SYSDATETIME() WHERE MeetingId=?""", *vals, mid)
                    upd += 1
                else:
                    mid = cur.execute("""INSERT meet.Meeting (LocalityCode, Platform, SourceId, Body, BodyGroup, MeetingDate,
                                         MeetingTime, Title, Cancelled, SourceUrl) OUTPUT INSERTED.MeetingId
                                         VALUES (?,?,?,?,?,?,?,?,?,?)""", *key, *vals).fetchone()[0]
                    ins += 1
                for dtype, name, url in m["docs"]:
                    n = cur.execute("""UPDATE meet.Document SET LastSeen=SYSDATETIME(), Name=COALESCE(?, Name)
                                       WHERE MeetingId=? AND DocType=? AND Url=?""", name, mid, dtype, url[:500]).rowcount
                    if not n:
                        cur.execute("INSERT meet.Document (MeetingId, DocType, Name, Url) VALUES (?,?,?,?)",
                                    mid, dtype, (name or None) and name[:300], url[:500])
                        dins += 1
        c.commit()
    print(f"\nDB: meetings inserted {ins}, updated {upd}; documents inserted {dins}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--locality", nargs="*", default=[])
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--commit", action="store_true")
    ap.add_argument("--days-back", type=int, default=90)
    ap.add_argument("--days-ahead", type=int, default=60)
    a = ap.parse_args()
    lo, hi = date.today() - timedelta(days=a.days_back), date.today() + timedelta(days=a.days_ahead)
    srcs = sources(set(a.locality))
    print(f"{len(srcs)} localities, meetings {lo} to {hi}{' (offline)' if a.offline else ''}", flush=True)
    results = []
    with ThreadPoolExecutor(10) as ex:   # different localities in parallel; each Fetcher keeps its own host delays
        for src, ms, f, err in ex.map(lambda s: collect_one(s, a.offline, lo, hi), srcs):
            results.append((src, ms, f, err))
            past = [m for m in ms if m["MeetingDate"] <= date.today()]
            docs = sum(len(m["docs"]) for m in ms)
            groups = {}
            for m in ms:
                groups[m["BodyGroup"]] = groups.get(m["BodyGroup"], 0) + 1
            print(f"{src['LocalityCode']} {src['LocalityName']:<16} {src['MeetingsPlatform']:<12} meetings {len(ms):>3} "
                  f"(past {len(past):>3}) docs {docs:>3} req {f.requests:>2} skip {f.skipped} {groups}"
                  + (f"  ERROR {err}" if err else ""), flush=True)
    tot = sum(len(ms) for _, ms, _, _ in results)
    print(f"\nTotal meetings {tot}; documents {sum(len(m['docs']) for _, ms, _, _ in results for m in ms)}; "
          f"localities with errors {sum(1 for r in results if r[3])}; with no meetings {sum(1 for r in results if not r[1])}")
    if a.commit:
        write(results)
    else:
        print("Dry run: nothing written. Add --commit to write meet.Meeting / meet.Document.")


if __name__ == "__main__":
    main()
