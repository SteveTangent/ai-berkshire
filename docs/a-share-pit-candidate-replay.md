# Approved historical candidate replay

Phase 5 runs the same canonical quality-screen, PIT adapter and approved
non-compensatory reducer. No quality formula, gate, exception or ranking priority
changes. `tools/a_share_pit_candidate_replay.py` only reads losslessly compressed
inputs and writes compressed full screens plus readable immutable Top30 outputs.

Data approval is separate from the Phase 4 smoke release. The committed
`config/a_share_pit_phase5_release.json` must enumerate exact input, source-slice,
manifest, row-set receipt, acceptance and attestation hashes, with status
`APPROVED_FOR_PHASE5_CANDIDATE_STUDY`. A Phase 4 release cannot authorize Phase 5.
The adapter's new optional release path is restricted to those two committed
paths. An arbitrary path, unapproved input or mutated file blocks the run.

Compression is transport only: bounded input size, deterministic gzip metadata,
unchanged parsed JSON, original canonical hashes, atomic output, no overwrite.
The seven check implementations and reducer policy are unchanged. The `_check`
periods annotation now permits date strings already emitted by the stale-share
diagnostic; this is a type correction, not a runtime or economic change.

This entry point uses no network, model or return labels. Candidate event returns
and continuous account returns belong to separate experiments and cannot be
interchanged. No claim of out-of-sample Alpha follows from a development replay.
