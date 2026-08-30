# A-share PIT Top30 reduction — approved fork extension

Rule freeze: 2026-08-30. Evidence cutoff: the input bundle's `freeze_at`, not
the rule-freeze date. This is research triage, not an investment recommendation.

## Ownership and scope

The user approved this extension after the 2020-03-23 full-market smoke
produced 114 strict passes and 2 review exemptions. No return data was used
to choose this rule. This is a **fork extension**, not a claim that the
unmodified upstream quality screen already produces a Top30.

The canonical `skills/quality-screen.md` and its seven exclusion tests remain
unchanged. The existing `a_share_pit_quality_screen.py` still emits an unranked
result. The separate `a_share_pit_top30.py` executes that same screen, then
reduces only its eligible output. No ASV3, Qlib, price-action, news, Agent,
sector quota, or portfolio code participates in this step.

## Frozen non-compensatory order

1. `PASS_STRICT` before `REVIEW_EXEMPT`. A review exemption stays review-only;
   it never becomes a strict pass or a purchase authorization.
2. Within the same status, higher upstream long-window average ROE first.
3. Only when ROE is equal, higher five-year average OCF/net-profit first.
4. Only when both are equal, lower five-year adjusted share dilution first.
5. Complete economic ties use ascending symbol for reproducibility only.

Each lower-priority criterion is considered **only after exact equality** at
all higher priorities. There are no weights, sums, percentiles, tolerances,
or compensating trade-offs. Numeric equality uses the upstream result's
documented six-decimal values and exact `Decimal` comparisons.

The canonical screen's own summary distinguishes all-pass/high-ROE companies
from all-pass/ordinary-metric companies; ROE-first follows that stated intent.
Cash conversion and dilution are scale-free existing Berkshire checks.
Absolute cumulative FCF is kept as a gate, not a sort key, because ranking its
currency amount would favor company size. Gross/net margins and interest
coverage remain gates, avoiding extra cross-sector ranking preferences and
special numerical values for banking/insurance N/A or zero interest.

The cap is configured in `config/a_share_pit_top30_policy.json` (currently 30).
Fewer eligible companies produce fewer candidates, including an empty list.
`REJECT` and `UNKNOWN` are never used to fill the quota. Every eligible
company's reduced rank and selected/not-selected reason is preserved; the
full upstream screen is saved separately and never overwritten.

## Execution and verification

```text
python3 tools/a_share_pit_top30.py --input INPUT.json
  --phase3-attestation ATTESTATION.json --screen-output SCREEN.json
  --output TOP30.json
```

Formal execution requires clean committed screen, reducer, policy, and this
document in the approved fork lineage. It re-executes the screen from the
released PIT input; a caller-supplied self-hashed candidate list is not accepted.
Outputs bind the workflow, adapter, reducer, policy, input, release and screen
hashes. Existing output paths are refused. Any input, identity, or numeric
error stops without retry, threshold relaxation, or fallback.

Tests must prove permutation invariance, cap/no-fill behavior, strict-before-
review priority, lexicographic non-compensation, exact-tie stability, unchanged
upstream classifications, and rejection of invalid or test-only results.

## Limits and references

This is a pre-registered quality-priority baseline, not a fitted Alpha formula.
ROE may still reflect leverage, sector structure or exceptional accounting;
quality does not establish attractive valuation or entry timing. This rule
therefore needs candidate-return and downstream-portfolio tests before any
performance conclusion. No empirical improvement is asserted here.

- The pinned `skills/quality-screen.md` owns all seven tests and exemptions.
- [Gurobi's multi-objective documentation](https://docs.gurobi.com/projects/optimizer/en/current/features/multiobjective.html)
  distinguishes priority/lexicographic objectives from blended weighted ones;
  this implementation needs no optimization package.
- [MSCI Quality Indexes](https://www.msci.com/indexes/group/quality-indexes)
  uses profitability among its quality descriptors. This provides context for
  ROE as a quality measure, not evidence for this fork's ordering or A-share returns.
