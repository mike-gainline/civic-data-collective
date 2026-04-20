# HANDOFF — Civic Data Collective

**Last session:** 2026-04-19 (CLAUDE.md modernization)

## Current state

Both pipelines operational and running. COMMBUYS bulk scrape complete; daily
incremental via cron at 7am. MA Legislature: ~8,400 bills scraped with PDFs
downloaded (~20GB). RAG corpus built and live in S3. Public site deployed
to civicdatacollective.org. Repo is public on GitHub.

## Last action

Modernized CLAUDE.md to reference the claude-profiles system. Moved feature
inventory to CHANGELOG.md and created this HANDOFF.md.

## Next intended step

See `TODO.md`.

## Mental model

- Two independent pipelines (COMMBUYS, MA Legislature) with separate
  SQLite databases and separate scrapers.
- Scraper outputs in `data/` are gitignored — regenerable from scrapes.
- RAG pipeline is a downstream consumer of both — not tightly coupled.
- Cron runs `commbuys_daily.sh` only. MA Legislature scraping is manual
  (`--append` for incremental, `--full` for bulk resume).
- All AWS resources tagged `Project=civic-data-collective,
  Environment=dev, ManagedBy=claude-code`.
- This repo is public; secrets never land in commits.
