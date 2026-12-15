"""VA Local, phase 1: collect meetings and their document links from each locality's meeting platform.

Sources come from boards.SourceInventory (elections\\va-boards): MeetingsPlatform = 'AgendaCenter' (CivicPlus, one page per
locality), 'CivicClerk' (public JSON API, one events call per locality, paged), 'eSCRIBE' (one calendar data call) or
'SitePDF' (agenda/minutes PDFs listed on the locality's own pages; MeetingsUrl = the listing page(s), ' | ' between) or
'Laserfiche' (WebLink 10/11 folder listings; MeetingsUrl = Browse.aspx URL(s) with repo=, read only when it has one).
Agenda Center localities whose governing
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
from urllib.parse import unquote, urljoin, urlparse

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
    ("Governing", re.compile(r"supervisors|city council|town council|^council\b|common council|^county board$", re.I)),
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
    if src["MeetingsUrl"]:   # links resolve against the Agenda Center's own site (Franklin City moved to franklinva.gov)
        u = urlparse(src["MeetingsUrl"])
        base = f"{u.scheme}://{u.netloc}"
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


# ---------------------------------------------------------------- SitePDF (agenda PDFs listed on the county's own site)
MONTHS = {m: i + 1 for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split())}
_MON = "jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec"
DATE_RX = [re.compile(rf"\b({_MON})[a-z]*\.?[\s_-]*(\d{{1,2}})(?:st|nd|rd|th)?,?[\s_-]+(20\d\d)\b", re.I),   # December 8, 2026
           re.compile(r"(?<!\d)(\d{1,2})[-._/](\d{1,2})[-._/](20\d\d|\d\d)(?!\d)"),                       # 12-08-2026, 12.8.26
           re.compile(r"(?<!\d)(20\d\d)[-._]?(\d\d)[-._]?(\d\d)(?!\d)"),                                  # 2026-12-08, 20261208
           re.compile(r"(?<!\d)(\d\d)(\d\d)(20\d\d)(?!\d)")]                                              # 12082026
DOC_RX = re.compile(r"\.pdf|/DownloadFile/|/DocumentCenter/View/|showpublisheddocument|/files/assets/", re.I)
BODY_RX = re.compile(r"supervisors|council|county board|planning|school board|electoral|commission|authority|"
                     r"\bboard\b|committee|\bcpmt\b|\bbza\b", re.I)


def find_date(s):
    """First real date in s (link text, file name or row text), or None."""
    for i, rx in enumerate(DATE_RX):
        for m in rx.finditer(s):
            try:
                if i == 0:
                    d = date(int(m[3]), MONTHS[m[1][:3].lower()], int(m[2]))
                elif i in (1, 3):
                    y = int(m[3])
                    d = date(y + 2000 if y < 100 else y, int(m[1]), int(m[2]))
                else:
                    d = date(int(m[1]), int(m[2]), int(m[3]))
            except ValueError:
                continue
            if 2015 <= d.year <= 2030:
                return d
    return None


def doc_kind(s):
    s = s.lower()
    if "minute" in s or re.search(r"(board|meeting|action) summary", s):
        return "Minutes"
    if re.search(r"packet|package", s):
        return "Packet"
    if "agenda" in s:
        return "Agenda"
    return None


def default_body(src, url):
    u = url.lower()
    for k, b in (("planning", "Planning Commission"), ("electoral", "Electoral Board"), ("school", "School Board"),
                 ("cpmt", "CPMT"), ("zoning", "Board of Zoning Appeals")):
        if k in u:
            return b
    if "arlington" in u:
        return "County Board"
    return "City Council" if int(src["LocalityCode"]) >= 500 else "Board of Supervisors"


def clean_body(t):
    """Heading text -> body name, or None when it is not one (sentences, dates, search boxes, notices)."""
    t = " ".join(t.split())
    if (not 3 < len(t) < 70 or len(t.split()) > 8 or not BODY_RX.search(t) or find_date(t)
            or re.search(r"search|list\b|previous|member|please|alert|notice|upcoming|\bsee\b|\?", t, re.I)):
        return None
    t = re.sub(r"^20\d\d\s+", "", t)
    t = re.split(r"\s*\b(?:agendas?|minutes)\s*/", t, flags=re.I)[0]   # "Board Agenda/Minutes/Youtube"
    for _ in range(3):
        t = re.sub(r"(?:\s*(?:and|&)\s*)?\s*\b(agendas?|minutes|packets?|meetings?|documentation|archives?)\s*$", "", t,
                   flags=re.I).strip(" -:,")
    if t.isupper():
        t = t.title().replace(" Of ", " of ")
    return t if BODY_RX.search(t) and t.lower() not in ("board", "council", "the board") else None


def page_body(a, src, url):
    """The body a link belongs to: the nearest heading above it that names a body, else the page's body."""
    for h in a.find_all_previous(["h1", "h2", "h3", "h4", "h5", "caption", "summary", "button", "strong"], limit=12):
        b = clean_body(h.get_text(" "))
        if b:
            return b
    return default_body(src, url)


def slug_date_body(url, src):
    """A meeting page's date and body from its URL, e.g. .../board-supervisors-environmental-committee-meeting-dec-1-2026
    -> (2026-12-01, 'Board of Supervisors Environmental Committee'); a plain .../dec-08-2026-meeting -> the governing body."""
    slug = unquote(urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]).replace("-", " ")
    d = find_date(slug)
    words = re.sub(rf"\b({_MON})[a-z]*\s*\d{{1,2}}\s*20\d\d\b|\bmeetings?\b", " ", slug, flags=re.I).split()
    body = " ".join(w.capitalize() if w not in ("of", "and") else w for w in words).replace("Board Supervisors",
                                                                                         "Board of Supervisors")
    return d, (body if BODY_RX.search(body) else default_body(src, url))


def site_pdf(src, f, lo, hi):
    """Agenda, minutes and packet PDFs listed on the locality's own pages (MeetingsUrl: one or more listing pages,
    separated by ' | '). A link counts when its text, file name or row says agenda / minutes / packet and carries a
    date; the date is the meeting date. Body: the nearest heading above the link that names a body, else the page's
    (Planning / Electoral / ... from the URL, else the governing body). Links on one page with the same body and date are
    one meeting. A meeting with a packet but no agenda gets its packet as the Agenda (fetch_docs reads Agenda and
    Minutes; analyze reads the first 12,000 chars). A listing page with no document links (Fairfax) is a list of
    meeting pages: pages whose URL carries a date in the window are read the same way (at most 25)."""
    meetings = {}

    def read(url, html, follow, page_date=None, page_body_name=None):
        soup, found = BeautifulSoup(html, "html.parser"), 0
        b = soup.find("base", href=True)
        base = urljoin(url, b["href"]) if b else url   # Revize sites set <base href>: relative links resolve from it
        subpages = []
        for a in soup.find_all("a", href=True):
            href = urljoin(base, a["href"].strip()).replace("/DownloadFile/", "/DownloadFileBytes/")   # Arlington's
            # portal serves a "please wait" page at DownloadFile whose script loads DownloadFileBytes
            text = " ".join(a.get_text(" ").split())
            name = unquote(urlparse(href).path.rsplit("/", 1)[-1])
            row = a.find_parent(["tr", "li", "p"])
            rtext = " ".join(row.get_text(" ").split())[:300] if row else ""
            if not DOC_RX.search(href):
                if follow and urlparse(href).netloc == urlparse(url).netloc:
                    d = find_date(name.replace("-", " "))
                    if d and lo <= d <= hi:
                        subpages.append(href)
                continue
            if re.search(r"notice|applicant|advertis|press release|speaker", text, re.I):
                continue   # notices sit in the same rows as agendas and minutes; not meeting records
            kind = doc_kind(text + " " + name) or (None if page_date else doc_kind(rtext) or doc_kind(urlparse(url).path))
            d = find_date(text) or find_date(name) or find_date(rtext) or page_date
            if not kind or not d:
                continue
            found += 1
            if not lo <= d <= hi:
                continue
            body = page_body_name or page_body(a, src, url)
            m = meetings.setdefault((body.lower(), d), dict(
                SourceId=f"{d.isoformat()}|{body}"[:60], Body=body, MeetingDate=d, MeetingTime=None,
                Title=f"{body} {d:%B} {d.day}, {d.year}", SourceUrl=url, docs=[]))
            if href not in (u for _, _, u in m["docs"]):
                m["docs"].append((kind, text[:300] or name[:300], href))
        return found, subpages

    for url in [u.strip() for u in (src["MeetingsUrl"] or "").split("|") if u.strip()]:
        html = f.get(url)
        if html is None:
            continue
        found, subs = read(url, html, True)
        if not found:
            for sub in list(dict.fromkeys(subs))[:25]:
                h = f.get(sub)
                if h:
                    read(sub, h, False, *slug_date_body(sub, src))
    out = []
    for m in meetings.values():
        if not any(k == "Agenda" for k, _, _ in m["docs"]):
            m["docs"] = [("Agenda" if k == "Packet" else k, n, u) for k, n, u in m["docs"]]
            seen = False   # only the first packet stands in for the agenda
            for i, (k, n, u) in enumerate(m["docs"]):
                if k == "Agenda":
                    if seen:
                        m["docs"][i] = ("Packet", n, u)
                    seen = True
        out.append(m)
    return out


# ---------------------------------------------------------------- Laserfiche WebLink 10/11
LF_SKIP = re.compile(r"presentation|summar", re.I)     # summary actions would only be Other (not read)
LF_YEAR = re.compile(r"(?<!\d)((?:19|20)\d\d)(?!\d)")
LF_GENERIC = set("""agenda agendas packet package minutes final draft meeting session formal informal and the with of
                    city council county board supervisors bos""".split())
LF_TITLE_DROP = set("agenda agendas packet package minutes final draft city council county board supervisors bos".split())


def lf_label(name):
    """(key, title): what is left of a file name once the date, file-type words and the body's own name are gone.
    key = those words sorted (matching; '' for the regular meeting), title = the name with only the date, file-type
    and body words removed ("Finance Committee Meeting", "Formal Session")."""
    s = name
    for rx in DATE_RX:
        s = rx.sub(" ", s)
    s = re.sub(r"\(\d+\)|\d{1,2}/\d{1,2}", " ", s)        # "(2)" copies, a second day ("1-26/27-2026")
    words = list(dict.fromkeys(w for w in re.findall(r"[a-z]+", s.lower()) if w not in LF_GENERIC))
    shown = list(dict.fromkeys(w for w in re.findall(r"[a-z]+", s.lower()) if w not in LF_TITLE_DROP))
    title = " ".join(w if w in ("and", "with", "of", "the") and i else w.title() for i, w in enumerate(shown))
    return " ".join(w.title() for w in sorted(words)), title


def laserfiche(src, f, lo, hi):
    """Laserfiche WebLink 10/11 (Virginia Beach, Pittsylvania; 2026-12-14). The portal is an Angular app over JSON
    calls; this reads the same public folder-listing call it makes (FolderListingService.aspx/GetFolderListing2, POST).
    MeetingsUrl: one or more Browse.aspx URLs (' | ' between) with repo= and, optionally, id= (the folder to start
    from; else the repository root). Walks down 3 levels: folders named for a year or a span of years ("1990-1999") are
    opened only when they overlap the window, folders without a year unless they hold presentations or summary actions.
    A document whose name carries a date in the window is a meeting file: kind from the name (doc_kind; "closed session"
    agendas are Other; a name that says neither, e.g. "Business Meeting - FINAL", takes the kind of its folder
    "Board of Supervisors - Minutes/2026", unless it is a DRAFT). Meeting = date + body + lf_label(name), so a Business Meeting and a Work Session on one day stay
    apart while "FORMAL SESSION AGENDA" and "INFORMAL AND FORMAL SESSION MINUTES" join. Body from the folder path
    (planning / zoning / electoral / school) or the governing body. A packet stands in as the Agenda when there is none;
    meetings with no agenda, packet or minutes are dropped. Url: the PDF (ElectronicFile.aspx) for electronic files,
    else DocView.aspx, whose page text fetch_docs reads page by page."""
    meetings = {}
    for start in src["MeetingsUrl"].split(" | "):
        q = dict(p.split("=", 1) for p in urlparse(start).query.split("&") if "=" in p)
        repo, dbid = unquote(q.get("repo", "")), q.get("dbid", "0")
        if not repo:
            continue
        base = start.split("Browse.aspx")[0]

        def listing(fid):
            data = f.post_json(base + "FolderListingService.aspx/GetFolderListing2",
                               {"repoName": repo, "folderId": fid, "getNewListing": True, "start": 0, "end": 1000,
                                "sortColumn": "", "sortAscending": True})
            d = (data or {}).get("data") or {}       # path: the folder's full path, e.g. \\BOS\\Minutes\\2026
            return (d.get("path") or "").replace("\\", "/"), [e for e in d.get("results") or [] if e]   # padded with nulls

        stack = [(int(q.get("id", 1)), 0)]           # (folderId, depth); 1 = repository root
        while stack:
            fid, depth = stack.pop()
            path, entries = listing(fid)
            for e in entries:
                name = " ".join((e.get("name") or "").split())
                if e.get("type") == 0:                # folder
                    yrs = [int(y) for y in LF_YEAR.findall(name)]
                    if depth < 3 and not LF_SKIP.search(name) and (not yrs or (min(yrs) <= hi.year and max(yrs) >= lo.year)):
                        stack.append((e["entryId"], depth + 1))
                    continue
                d = find_date(name)
                if not d or not lo <= d <= hi:
                    continue
                folder = path.rsplit("/", 2)       # the file's own folder or its parent ("...Minutes/2026")
                kind = doc_kind(name) or ("Other" if re.search(r"draft", name, re.I) else
                                          doc_kind(" ".join(folder[-2:])) if len(folder) > 1 else None) or "Other"
                if re.search(r"closed session", name, re.I):
                    kind = "Other"
                body = (default_body(src, path) if re.search(r"planning|electoral|school|zoning", path, re.I)
                        else "City Council" if int(src["LocalityCode"]) >= 500 else "Board of Supervisors")
                label, title = lf_label(name)
                url = (f"{base}ElectronicFile.aspx?docid={e['entryId']}&dbid={dbid}&repo={repo}" if e.get("isEdoc")
                       else f"{base}DocView.aspx?id={e['entryId']}&dbid={dbid}&repo={repo}")
                key = f"{d.isoformat()}|{body}{'|' + label if label else ''}"[:60]
                m = meetings.setdefault(key, dict(SourceId=key, Body=body, MeetingDate=d, MeetingTime=None,
                                                  Title=f"{body} {title or 'Meeting'}", SourceUrl=url, docs=[]))
                m["docs"].append((kind, name, url))
    out = []
    for m in meetings.values():
        kinds = [k for k, _, _ in m["docs"]]
        if "Agenda" not in kinds and "Packet" in kinds:
            i = kinds.index("Packet")
            m["docs"][i] = ("Agenda",) + m["docs"][i][1:]
            kinds[i] = "Agenda"
        if not {"Agenda", "Minutes"} & set(kinds):
            continue
        m["SourceUrl"] = next((u for k, _, u in m["docs"] if k == "Agenda"), m["docs"][0][2])
        out.append(m)
    return sorted(out, key=lambda m: m["MeetingDate"])


READERS = {"AgendaCenter": agenda_center, "CivicClerk": civicclerk, "eSCRIBE": escribe, "SitePDF": site_pdf,
           "Laserfiche": laserfiche}


def sources(codes):
    """Main platform rows, plus one extra AgendaCenter row (site's /AgendaCenter page) for each locality that lists
    AgendaCenter in MeetingsOther, e.g. Louisa's Electoral Board (phase 5)."""
    q = """SELECT LocalityCode, LocalityName, Website, MeetingsPlatform, MeetingsUrl, MeetingsGovLatest, MeetingsOther
           FROM boards.SourceInventory
           WHERE (MeetingsPlatform IN ('AgendaCenter', 'CivicClerk', 'eSCRIBE', 'SitePDF')
                  AND (MeetingsGovLatest IS NULL OR MeetingsGovLatest >= '2026-01-01'))
              OR (MeetingsPlatform = 'Laserfiche' AND MeetingsUrl LIKE '%Browse.aspx%repo=%')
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
