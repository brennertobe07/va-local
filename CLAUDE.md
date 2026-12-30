# CLAUDE.md — VA Local (intel/va-local)

A daily feed of what Virginia's **local public bodies** posted: Boards of Supervisors, city and town councils, electoral
boards, planning commissions and school boards. Agendas and minutes are collected from each locality's meeting platform,
auto-summarized and rendered as one static page. The local-meetings companion to VA Pulse (`C:\repos\intel\va-pulse`).

**This file is the index. `docs/REFERENCE.md` is the detail; `docs/PLAN.md` is the build plan.** Read them before
non-trivial work.

## Rules

- **Sources come from `boards.SourceInventory`** in `Elected_VA` (owned by `C:\repos\elections\va-boards`): the
  `Meetings*` columns say which platform each locality uses. Fix the inventory there, not here.
- **Polite collection.** robots.txt first for every host, at least 10 s between requests to a host, public pages only,
  no logins or forms. Only fetch files that are new.
- T-SQL on INSTANCE-1 (`Elected_VA`, schema `meet`), Windows auth, no credentials in code. The API key comes
  from the environment, as in VA Pulse.
- local.vadems.org is behind Cloudflare Access with the standard staff policy (Brenner 2026-12-15; public 2026-12-10 to 12-15). **The repo is public**
  (github.com/brennertobe07/va-local, Pages from `main`): never commit data/, logs/ or anything sensitive. Meeting
  records are public; keep it to what the bodies posted.
- Daily task "VA Local Daily" 6:45 AM runs `run_daily.bat` and pushes `index.html` + `issues.json`; it commits nothing
  else. Its 3 PM trigger only fetches news feeds (`news.py`). News: headline, feed summary and link only.
- Single-file HTML, no build step. Ask before adding a script or dependency.
- Step by step: each phase in `docs/PLAN.md` stops for Brenner's review.
