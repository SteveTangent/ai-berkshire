---
name: a-share-pit-quality-screen
description: Run AI Berkshire's locked seven-metric quality exclusion screen on an immutable historical A-share point-in-time input bundle. Use for strict A-share quality-screen replay or candidate triage. Do not use for data download, ranking, Top-N selection, price signals, portfolio construction, trading, or ASV3/Qlib/Council/Agent workflows.
---

# A-share PIT Quality Screen

This is a Codex-only, hand-written wrapper around the canonical
`skills/quality-screen.md`. It does not replace or modify that upstream source.

## Run

1. Require a frozen `AsharePITQualityScreenInput.v1` JSON bundle. Do not build
   missing financial facts inside this Skill. Its source role must be exactly
   `neutral_pit_source`; strategy and ranking sources are forbidden.
2. Before running, verify the exact upstream commit, approved fork URL, actual
   fork `HEAD`, canonical workflow hash, adapter hash, input hash, frozen
   calendar hash, and historical universe recorded in the bundle. The formal
   CLI refuses an adapter or canonical workflow that is uncommitted or dirty,
   an unapproved fork origin, or a fork whose `HEAD` does not descend from the
   locked upstream commit.
3. Require evidence-bound security-master and latest-available annual-period
   records. Every source record must preserve its raw value/unit, explicit
   normalization multiplier, publication/availability timestamps, record hash,
   and revision predecessor hash. Every known input-record layer rejects unknown
   fields. Annual facts cannot be published or observable before their report
   period ends. Do not infer company type, listing status, annual anchor, or a
   missing disclosed ROE.
   The annual availability index and calendar receipt only prevent accidental
   omission inside this adapter. Their truth and completeness must be attested
   separately in Phase 3 by a frozen neutral-exporter identity, ledger slice,
   immutable input hash, and acceptance report. The adapter accepts only a
   `PASSED` sidecar that binds those hashes, the same freeze time and five zero
   violation counts. That exact binding must also appear in the committed,
   clean `config/a_share_pit_phase3_release.json`; a caller-generated self-hash
   is not approval. Missing, unapproved, dirty, or invalid evidence blocks
   without fallback. Test-only execution can never release an artifact.
   Code-identity verification is not data-attestation proof.
4. Require sorted full-member and screened-symbol lists with recomputed counts
   and hashes. Companies must exactly equal the screened list, which must be a
   subset of the historical member list. Accept only Shanghai `600/601/603/605`
   and Shenzhen `000/001/002/003` mainboard prefixes; exclude ChiNext, STAR,
   and B shares. All timestamps must use China-market `+08:00`.
   Calendar sessions must be Monday-Friday 09:30 opens from a complete audited
   official slice receipt; this adapter does not embed or infer holiday dates.
5. Treat a share-action adjustment as complete only when a hashed reconciliation
   record exactly binds the symbol, freeze date, validated action payload hashes,
   snapshot IDs, and coverage dates. A latest share snapshot older than 31 days
   at freeze is `UNKNOWN`.
   Do not carry a post-freeze delisting date on an active historical member.
   Only validated `passed` actions may be reconciled, and duplicate same-day
   same-type economic actions are blocked.
   `daily_basic.total_share` snapshots must be dated on a frozen calendar
   session, cannot be published or observable before that date, and same-day
   timestamp evidence cannot precede 15:00; date-only evidence becomes usable
   only at the next frozen session open.
6. Run `python3 tools/a_share_pit_quality_screen.py --input <bundle>
   --phase3-attestation <attestation> --output <result>` from the locked AI
   Berkshire fork. The output path must not already exist. Without the sidecar,
   output remains `BLOCKED_PENDING_PHASE3_ATTESTATION` and
   `eligible_for_phase4=false`.
7. Treat exit code `2` as `BLOCKED`. Do not retry with current data, WebSearch,
   a model, another strategy, or an ASV3 fallback.
8. Preserve the immutable result and both content hashes before any downstream
   experiment reads it.

## Output contract

- Decisions are only `PASS_STRICT`, `REVIEW_EXEMPT`, `REJECT`, or `UNKNOWN`.
- `strategy_rank` is always `null`; lexical symbol ordering is transport-only.
- `REVIEW_EXEMPT` is not a strict pass or an investment recommendation.
- Interest coverage uses direct EBIT only when it exists for the anchored annual
  year; otherwise it uses that same year's total-profit-plus-interest fallback.
- Exemption B reaches review only when its high-gross-margin precondition is
  paired with latest-two net margins at least 5% or a strict three-year rise.
- Missing, conflicting, future-visible, or untraceable inputs never become a pass.

## Boundaries

Do not call Agent, Council, DeepSeek, WebSearch, V11, CZSC, Qlib, live quote
tools, `stock_screener.py`, or momentum backtests. Do not score, rank, backfill,
interpolate, tune thresholds, construct positions, or place orders. This Skill
is research triage only; passing the screen does not establish Alpha.
