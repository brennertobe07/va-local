# VA Local — Reference

Daily feed of Virginia local public bodies' agendas and minutes. Companion to VA Pulse (news) and fed by va-boards'
meeting-platform inventory.

## Where it lives

- Repo: `C:\repos\intel\va-local\` (local git, no remote yet).
- Data: `Elected_VA` on INSTANCE-1, schema `meet`.
- Sources: `Elected_VA.boards.SourceInventory` `Meetings*` columns, filled by
  `C:\repos\elections\va-boards\sql\05_meetings_platform.sql` (inventory of 2026-12-10).

## File map

| File | Purpose |
|---|---|
| `CLAUDE.md` | Index and rules |
| `docs/PLAN.md` | Phases and status |
| `docs/REFERENCE.md` | This file |
| `sql/01_create_meet_tables.sql` | `meet.Meeting` and `meet.Document` (re-runnable) |
| `pipeline/collect.py` | Phase 1: meetings + document links from Agenda Center and CivicClerk; dry run by default, `--commit` writes |
| `pipeline/fetch_docs.py` | Phase 2: download Agenda / Minutes files (never packets) for meetings from 30 days back, extract text (pypdf; HTML agendas via BeautifulSoup) into `meet.Document`; `--retry-notpdf`, `--offline`, `--limit` |
| `data/docs/<code>/<DocumentId>.pdf/.html` | Downloaded files (gitignored) |
| `data/raw/<date>/<code>/` | Saved responses (gitignored); `--offline` re-parses them |
| `logs/` | Run logs (gitignored) |

## Tables

| Table | Grain | Notes |
|---|---|---|
| `meet.Meeting` | one meeting | unique on (LocalityCode, Platform, SourceId). `BodyGroup` Governing / Electoral / Planning / School / Other from name rules in `collect.py`. `Cancelled` when the title says so. FirstSeen / LastSeen per run. |
| `meet.Document` | one file of a meeting | DocType Agenda / Minutes / Packet / Other; unique on (MeetingId, DocType, Url). Text columns (phase 2) and Summary / Flags (phase 3) empty until then. |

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
- Some localities use two platforms (Louisa: CivicClerk for most bodies, Agenda Center for the Electoral Board). Phase 1
  reads only `MeetingsPlatform`; `MeetingsOther` lists the rest (phase 5).

## Documents (phase 2)

- `FetchStatus`: OK / HTML / Sparse (< 150 chars a page, mostly scanned) / NoText (scanned) / NotPDF / Robots /
  HTTP nnn / Error. HTTP 5xx and Error are retried on the next run.
- Text capped at 200,000 chars. **Many Agenda Center "agenda" files are the whole packet** (Botetourt BOS 343 pages,
  Halifax 298): the agenda itself is the first few pages. Phase 3 should read only the start of each file.
- pypdf prints "Ignoring wrong pointing object" for some county PDFs; harmless.

## Workflow

```
sqlcmd -S INSTANCE-1 -E -d Elected_VA -I -b -i sql\01_create_meet_tables.sql
python pipeline\collect.py                      # dry run, counts per locality
python pipeline\collect.py --locality 199 109   # subset
python pipeline\collect.py --offline --commit   # write what today's run saved
python pipeline\fetch_docs.py                   # new agenda/minutes files -> text
```
