"""VA Local, local news (step 1): fetch local outlets' RSS feeds and tag each story for the News tab.

Outlets come from pipeline/news_sources.json. Each run reads every active feed once: robots.txt first, at least
MIN_DELAY s between requests to a host, and the 'blox' group (one vendor platform that rate-limits as a group) one at a
time, BLOX_GAP s apart. A 429 or other error skips that outlet until the next run; in the blox group the first 429 skips the rest of
the group, and the group's starting outlet rotates each run. New stories (by URL) go into
meet.NewsItem: headline, the feed's own summary (trimmed) and link only, never article text (sql/04_news.sql).

--tag: untagged stories published in the last TAG_DAYS days go to Claude Haiku in batches of TAG_BATCH, with the
locality list, the 18 issue categories and the topics already in meet.Issue. Back: the localities the story is about
(meet.NewsLocality), whether it is local-government business (LocalGov), a category and, for local government, a
topic from the same vocabulary as the Issues view. Cost to logs/usage.log, about $0.01 a day.

    python pipeline\\news.py                # fetch only (the 3 PM run)
    python pipeline\\news.py --tag          # tag what is new (the 6:45 AM run, after fetching)
    python pipeline\\news.py --tag --dry-run --limit 40
"""
import argparse, json, os, re, sys, time, urllib.robotparser
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from html import unescape
from urllib.parse import urlparse

import anthropic, feedparser, requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import analyze, collect, render  # noqa: E402

SOURCES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "news_sources.json")
UA = "va-local-news/0.1 (DPVA local news reader; respects robots.txt)"
MIN_DELAY = 10.0
BLOX_GAP = 30.0
TAG_DAYS = 14
TAG_BATCH = 40
WORKERS = 6

TAG_SYSTEM = """You sort Virginia local news stories for a feed about local government.
For each story (id, outlet, outlet's region, headline, feed summary) return:
- localities: the Virginia counties and independent cities the story is about, exact names from the list given (a
  name without "County" is the independent city: "Roanoke" is the city, "Roanoke County" the county). A town goes
  under its county. [] if none, or if it is statewide.
- local_gov: true only if it is about the business of a local public body: board of supervisors, city or town council,
  school board, planning commission, electoral board or registrar, a local authority (EDA, service authority), or a
  local ordinance, budget, tax, zoning or land-use decision. Crime, weather, sports, business openings, obituaries and
  state or federal politics are false, even when officials are quoted.
- category: the closest from the category list.
- topic: if local_gov, the best topic from the topic list (reuse one when it fits; otherwise a new 2-5 word topic in
  the same style, generic across places); "" otherwise."""

TAG_SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {
        "type": "object",
        "properties": {"id": {"type": "integer"}, "localities": {"type": "array", "items": {"type": "string"}},
                       "local_gov": {"type": "boolean"}, "category": {"type": "string", "enum": analyze.ISSUE_CATS},
                       "topic": {"type": "string"}},
        "required": ["id", "localities", "local_gov", "category", "topic"],
        "additionalProperties": False}}},
    "required": ["items"],
    "additionalProperties": False,
}


def outlets():
    return [o for o in json.load(open(SOURCES, encoding="utf-8"))["outlets"] if o.get("active", True)]


def clean(s, n):
    s = re.sub(r"<[^>]+>", " ", unescape(s or ""))
    return " ".join(s.split())[:n]


class Polite:
    """robots.txt + per-host delay, shared by the threads that fetch one host's feeds."""

    def __init__(self):
        self.s = requests.Session()
        self.s.headers["User-Agent"] = UA
        self.rp, self.last = {}, {}

    def _wait(self, host, gap=MIN_DELAY):
        pause = self.last.get(host, 0) + gap - time.time()
        if pause > 0:
            time.sleep(pause)
        self.last[host] = time.time()

    def get(self, url):
        p = urlparse(url)
        host = f"{p.scheme}://{p.netloc}"
        if host not in self.rp:
            rp = urllib.robotparser.RobotFileParser()
            self._wait(host)
            r = self.s.get(host + "/robots.txt", timeout=30)
            if r.status_code in (401, 403):
                rp.disallow_all = True
            else:
                rp.parse(r.text.splitlines() if r.status_code == 200 else [])
            self.rp[host] = rp
        if not self.rp[host].can_fetch(UA, url):
            return "Robots", None
        self._wait(host)
        r = self.s.get(url, timeout=45)
        return r.status_code, (r.content if r.status_code == 200 else None)


def fetch_one(o):
    """(outlet, status, [story dicts])."""
    try:
        status, body = Polite().get(o["feed"])
    except requests.RequestException as e:
        return o, type(e).__name__, []
    if body is None:
        return o, status, []
    stories = []
    for e in feedparser.parse(body).entries:
        url, title = (e.get("link") or "").strip(), clean(e.get("title"), 500)
        if not url or not title or len(url) > 850:
            continue
        pub = (datetime(*e.published_parsed[:6]) if e.get("published_parsed")
               else datetime(*e.updated_parsed[:6]) if e.get("updated_parsed") else None)
        stories.append({"url": url, "title": title, "summary": clean(e.get("summary"), 1000) or None, "pub": pub})
    return o, 200, stories


def run_fetch(a):
    os_ = outlets()
    blox = [o for o in os_ if o.get("group") == "blox"]
    rest = [o for o in os_ if o.get("group") != "blox"]

    def blox_all():
        """One at a time, BLOX_GAP apart; the first 429 ends the group for this run (the platform limits us as a
        group, so the rest would only add to it). The start rotates each run so every paper gets a turn first."""
        out, start = [], int(time.time() // 3600) % max(1, len(blox))
        order = blox[start:] + blox[:start]
        for n, o in enumerate(order):
            if n:
                time.sleep(BLOX_GAP)
            r = fetch_one(o)
            out.append(r)
            if r[1] == 429:
                out += [(x, "skipped", []) for x in order[n + 1:]]
                break
        return out

    with ThreadPoolExecutor(WORKERS) as ex:
        fb = ex.submit(blox_all)
        results = list(ex.map(fetch_one, rest)) + fb.result()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    new = 0
    with collect.cn() as c:
        cur = c.cursor()
        for o, status, stories in results:
            n_new = 0
            if stories and not a.dry_run:
                have = {r.Url for r in cur.execute(
                    "SELECT Url FROM meet.NewsItem WHERE Url IN (" + ",".join("?" * len(stories)) + ")",
                    *[s["url"] for s in stories]).fetchall()}
                for s in stories:
                    if s["url"] in have:
                        continue
                    cur.execute("""INSERT meet.NewsItem (Url, OutletId, Outlet, Title, Summary, PublishedOn, FetchedOn)
                                   VALUES (?,?,?,?,?,?,?)""", s["url"], o["id"], o["name"], s["title"], s["summary"],
                                s["pub"], now)
                    have.add(s["url"])
                    n_new += 1
                c.commit()
            new += n_new
            print(f"  {o['name']:<28} {str(status):<8} items {len(stories):>3}  new {n_new:>3}", flush=True)
    ok = sum(1 for _, st, _ in results if st == 200)
    print(f"\n{ok} of {len(results)} feeds read; {new} new stories{' (dry run, nothing written)' if a.dry_run else ''}")


def run_tag(a):
    with collect.cn() as c:
        cur = c.cursor()
        rows = cur.execute(f"""SELECT n.NewsId, n.Outlet, n.OutletId, n.Title, n.Summary FROM meet.NewsItem n
                               WHERE n.TaggedOn IS NULL AND n.PublishedOn >= DATEADD(day, -{TAG_DAYS}, GETUTCDATE())
                               ORDER BY n.NewsId""").fetchall()
        locs = {render.place(r.LocalityCode, r.LocalityName): r.LocalityCode for r in cur.execute(
            "SELECT LocalityCode, LocalityName FROM boards.SourceInventory").fetchall()}
        topics = [r.Topic for r in cur.execute("""SELECT TOP 400 Topic FROM meet.Issue WHERE Topic IS NOT NULL
                                                  GROUP BY Topic ORDER BY COUNT(*) DESC""").fetchall()]
    if a.limit:
        rows = rows[:a.limit]
    print(f"{len(rows)} stories to tag with {analyze.MODEL}", flush=True)
    if not rows:
        return
    region = {o["id"]: o["region"] for o in outlets()}
    head = ("Localities:\n" + "; ".join(sorted(locs)) + "\n\nCategories: " + "; ".join(analyze.ISSUE_CATS)
            + "\n\nTopics in use:\n" + "; ".join(topics) + "\n\nStories:\n")
    client = anthropic.Anthropic()

    def one(batch):
        txt = "\n".join(f"{r.NewsId} | {r.Outlet} | {region.get(r.OutletId, '')} | {r.Title} | {(r.Summary or '')[:300]}"
                        for r in batch)
        try:
            resp = client.messages.create(
                model=analyze.MODEL, max_tokens=8000, system=TAG_SYSTEM,
                output_config={"effort": "low", "format": {"type": "json_schema", "schema": TAG_SCHEMA}},
                messages=[{"role": "user", "content": head + txt}])
            out = json.loads(next(b.text for b in resp.content if b.type == "text"))["items"]
        except (anthropic.APIStatusError, anthropic.APIConnectionError, StopIteration, json.JSONDecodeError, KeyError) as e:
            print(f"  batch at {batch[0].NewsId}: {type(e).__name__}: {str(e)[:100]}", flush=True)
            return {}, None
        ids = {r.NewsId for r in batch}
        return {t["id"]: t for t in out if t.get("id") in ids}, resp.usage

    batches = [rows[i:i + TAG_BATCH] for i in range(0, len(rows), TAG_BATCH)]
    with ThreadPoolExecutor(4) as ex:
        results = list(ex.map(one, batches))
    tags = {k: v for g, _ in results for k, v in g.items()}
    us = [u for _, u in results if u]
    in_tok, out_tok = sum(u.input_tokens for u in us), sum(u.output_tokens for u in us)
    title = {r.NewsId: r for r in rows}
    if a.dry_run or len(tags) <= 30:
        for k, t in tags.items():
            if t["local_gov"]:
                print(f"  {', '.join(t['localities'])[:30]:<30} {t['topic'][:30]:<30} {title[k].Title[:70]}")
    if not a.dry_run:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with collect.cn() as c:
            cur = c.cursor()
            for k, t in tags.items():
                topic = " ".join(t["topic"].split())[:80] if t["local_gov"] else ""
                cur.execute("""UPDATE meet.NewsItem SET TaggedOn = ?, LocalGov = ?, Category = ?, Topic = ?
                               WHERE NewsId = ?""", now, int(t["local_gov"]), t["category"],
                            (topic[0].upper() + topic[1:]) if topic else None, k)
                cur.execute("DELETE meet.NewsLocality WHERE NewsId = ?", k)
                for code in sorted({locs[l] for l in t["localities"] if l in locs}):
                    cur.execute("INSERT meet.NewsLocality (NewsId, LocalityCode) VALUES (?, ?)", k, code)
            c.commit()
    cost = analyze.log_usage(len(rows), len(tags), in_tok, out_tok, "news --tag")
    lg = sum(1 for t in tags.values() if t["local_gov"])
    print(f"\n{len(tags)} of {len(rows)} tagged, {lg} local government{' (dry run, nothing written)' if a.dry_run else ''}; "
          f"tokens in {in_tok:,} / out {out_tok:,}; est ${cost:.4f}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", action="store_true", help="tag untagged stories (no fetch)")
    ap.add_argument("--dry-run", action="store_true", help="fetch / call the API and print; write nothing")
    ap.add_argument("--limit", type=int, default=0, help="--tag: at most N stories (testing)")
    a = ap.parse_args()
    return run_tag(a) if a.tag else run_fetch(a)


if __name__ == "__main__":
    main()
