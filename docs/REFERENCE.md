# VA Local — Reference

Daily feed of Virginia local public bodies' agendas and minutes. Companion to VA Pulse (news) and fed by va-boards'
meeting-platform inventory.

## Where it lives

- Repo: `C:\repos\intel\va-local\`, public at github.com/brennertobe07/va-local; Pages serves `index.html` from `main`.
- Data: `Elected_VA` on INSTANCE-1, schema `meet`.
- Sources: `Elected_VA.boards.SourceInventory` `Meetings*` columns, filled by
  `C:\repos\elections\va-boards\sql\05_meetings_platform.sql` (inventory of 2026-12-10).

## File map

| File | Purpose |
|---|---|
| `CLAUDE.md` | Index and rules |
| `docs/PLAN.md` | Phases and status |
| `docs/REFERENCE.md` | This file |
| `sql/01_create_meet_tables.sql` | `meet.Meeting`, `meet.Document`, `meet.Appointment` (phase 5), `meet.Issue` (phase 6) (re-runnable) |
| `sql/03_issue_topic.sql` | `meet.Issue.Topic` + index (Rising this month; re-runnable) |
| `sql/04_news.sql` | `meet.NewsItem`, `meet.NewsLocality` (local news; re-runnable) |
| `pipeline/news.py` | Local news: fetch the outlets' RSS feeds into `meet.NewsItem` (default); `--tag` tags new stories (localities, LocalGov, category, topic) with Haiku |
| `pipeline/news_sources.json` | News outlets: id, name, region (tagger hint), feed, group (`blox` = one vendor platform, fetched one at a time), active |
| `pipeline/collect.py` | Phase 1: meetings + document links from Agenda Center, CivicClerk, eSCRIBE and SitePDF listing pages; dry run by default, `--commit` writes |
| `pipeline/fetch_docs.py` | Phase 2: download Agenda / Minutes files (never packets) for meetings from 30 days back, extract text (pypdf; HTML agendas via BeautifulSoup) into `meet.Document`; `--retry-notpdf`, `--offline`, `--limit` `--ocr`: scanned files (NoText) go to the model (`OCR_MODEL`) as a PDF document (first 20 pages, saved copy, no site request) for a plain transcription -> DocText, FetchStatus `OCR` (about $0.004 a file). |
| `pipeline/analyze.py` | Phase 3: summary + flags per fetched file not yet analyzed (model set in `MODEL`, first 12,000 chars, JSON output); `--dry-run` writes nothing, `--redo`, `--limit`; cost per run to `logs/usage.log`. `--appointments` (phase 5): board-seat actions from flagged files into `meet.Appointment`. `--issues` (phase 6): up to 5 local issues per analyzed file into `meet.Issue`. `--topics`: a reusable topic per issue; `--topics --merge` folds duplicate names. Reads OCR text too; `--appointments` max_tokens 16,000 (Fairfax's monthly board appointment lists run to ~100 rows). |
| `pipeline/render.py` | Phase 4: `index.html` from `meet` (meetings 30 days back to 60 ahead, one entry per meeting, minutes summary preferred, repeated agenda text shown once); phase 6: issues (`--issue-days`, default 90) merged and grouped, plus board seats open per locality; Rising this month (`load_rising`, topics vs the prior three months); district lists from `meet.LocalityDistrict` (`load_districts`); no API calls. Writes `issues.json` beside the page (issues packed by `pack_issues`, board openings, Rising) and then `index.html` (meetings, META incl. `issueLocs` + `issuesV`, districts) |
| `run_daily.bat` | Daily run: collect (14 back / 60 ahead, `--commit`) -> fetch_docs -> fetch_docs `--ocr` -> analyze -> analyze `--appointments` -> analyze `--issues` -> analyze `--topics` -> news fetch + `--tag` (a failure in any continues) -> render (`--min-meetings 200`) -> commit + push `index.html` + `issues.json` if changed. Stops without publishing if collect or render fails. Log `logs\run_YYYY-MM-DD.log` |
| `sql/02_locality_district.sql` | `meet.LocalityDistrict` (registered voters per locality x CD x SD x HD, ~320 rows, from the registrar's fields in `Voter.dbo.RVL`) and `meet.usp_LocalityDistrict_Refresh` (rebuilds only when RVL is newer than the last build: once after each monthly RVL load, ~1 min; else instant; `@Force = 1`). Read by render.py's district filter and the Recruiter app. |
| `templates/index.html` | Page template (single file; `__ROWS__` / `__META__` / `__DIST__` filled by render.py; the Issues view fetches `issues.json`) |
| `assets/vadems_logo.jpg` | VA Dems logo in the masthead (same file as VA Pulse). The template follows VA Pulse's look: logo masthead, letter-spaced caps tagline/date/labels, ink double rule, white cards with colored left edges; links navy `#0b3253`, hover blue `#01a8df`, red for elections |
| `index.html` | Rendered page at the repo root, served by GitHub Pages |
| `CNAME` | `local.vadems.org` |
| `data/docs/<code>/<DocumentId>.pdf/.html` | Downloaded files (gitignored) |
| `data/raw/<date>/<code>/` | Saved responses (gitignored); `--offline` re-parses them |
| `logs/` | Run logs (gitignored) |

## Tables

| Table | Grain | Notes |
|---|---|---|
| `meet.Meeting` | one meeting | unique on (LocalityCode, Platform, SourceId). `BodyGroup` Governing / Electoral / Planning / School / Other from name rules in `collect.py`. `Cancelled` when the title says so. FirstSeen / LastSeen per run. |
| `meet.Document` | one file of a meeting | DocType Agenda / Minutes / Packet / Other; unique on (MeetingId, DocType, Url). Text columns filled in phase 2, Summary / Flags / AnalyzedOn in phase 3; AppointmentsOn in phase 5. |
| `meet.Appointment` | one board-seat action stated in a file | Board, Action (Vacancy / TermEnding / Pending / Appointed / Reappointed / Resigned), PersonName, District, TermEnd (as written), Detail; from `analyze.py --appointments`. |
| `meet.NewsItem` | one news story (by URL) | Outlet, Title, Summary (the feed's own, trimmed), PublishedOn (UTC), FetchedOn, TaggedOn, LocalGov, Category, Topic. Headline + summary + link only, never article text. `meet.NewsLocality` (NewsId, LocalityCode): the localities a story is about. |
| `meet.Issue` | one local issue tagged in a file | Rank (1-5), Category (analyze.py `ISSUE_CATS`), Label (4-12 words, specific), Stage (Public hearing / Vote / Decided / Discussion / Presentation), Major, Topic (2-5 words, `--topics`); from `analyze.py --issues`; `Document.IssuesOn` marks a file done. Delete a document's Issue and Appointment rows before the document. |

## Sources (phase 1)

- **Agenda Center (CivicPlus):** one `/AgendaCenter` page per locality lists every body, each meeting's date, title and
  agenda / minutes links (`/AgendaCenter/ViewFile/Agenda/_MMDDYYYY-ID`). SourceId = the row's numeric id. Localities whose
  governing body stopped posting before 2026 (`MeetingsGovLatest`) are skipped (Surry).
- **CivicClerk:** public OData API `https://<slug>.api.civicclerk.com/v1/Events?$filter=startDateTime ge … and
  startDateTime le …&$orderby=startDateTime`, 15 per page, follow `@odata.nextLink`. Each event has `categoryName` (body)
  and `publishedFiles` (type Agenda / Agenda Packet / Minutes, `fileId`). File URL:
  `/v1/Meetings/GetMeetingFileStream(fileId=N,plainText=false)`. Times are local wall-clock with a Z suffix.
  robots.txt allows all (content signal ai-train=no; summarizing is not training). Some agendas are posted "with Actions
  Taken".
- **eSCRIBE (Gloucester, phase 5, 2026-12-11):** one JSON POST to the public calendar's own data call
  `<MeetingsUrl>/MeetingsCalendarView.aspx/GetCalendarMeetings` with `{calendarStartDate, calendarEndDate}` returns every
  meeting in the window with `MeetingDocumentLink` (Type Agenda / AgendaCover / AdditionalDocuments / Video; files at
  `/FileStream.ashx?DocumentId=N`). Read-only, no login; robots.txt and the 10 s delay apply (`Fetcher.post_json`).
  Agenda = the PDF, else the HTML agenda page. Minutes sit under AdditionalDocuments, picked by title ("minutes",
  "MIN 11-10-26"); Word files and the rest are Other. SourceId = meeting GUID. First load: 48 meetings, 88 documents.
  Loudoun lists eSCRIBE in `MeetingsOther` but has no known eSCRIBE URL (pub-loudoun 404s), so it is not read.
- **SitePDF (2026-12-12):** `site_pdf()` reads the locality's own listing page(s) (`MeetingsUrl`, ' | ' between
  pages): a link counts when its text, file name or table row says agenda / minutes / packet (or the page is a minutes
  page) and carries a date, which is the meeting date. Notices, applicant calls and speaker lists are skipped. Body =
  nearest heading above the link that names a body, else from the page URL (Planning / Electoral / ...), else the
  governing body. Same body + date = one meeting; SourceId = `<date>|<body>`. A packet stands in as the Agenda when there
  is none (fetch_docs reads Agenda and Minutes only). `<base href>` is honored (Revize sites: Buckingham, Carroll).
  Fairfax: the listing pages (2026 + 2027) link meeting pages, not files, so pages whose URL carries a date in the window
  are followed (at most 25); body from the URL (each committee its own meeting); Final Board Package = Agenda, Board
  Summary = Minutes. Arlington: meetings portal; `DownloadFile` links are rewritten to `DownloadFileBytes` (the first is
  a "please wait" page). 16 localities: Amelia, Arlington, Bland, Brunswick, Buckingham, Buena Vista, Carroll,
  Covington, Fairfax, Lee, Lunenburg, Nottoway, Prince Edward, Smyth, Sussex, Tazewell. Not usable (va-boards sql/05):
  Alexandria, Bath, Buchanan, Galax, Greensville, King & Queen, Richmond County (NotFound), Northampton (BoardDocs);
  Stafford is CivicClerk (tenant staffordcova). Bland's files are scanned (NoText). First load: 199 meetings incl.
  Stafford, 227 files analyzed, $0.24.
  Henrico added 2026-12-13 (17 SitePDF localities): `henrico.gov/supervisors/supervisors-agenda-o-gram/` lists the
  Board of Supervisors agenda, Agend-O-Gram summary and regular/special minutes PDFs (video stays on Swagit); parsed
  with no code change. Board of Supervisors only (Planning Commission not on that page).
  Southampton added 2026-12-13 (18): `bos_meeting_minutes_2026.php`, minutes only (about a month behind). Its agendas
  sit on per-meeting pages split into one PDF per item, which the reader doesn't join. The listing page is yearly: add
  the 2027 page (added 2026-12-29; the 2026 page stays for December minutes); add 2028 in January 2028.
- **NotFound re-survey (2026-12-12):** the first inventory crawl missed Agenda Center pages that homepages don't link
  (try `<Website>/AgendaCenter` on any CivicPlus site) and CivicClerk embeds (`clerkEmbedProps = {"tenant": ...}` in the
  page). Added: Craig, Northumberland, Shenandoah, Petersburg (City Council stopped posting there in March 2024; other
  boards current), Poquoson (Agenda Center); Amherst, Danville, King William (CivicClerk). Portsmouth runs the older
  CivicClerk V8 (no `/v1/Events` API, 404) and is not read. A new locality's backlog needs a hand run with
  `--days-back 90` (collect, fetch_docs, analyze); the daily run looks back 14 / 30 days.
  History back to mid-June 2026 was loaded with `--days-back 180` (2026-12-14); the page and Issues view still show 90 days.
- **DocumentCenter + Error re-check (2026-12-12):** Mathews, Spotsylvania, Martinsville embed CivicClerk on their
  meeting pages (read as CivicClerk). CivicPlus Document Center folders load their file lists from
  `/Admin/DocumentCenter/Folder/GetDocumentsForAFolder`, which robots.txt disallows, and the files are not in the
  sitemap, so Document Center is not read (Dickenson). Franklin City moved to franklinva.gov: `agenda_center()` now
  resolves links against `MeetingsUrl`'s host (falls back to `Website`); its City Council last posted there July 2026.
  Staunton 403s (Blocked); Fluvanna and Giles are unreachable from the VM (Error).
- **Laserfiche + leftovers re-check (2026-12-14):** Salem was listed as Laserfiche with CivicClerk only in
  `MeetingsOther`, so it was never read; switched to CivicClerk (76 localities). Backfill `--days-back 180`: 22 meetings,
  50 documents, 33 files summarized, 15 appointment rows, 97 issues, about $0.03. Virginia Beach (`edocs.vbgov.com`) and
  Pittsylvania (`weblink.pittgov.net`) run Laserfiche WebLink with no robots.txt (reader built the same day, below). Norton's Agenda Center is empty and its WebLink needs a login; Surry's
  Agenda Center stopped in 2023; Giles and Fluvanna still fail to connect. Lesson: check `MeetingsOther` for a platform
  we already read.
- **Laserfiche reader (2026-12-14):** `collect.py laserfiche()` reads WebLink 10/11 (Angular apps) through the same
  public JSON call the portal makes, `FolderListingService.aspx/GetFolderListing2` (POST; no cookie needed; results are
  padded with nulls). `MeetingsUrl` = Browse.aspx URL(s) with `repo=` and optionally `id=` (start folder), ' | '
  between; only such rows are read (`sources()`), so Norton (login) is not. Year folders, and year spans like
  "1990-1999", are opened only when they overlap the window; Presentations and Summary Actions folders are skipped.
  Meeting = date + body + `lf_label(name)` (the file name less date, file-type and body words, sorted), so Business
  Meeting and Work Session on one date stay apart and "FORMAL SESSION AGENDA" joins "INFORMAL AND FORMAL SESSION
  MINUTES". Kind from the name, else the folder ("...Minutes/2026"); DRAFT and closed-session files are Other; a packet
  stands in as the Agenda. Electronic files (PDF) are `ElectronicFile.aspx` and fetched as usual; scanned documents are
  `DocView.aspx`, and fetch_docs reads their OCR text one page at a time (`DocumentService.aspx/GetTextHtmlForPage`,
  500 past the last page) up to `LF_PAGES` (Agenda 6, Minutes 15), saved as `<DocumentId>.txt`.
  **Virginia Beach** (repo CityClerk): City Council agendas (300-600-page packets) and minutes, scanned. 180-day
  backfill: 21 meetings, 41 documents, 393 page requests (~65 min at 10 s), 40 summarized, 149 appointment rows, 128
  issues, about $0.06. **Pittsylvania** (repo PittGovDocs, WebLink 10): folders BOS Agendas (no 2026 folder; agendas
  live in Board Packets), Board Packets, Minutes ("MM-DD-YYYY Business Meeting - FINAL"), Planning Commission Minutes
  and Packets (nothing in 2026). Backfill: 12 meetings, 19 PDFs, 9 appointment rows, 68 issues, about $0.03. Page now
  78 localities.
- **Coverage re-check 2026-12-29** (all 55 unread localities probed with the collector's UA + robots; web search for
  platforms behind robots-closed homepages). Added 5 (page now 83): **Augusta, James City, Roanoke City** on CivicClerk
  (county/city sites robots-closed, the CivicClerk tenants are not: look for `<tenant>.portal.civicclerk.com` before
  writing a Blocked locality off), **Essex** (Agenda Center second source: Planning, BZA, EDA; Supervisors stays on
  BoardDocs) and **Newport News** (Agenda Center second source: only the Electoral Board still posts there). Backfill
  180 days: 159 meetings, 131 files, 403 issues, 181 appointment rows, about $0.12. Still out: Granicus (Prince William,
  Fauquier, Frederick, Fairfax City, Loudoun, Manassas, Washington), Legistar (Richmond, Alexandria, Hampton, Albemarle,
  Harrisonburg; the Legistar Web API 403s us even on robots.txt, so it would need a token from the vendor or locality),
  BoardDocs (Culpeper, Montgomery, Rappahannock, Accomack, Essex BOS, Northampton, Pulaski), CivicWeb (Lexington,
  Williamsburg, Winchester, Lancaster); robots-closed own sites (Clarke, Nelson, Fredericksburg, Waynesboro, Bedford,
  Charlotte, Fluvanna...); stale Agenda Centers (Bristol 2022, Loudoun 2018, Surry 2023, Dickenson 2022); no source
  found (Alleghany, Giles, Highland, Manassas Park); Staunton's site not answering.
- Some localities use two platforms (Louisa: CivicClerk for most bodies, Agenda Center for the Electoral Board). Since
  2026-12-11 (phase 5) `sources()` adds a second AgendaCenter row (`Website` + `/AgendaCenter`) for every locality whose
  `MeetingsOther` lists AgendaCenter: Hanover, Louisa, Orange (CivicClerk main) and Bristol, Chesapeake, Falls
  Church, Hopewell, Norfolk, Suffolk (main platform blocks crawlers, so Agenda Center is their only coverage). First load:
  221 meetings, 339 documents. York was dropped from the list 2026-12-11: its Agenda Center meetings (EDA, Towing Advisory Board) were all on
  CivicClerk too, so they showed twice (va-boards sql/05; the 4 duplicates were deleted).

## Documents (phase 2)

- Laserfiche DocView documents: page text, not a file (Laserfiche reader above).
- `FetchStatus`: OK / HTML / Sparse (< 150 chars a page, mostly scanned) / NoText (scanned; `--ocr` turns it into OCR) / OCR (auto-transcribed) / NotPDF / Robots /
  HTTP nnn / Error. HTTP 5xx and Error are retried on the next run.
- Text capped at 200,000 chars. **Many Agenda Center "agenda" files are the whole packet** (Botetourt BOS 343 pages,
  Halifax 298): the agenda itself is the first few pages. Phase 3 should read only the start of each file.
- pypdf prints "Ignoring wrong pointing object" for some county PDFs; harmless.

## Summaries (phase 3)

- One API call per file: model from `MODEL` in `analyze.py`, effort low, structured JSON output `{summary, flags}`. Input is the first
  12,000 chars (`HEAD_CHARS`) plus locality, body, date and doc type. Picks FetchStatus OK / HTML / Sparse with
  `AnalyzedOn` NULL, meetings from 30 days back.
- `Summary`: 2-3 factual sentences, usually 250-450 chars. `Flags`: comma list in fixed order from elections, budget,
  landuse, schools, appointments (NULL when none). Empty summary = not a meeting document or no readable text.
- First run 2026-12-10: 298 files, 846k input / 44k output tokens, ~$0.11. Flag counts: landuse 136, budget 95,
  appointments 71, elections 24, schools 19, none 79.
- Known rough edges: "appointments" fires on some staff/personnel items; "elections" on a board electing its chair;
  some bodies post the same agenda twice (dedupe on the page, phase 4); King George HTML page 365 extracted as
  site navigation (empty summary).
- API key from the environment, as in VA Pulse.

## Appointments (phase 5)

- `analyze.py --appointments` reads every file flagged "appointments" whose `AppointmentsOn` is NULL (no date limit) and
  asks the model for one row per board-seat action the text states. Staff hiring, a board electing its own officers and
  elected offices are excluded; a closed session on appointments to a named board counts as Pending. Long files: the
  first 4,000 chars plus windows around appointment words, up to 40,000. `--redo` replaces a file's rows.
- First run 2026-12-11: 71 files, $0.05; 220 rows from 50 files in 30 localities (21 files had none). Pending 83,
  Reappointed 44, Vacancy 39, TermEnding 30, Appointed 17, Resigned 7. Most rows: EDA 21, Planning Commission 21, BZA 13,
  Board of Equalization 12.
- Rough edges: the same seat appears once per file (agenda and minutes, or an agenda posted twice); a few ex officio
  staff seats slip in (County Administrator to the DSS board, a Fire Division Chief to LEPC). In the daily run since 2026-12-11 (after analyze; feeds the Recruiter's Board openings on its Sunday build).
- Feeds the Recruiter's "Board openings" (its DECISIONS #30) and va-boards `collect_meetings.py` (named appointees).

## Issues (phase 6)

- `analyze.py --issues` tags every analyzed file (non-empty Summary) whose `IssuesOn` is NULL, no date limit: up to 5
  issues from the same first 12,000 chars as the summary. Categories in `ISSUE_CATS` (18, incl. Data centers, Energy,
  Housing, Cannabis, Government operations, Other); the prompt only allows Data centers when the text says so, puts
  settlements under Health and human services and never marks a closed session major. `--redo` replaces a file's rows.
- First run 2026-12-11: 296 files, 893 issues, $0.12. Most localities: Development and rezoning 33, Taxes and budget 29,
  Economic development 29; Data centers 9, Cannabis 9. A routine board appointment still slips in now and then (never
  major).
- render.py: near-identical labels in one locality + category are merged (joint agendas repeat items; newest kept);
  `shared` = other localities with a similar label (3+ distinctive words in common, generic words like rezoning / acres
  ignored); shared items are grouped (connected components) and groups in 3+ localities are listed.
- Page Issues view: Across Virginia (bars per category: localities any / with a major item, two newest major items),
  up to 3 spotlights (specific categories, not the broad ones, with major items in 3+ localities, most first), Shared
  across localities, Only here (major, not shared, local categories or ones major in 5 or fewer localities), and a
  locality brief (dropdown or click): top categories with "also major in N other localities", local business, shared
  items, coming up, board seats open (names left out). Link: `local.vadems.org/#issues/<Locality Name>`.
- **Topics + Rising this month (2026-12-29).** `analyze.py --topics` gives each `meet.Issue` row without one a 2-5 word
  reusable `Topic` one level below its category ("Cannabis zoning ordinance", "Polling place relocation"; sql/03).
  Labels go 120 per call per category with that category's topics in use, so names are reused; in the daily run after
  `--issues`. Backfill 11,596 issues ~$0.34. A big run drifts (names invented late only appear on recent issues and look
  new), so `--topics --merge` folds duplicate names: one call per category, largest first, against its own topics and
  the top 400 overall (212 names / 811 issues on the first pass, $0.04). Run it after any big backfill, and now and then.
- render.py `load_rising()`: block 0 = last 30 days + agendas ahead, blocks 1-3 = the three 30-day blocks before. Share =
  localities with the topic / localities with any tagged issue in that block (so a slow month isn't a drop). Rising =
  3+ localities now, 2 more than the prior monthly average, and 1.5x the prior average share; top 10 by gain in share.
  `CYCLE` regex marks budget-season topics "Yearly cycle". Also ▲/▼ per category (share up 25% / down 20%) on the
  Across table. Page: "Rising this month" at the top of the Issues view; counts statewide, the locality list narrowed
  to the district when one is picked; locality names open the brief. First run: cannabis zoning 21 localities vs 7,
  opioid settlement 16 vs 6.3, polling place relocation 6 vs 1.3.
- Feeds the Recruiter's "Local issues" tab and report section (its DECISIONS #31): last 90 days and 60 ahead per
  locality, merged the same way, with a link back to the locality's brief here.

## Local news (phase 7, step 1 2026-12-29)

- `news.py` reads every active outlet in `news_sources.json` once per run: robots.txt, 10 s per host, UA
  `va-local-news/0.1`. The `blox` group (15 papers on TownNews BLOX: Roanoke Times, Daily Progress, News & Advance,
  RTD, Free Lance-Star...) rate-limits us as a group: fetched one at a time 30 s apart, the first 429 skips the rest of
  the group for that run, and the starting paper rotates each run. BLOX feed = `/search/?f=rss&t=article&c=news/local*`
  (the local section; the default feed is mostly wire copy).
- Feed probe 2026-12-29 (scratch): 23 non-BLOX feeds read (Cardinal, Augusta Free Press, FFXnow/ARLnow/ALXnow,
  Alexandria Times, Charlottesville Tomorrow, CvilleRightNow, Richmond BizSense, WYDaily, Roanoke Rambler, Shore Daily
  News, Rappahannock Record, TV: WAVY, WRIC, WFXR, WJHL, WHSV, WDBJ7, NBC29, NBC12, WSLS). No usable feed: Virginian-
  Pilot, Daily Press / Virginia Gazette (Tribune, empty or 403), InsideNoVa (403), Fauquier Now and Rappahannock News
  (403), Eastern Shore Post (403), WHRO, WSET, Staunton News Leader (402); Henrico Citizen, Mecklenburg Sun, Smyth
  County News, Chesterfield Observer, Gazette-Virginian didn't connect. Loudoun Now's /feed/ 404s (inactive).
- `--tag`: stories published in the last 14 days, 40 per call, with the locality list (names as render.place gives
  them), the categories and the top 400 Issue topics. First runs: 480 stories from 25 outlets, 70 local government,
  ~$0.03. Gray TV stations share wire stories (same title, different URLs): fold by title when showing them.
- Schedule: the 6:45 run fetches + tags before render; a 3:00 PM trigger on the same task fetches only (feeds hold the
  last 10-50 items; TV posts ~20 a day). Not on the page yet: step 2 = meeting links (candidate agenda items, same
  locality + category within 45 days, a Haiku check picks one or none) + News tab; step 3 = "In the news" in briefs.

## Page (phase 4)

- **Page weight (2026-12-29).** The Issues view's data (issues, board openings, Rising) is in `issues.json`, fetched
  when the Issues view opens or once the page is idle (`requestIdleCallback`), with `?v=META.issuesV` so Cloudflare
  never serves a stale copy. Issues are packed (field list + tables of repeated strings + rows) and unpacked in the
  page into the same objects; `meet` MeetingId dropped (unused). index.html 1.73 MB -> 482 KB (268 KB -> 92 KB
  compressed); issues.json 559 KB (140 KB compressed). Headless Edge, 375 px: parse + script 300 -> 260 ms; Issues draw
  105 -> 22 ms once fetched. Most of the remaining time is drawing the meetings list. A missing issues.json shows "The
  issues didn't load" in the Issues view; Meetings still works. Opening index.html as a file (file://) can't fetch
  issues.json: serve the folder (`python -m http.server`) to test the Issues view; the Toolkit shot does this.

- Meetings | Issues switch (Issues: see phase 6). Meetings views: Coming up (today on, ascending) / Past 30 days. Filters: topic flag, body group (default Governing +
  Electoral + Planning + School; Other hidden), district, locality, text search.
- **District filter (2026-12-14):** one dropdown, grouped Congressional / Senate / House Districts, listing only
  districts with a locality on the page. `render.py load_districts()` counts registered voters per locality and
  district from `meet.LocalityDistrict` (sql/02: built from the registrar's own fields in `Voter.dbo.RVL`,
  CONG_CODE_VALUE / STSENATE_CODE_VALUE / STHOUSE_CODE_VALUE, current lines; render EXECs the refresh procedure first,
  which rebuilds only after a new monthly RVL load); a locality is in a district with 100+ of its
  voters there (`DIST_MIN`, drops address slivers), "(part)" when it also has voters elsewhere. A district limits the
  Meetings view, the Elections rail and the Issues view to its localities, hides other localities in the locality list,
  and shows a note naming its localities (part / not read yet). Meetings are for the whole locality, and the note says so.
  In the Issues view the summary is headed with the district ("Across House District 84", 2026-12-15), its counts,
  spotlights and Only here compare the district's localities, and a brief's back button returns to the district.
- Elections rail (follows the district filter): Electoral board meetings plus items flagged `elections` from the four main groups (not Other: those
  are mostly boards electing officers). 8 nearest to today; 3 on phones.
- Published 2026-12-11 to GitHub Pages; local.vadems.org live since the Cloudflare CNAME (proxied) was added that evening. First daily run by hand:
  1.5 min, 262 meetings re-read, 0 locality errors, 394 meetings on the page.

## Daily run

- Task Scheduler **"VA Local Daily"**, 6:45 AM (after VA Pulse 6:00, 2028 Watch 6:30) and 3:00 PM (news fetch only:
  `run_daily.bat` takes any start after noon, or the argument `news`, as news-only), runs
  `C:\repos\intel\va-local\run_daily.bat` as brenner_tobe, only while logged on (like Poll Tracker). 1 h limit;
  runs late if the VM was off at 6:45. Triggers have no UTC offset (fixed 2026-12-29), so they stay on clock time across DST.
- A run takes ~1.5 min when there is nothing new; analyze costs a few cents on days with new files
  (`logs\usage.log`).
- Each run commits `index.html` ("Daily update YYYY-MM-DD") and pushes to `main`; only `index.html` is committed by
  the task. Code changes are committed by hand.
- Check a run: `logs\run_YYYY-MM-DD.log`, or `Get-ScheduledTaskInfo -TaskName 'VA Local Daily'` (LastTaskResult 0).

## Workflow

```
sqlcmd -S INSTANCE-1 -E -d Elected_VA -I -b -i sql\01_create_meet_tables.sql
python pipeline\collect.py                      # dry run, counts per locality
python pipeline\collect.py --locality 199 109   # subset
python pipeline\collect.py --offline --commit   # write what today's run saved
python pipeline\fetch_docs.py                   # new agenda/minutes files -> text
python pipeline\analyze.py                      # new text -> summary + flags (~1 API call per file)
python pipeline\analyze.py --appointments       # flagged files -> meet.Appointment
python pipeline\analyze.py --issues             # analyzed files -> meet.Issue
python pipeline\render.py                       # -> index.html (--min-meetings N guard)
run_daily.bat                                   # all of the above + push (call by full path; CRLF line endings)
```
