# FMHY Rejected Links — Audit / TODO / Plan

## Status (2026-12-07)
- Active PR: https://github.com/Thenewchicken55/FMHYRejectedLinks/pull/5 (`feat(data): add resumable link recheck and richer metadata`)
- Branch/worktree note: this file was created on `improve/link-recheck-metadata` after the PR commit.

## What was implemented now
- Added `recheck_links.py` for resumable, batched rechecks of existing URLs (status/metadata refresh, conservative retryable classification, checkpoint file).
- Enriched fetch/build metadata: `last_checked`, `status_class`, `domain`, `final_url`, `content_type`, `response_ms`, cleaned summaries.
- Safer URL normalization for dedupe (preserve path case, drop fragments/default ports).
- `build_final_dataset.py` now emits JSON payload with `generated_at`, `count`, `items` and richer per-link fields.
- Site now shows domain/last-checked/final URL, searches domain/final URL, and guards non-http(s) hrefs.
- Workflow hardening: UTC checkpoint (`Z`), scoped Discord token step, pip cache, py_compile/data sanity checks; added scheduled `recheck-links.yml` (bounded batch PR flow).

## High-priority remaining issues
- [ ] **Data/history bloat**: generated CSV/JSON/progress/raw exports are tracked and rewritten (repo/.git already large). Move to artifact/release/generated-branch strategy; keep only source + small fixtures in git.
- [ ] **Full-link validation is still incomplete**: recheck workflow is bounded (`--limit`); needs long-run batching strategy and status history (not just latest status/fail_count).
- [ ] **Transient-vs-dead policy**: 401/403/429/5xx/timeouts are marked uncertain; add retry/backoff + per-domain throttling and a promotion rule (e.g. dead only after N consecutive failures / 404/410).
- [ ] **SSRF/safety hardening in fetchers**: block private/link-local IPs after DNS resolution, cap redirects/body size more strictly, set per-host concurrency, and document safe-use.
- [ ] **Schema/contract tests**: no automated tests. Add pytest for URL normalization, junk filtering, summary cleaning, parser extraction, build schema invariants, and site JSON compatibility.
- [ ] **Script duplication**: `extract_links.py` / `extract_links_fast.py` / `generate_summaries.py` duplicate logic and drift from main schema. Consolidate into shared module (`fmhy_links/` or `scripts/lib/`).
- [ ] **CI supply-chain**: pin action SHAs and verify DiscordChatExporter checksum before execution.
- [ ] **Stale automation branches**: old `origin/automation/data-refresh-*` branches/PRs are stale/conflicting data snapshots; close/supersede after confirming data is in main.

## Similar repos / inspiration (for implementation ideas)
- `Tyrrrz/DiscordChatExporter` (export format/CLI behavior) — keep parser fixtures against real exporter HTML variants.
- `ArchiveBox/ArchiveBox` / `linkchecker/linkchecker` (link checking/archival patterns) — borrow retry/status taxonomy/metadata capture ideas, but keep this project lightweight.
- `lycheeverse/lychee` (fast link checking) — useful reference for CI link-check UX and retry classification; could be used as an optional validator for sampled URLs.
- FMHY ecosystem repos (`fmhy/FMHY`, `fmhy/edit`) — align metadata/tagging conventions with how FMHY categorizes resources.

## Plan (next implementation steps)
1. **Stabilize data model**: define a single `LinkRecord` schema (CSV columns + JSON fields), add migration/defaults, and make `run_overnight.py`/`recheck_links.py`/`build_final_dataset.py` use it.
2. **Safety + reliability**: add DNS/IP guard, redirect limit, per-domain rate limiter, retry/backoff with `Retry-After`, and explicit status taxonomy (`alive/uncertain/dead/blocked`).
3. **Tests + CI**: add `pytest` + fixtures (small HTML export, sample CSV rows), run in GitHub Actions on PR/push; add data-sanity job for refresh/recheck PRs.
4. **Repo hygiene**: stop tracking generated artifacts (or move to release artifact), add `.gitattributes`/LFS policy only if needed, and document rebuild commands.
5. **Site UX**: add filters (alive/uncertain, domain), sort options, “last checked” legend, and small stats panel from JSON metadata.
6. **Ops**: auto-close stale automation PR branches, add workflow summary/artifact logs, and pin action SHAs/check exporter checksum.
