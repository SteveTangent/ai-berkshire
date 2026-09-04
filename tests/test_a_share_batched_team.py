"""Offline tests for the capacity adapter; no provider calls or outcomes."""

from pathlib import Path
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import a_share_batched_team as B
import a_share_top10_research as R


def test_chunks_preserve_scope_and_avoid_single_company_batch():
    values = [f"C{index:03d}" for index in range(1, 26)]
    chunks = B._chunks(values, maximum=12)
    assert [value for chunk in chunks for value in chunk] == values
    assert all(2 <= len(chunk) <= 12 for chunk in chunks)
    assert [len(chunk) for chunk in chunks] == [12, 11, 2]


def test_role_specific_permutations_cover_the_same_companies():
    values = [f"C{index:03d}" for index in range(1, 59)]
    orders = [B._permute(values, f"20220823|{role}") for role in B.ROLES]
    assert all(set(order) == set(values) and len(order) == len(values) for order in orders)
    assert len({tuple(order) for order in orders}) == len(B.ROLES)


def test_masked_company_ids_are_stable_complete_and_not_exchange_sorted():
    symbols = ["000001.SZ", "000002.SZ", "600000.SH", "600036.SH"]
    first = B._masked_company_ids(symbols, day="20220823", scope_hash="a" * 64)
    second = B._masked_company_ids(symbols, day="20220823", scope_hash="a" * 64)
    assert first == second
    assert set(first) == set(symbols)
    assert set(first.values()) == {"C001", "C002", "C003", "C004"}
    assert list(first) != sorted(symbols)


def test_midrank_percentiles_preserve_missing_and_ties_without_scoring():
    assert B._midrank_percentiles({"a": 1, "b": 2, "c": 2, "d": None}) == {
        "a": 0.166667,
        "b": 0.666667,
        "c": 0.666667,
        "d": None,
    }


def test_p3_lead_instruction_binds_exact_complete_scope_without_smd_language():
    contract, instruction = B._lead_scope_instruction("P3_PIT_DEFENSIVE_ONLY")
    assert contract == {
        "active_scope_arm": "P3_PIT_DEFENSIVE_ONLY",
        "comparison_scope_is_complete_admission_scope": True,
        "other_historical_scope_labels_are_evidence_only": True,
        "membership_fill_truncation_or_rerank_before_lead": False,
    }
    assert "唯一且完整的P3准入范围" in instruction
    assert "S/M" not in instruction


def test_leader_normalized_artifact_is_versioned_and_audit_bound(tmp_path):
    assert B._leader_normalized_response_path(tmp_path, {}) == tmp_path / "team-lead.normalized.json"
    audit = {"normalized_response_path": "team-lead.normalized.0123456789ab.json"}
    assert B._leader_normalized_response_path(tmp_path, audit) == (
        tmp_path / "team-lead.normalized.0123456789ab.json"
    )
    with pytest.raises(R.ContractError, match="BATCH_LEADER_NORMALIZED_RESPONSE_PATH"):
        B._leader_normalized_response_path(
            tmp_path, {"normalized_response_path": "../team-lead.normalized.bad.json"}
        )


def test_specialist_smoke_limit_caps_only_new_calls(tmp_path):
    jobs = [
        {
            "day": "P01",
            "role": B.ROLES[index % len(B.ROLES)],
            "batch": index + 1,
            "run_dir": f"local/test/run-{index}",
        }
        for index in range(5)
    ]
    plan = {"jobs": jobs}
    auth = {"model_id": B.H.MODEL}
    with (
        patch.object(B, "_load_plan", return_value=(plan, auth)),
        patch.object(B, "load_credentials", return_value={"DEEPSEEK_API_KEY": "fixture"}),
        patch.object(B.R, "status", return_value={"completed": []}),
        patch.object(B.H, "run_role", return_value={}) as run_role,
    ):
        result = B.run_specialists(tmp_path, tmp_path / "credentials", max_new_jobs=2)
    assert result == {
        "specialist_jobs_total": 5,
        "completed_now": 2,
        "pending": 3,
        "smoke_limit_applied": True,
    }
    assert run_role.call_count == 2


def test_specialist_smoke_limit_must_be_positive(tmp_path):
    with (
        patch.object(B, "_load_plan", return_value=({"jobs": []}, {})),
        patch.object(B, "load_credentials", return_value={"DEEPSEEK_API_KEY": "fixture"}),
    ):
        with pytest.raises(R.ContractError, match="MAX_NEW_JOBS_MUST_BE_POSITIVE"):
            B.run_specialists(tmp_path, tmp_path / "credentials", max_new_jobs=0)


def test_frozen_status_uses_hash_bound_merge_without_calling_it_pending(tmp_path):
    job = {"day": "P01", "role": B.ROLES[0], "batch": 1, "run_dir": "local/test/run"}
    frozen = {"days": []}
    frozen["release_sha256"] = R.digest(frozen)
    (tmp_path / "frozen-top10.json").write_bytes(R.encoded(frozen))
    with (
        patch.object(B, "_load_plan", return_value=({"jobs": [job], "selected_dates": []}, {})),
        patch.object(B.R, "status", return_value={"completed": [], "state": "PAUSED"}),
        patch.object(B, "_frozen_merged_job_completed", return_value=True),
    ):
        result = B.status(tmp_path)
    assert result["jobs_completed"] == 1 and result["pending_jobs"] == []
    assert result["jobs_currently_revalidated"] == 0
    assert result["historical_jobs_using_frozen_audit"] == 1
