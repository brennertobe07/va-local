# VA Local — build plan

Agreed 2026-12-10. Each phase stops for review.

| # | Step | API calls | Status |
|---|---|---|---|
| 1 | Repo, `meet` tables, `pipeline/collect.py` with Agenda Center + CivicClerk readers for the ready localities; meeting rows and document links only | none | **done 2026-12-10**: 887 meetings, 1,329 document links, 38 localities |
| 2 | Download new Agenda and Minutes files (not packets), extract text with pypdf into `meet.Document.DocText` | none | **done 2026-12-10**: 319 recent files → 274 PDF text + 21 HTML agendas; 19 scanned/sparse, 5 not readable, 2 HTTP 500 retried OK |
| 3 | `analyze.py`: 2–3 line summary per new document, flags (elections, budget, landuse, schools, appointments); cheapest model that does it well; cost logged like VA Pulse | 1 per file | **done 2026-12-10**: 298 files summarized with Claude Haiku 5.5 (first 12k chars each), $0.11 in all; 2 came back empty |
| 4 | `render.py`: the mockup design on real data → public GitHub Pages; daily task ~6:45 AM after VA Pulse | — | **done 2026-12-11**: public repo brennertobe07/va-local, Pages at local.vadems.org (Cloudflare CNAME by Brenner); task "VA Local Daily" 6:45 AM runs `run_daily.bat` |
| 5 | More readers: Granicus, Legistar, IQM2, BoardDocs (~20 localities); localities on two platforms; appointments/vacancies → Recruiter | — | **started 2026-12-11**: Granicus, Legistar, BoardDocs, CivicWeb, IQM2, NovusAgenda refuse crawlers (robots.txt); only eSCRIBE (Gloucester) allows it. Second-platform Agenda Center pages added for 10 localities (221 meetings; York dropped later, it duplicated CivicClerk). eSCRIBE reader for Gloucester (48 meetings). Appointments: `analyze.py --appointments` → `meet.Appointment` (220 rows, 30 localities) → Recruiter "Board openings" (its DECISIONS #30) and named appointees → va-boards (`collect_meetings.py`, weekly before the Recruiter build). **Done 2026-12-11.** SitePDF reader 2026-12-12: survey of the 25 localities posting PDFs on their own sites; 16 readable from listing pages (incl. Fairfax, Arlington), Stafford is CivicClerk, 8 not usable; 199 meetings, $0.24 backfill; page now 61 localities. NotFound re-survey 2026-12-12: 8 more on existing readers (Agenda Center not linked from homepages: Craig, Northumberland, Shenandoah, Petersburg, Poquoson; CivicClerk: Amherst, Danville, King William), 239 meetings, $0.19; page now 69 localities |
| 6 | Local issues: Claude tags each analyzed file with up to 5 issues (category, label, stage, major); Issues view on the page (across Virginia, spotlights, shared across localities, only here, locality brief); later a "Local issues" section in the Recruiter reports | 1 per file | **done 2026-12-11** (steps 1-3): `meet.Issue`, `analyze.py --issues` in the daily run (296 files, 893 issues, $0.12 backfill), Issues view live. Mockup first (scratch, King George brief). Step 4 done 2026-12-12: Recruiter Local issues tab + report section (its DECISIONS #31). Open: trends once ~2 months are tagged |

Defaults: store every body; the page leads with governing body, electoral board, planning, school board. First run loads
90 days back and 60 ahead; after that the page shows what is new since the last run.

Mockup (private Claude artifact): https://claude.ai/artifact/78CtZ2XtEG8PHLQG7occdT
