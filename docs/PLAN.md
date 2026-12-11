# VA Local — build plan

Agreed 2026-12-10. Each phase stops for review.

| # | Step | API calls | Status |
|---|---|---|---|
| 1 | Repo, `meet` tables, `pipeline/collect.py` with Agenda Center + CivicClerk readers for the ready localities; meeting rows and document links only | none | **done 2026-12-10**: 887 meetings, 1,329 document links, 38 localities |
| 2 | Download new Agenda and Minutes files (not packets), extract text with pypdf into `meet.Document.DocText` | none | **done 2026-12-10**: 319 recent files → 274 PDF text + 21 HTML agendas; 19 scanned/sparse, 5 not readable, 2 HTTP 500 retried OK |
| 3 | `analyze.py`: 2–3 line summary per new document, flags (elections, budget, landuse, schools, appointments); cheapest model that does it well; cost logged like VA Pulse | 1 per file | **done 2026-12-10**: 298 files summarized with Claude Haiku 5.5 (first 12k chars each), $0.11 in all; 2 came back empty |
| 4 | `render.py`: the mockup design on real data → public GitHub Pages; daily task ~6:45 AM after VA Pulse | — | **done 2026-12-11**: public repo brennertobe07/va-local, Pages at local.vadems.org (Cloudflare CNAME by Brenner); task "VA Local Daily" 6:45 AM runs `run_daily.bat` |
| 5 | More readers: Granicus, Legistar, IQM2, BoardDocs (~20 localities); localities on two platforms; appointments/vacancies → Recruiter | — | **started 2026-12-11**: Granicus, Legistar, BoardDocs, CivicWeb, IQM2, NovusAgenda refuse crawlers (robots.txt); only eSCRIBE (Gloucester) allows it. Second-platform Agenda Center pages added for 10 localities (221 meetings). eSCRIBE reader for Gloucester (48 meetings). Appointments step 1: `analyze.py --appointments` → `meet.Appointment` (220 rows, 30 localities). Open: step 2 Recruiter "Board openings" list; step 3 named appointees → va-boards |

Defaults: store every body; the page leads with governing body, electoral board, planning, school board. First run loads
90 days back and 60 ahead; after that the page shows what is new since the last run.

Mockup (private Claude artifact): https://claude.ai/artifact/78CtZ2XtEG8PHLQG7occdT
