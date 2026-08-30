#!/usr/bin/env python3
"""Contract tests for the deterministic A-share PIT quality-screen adapter."""

import copy
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))

import a_share_pit_quality_screen as S  # noqa: E402


_ROOT = Path(__file__).resolve().parents[1]
_SHA_A = "a" * 64
_SHA_B = "b" * 64
_FORMAL_RUN_SCREEN = S.run_screen


def _test_run_screen(payload, **kwargs):
    if "require_committed_identity" in kwargs:
        raise AssertionError("tests must use the explicit test-only runner")
    return _FORMAL_RUN_SCREEN(
        payload, require_committed_identity=False, **kwargs
    )


S.run_screen = _test_run_screen


def _git_head():
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=_ROOT, check=True,
        capture_output=True, text=True,
    ).stdout.strip()


def _record_hash(record):
    record.pop("payload_sha256", None)
    record["payload_sha256"] = S.canonical_sha256(record)
    return record


def _next_weekday(day):
    candidate = day + timedelta(days=1)
    while candidate.weekday() >= 5:
        candidate += timedelta(days=1)
    return candidate


def _fact(metric, year, value, unit=None):
    normalized_unit = unit or ("percent" if metric == "roe_pct" else "CNY")
    published_date = date(year + 1, 4, 1)
    next_open_date = _next_weekday(published_date)
    next_open = f"{next_open_date.isoformat()}T09:30:00+08:00"
    return {
        "symbol": "600001.SH", "fact_id": f"{metric}-{year}-r1", "metric": metric,
        "report_period": f"{year}-12-31", "report_type": "annual",
        "statement_scope": "consolidated", "unit": normalized_unit,
        "value": str(value), "raw_value": str(value), "raw_unit": normalized_unit,
        "source_field": sorted(S.SOURCE_FIELDS_BY_METRIC[metric])[0],
        "normalization_multiplier": "1",
        "normalized_unit": normalized_unit, "published_at": published_date.isoformat(),
        "publication_time_precision": "date",
        "observed_at": next_open, "available_from": next_open,
        "next_trading_session_open": next_open,
        "calendar_sha256": _SHA_A, "revision": 1,
        "supersedes_fact_id": None, "supersedes_payload_sha256": None,
        "source": "fixture:annual-report", "source_ref_id": f"annual-{year}",
        "source_document_sha256": _SHA_A, "validation_status": "passed",
    }


def _action(action_type, multiplier="1"):
    return {
        "symbol": "600001.SH", "action_id": f"action-{action_type}", "action_type": action_type,
        "effective_date": "2022-06-01", "share_multiplier": multiplier,
        "published_at": "2022-05-10", "publication_time_precision": "date",
        "observed_at": "2022-05-11T09:30:00+08:00",
        "available_from": "2022-05-11T09:30:00+08:00",
        "next_trading_session_open": "2022-05-11T09:30:00+08:00",
        "calendar_sha256": _SHA_A, "source": "fixture:exchange-announcement",
        "source_ref_id": "action-source-1", "source_document_sha256": _SHA_A,
        "validation_status": "passed",
    }


def _snapshot(snapshot_id, as_of_date, shares):
    next_open_date = _next_weekday(date.fromisoformat(as_of_date))
    next_open = f"{next_open_date.isoformat()}T09:30:00+08:00"
    return {
        "symbol": "600001.SH", "snapshot_id": snapshot_id, "as_of_date": as_of_date,
        "total_shares": str(shares), "raw_value": str(shares),
        "raw_unit": "shares", "source_field": "daily_basic.total_share",
        "normalization_multiplier": "1", "normalized_unit": "shares",
        "published_at": as_of_date, "publication_time_precision": "date",
        "observed_at": next_open, "available_from": next_open,
        "next_trading_session_open": next_open,
        "calendar_sha256": _SHA_A, "source": "fixture:share-ledger",
        "source_ref_id": snapshot_id, "source_document_sha256": _SHA_A,
        "validation_status": "passed",
    }


def _timestamped_evidence(source_ref_id):
    return {
        "published_at": "2025-05-06T14:00:00+08:00",
        "publication_time_precision": "timestamp",
        "observed_at": "2025-05-06T14:30:00+08:00",
        "available_from": "2025-05-06T14:30:00+08:00",
        "calendar_sha256": _SHA_A, "source": "fixture:pit-master",
        "source_ref_id": source_ref_id, "source_document_sha256": _SHA_A,
        "validation_status": "passed",
    }


def _rehash(payload):
    universe = payload["universe_contract"]
    universe["member_symbols"] = sorted(set(universe["member_symbols"]))
    universe["screen_symbols"] = sorted(set(universe["screen_symbols"]))
    universe["member_count"] = len(universe["member_symbols"])
    universe["screen_count"] = len(universe["screen_symbols"])
    universe["members_sha256"] = S.canonical_sha256(universe["member_symbols"])
    universe["screen_sha256"] = S.canonical_sha256(universe["screen_symbols"])
    _record_hash(universe)
    calendar = payload["calendar_contract"]
    for company in payload["companies"]:
        for snapshot in company.get("share_snapshots", []):
            calendar["session_opens"].append(
                f"{snapshot['as_of_date']}T09:30:00+08:00"
            )
        for record in (
            list(company["facts"])
            + list(company.get("share_snapshots", []))
            + list(company.get("corporate_actions", []))
        ):
            if record.get("publication_time_precision") == "date":
                calendar["session_opens"].append(record["next_trading_session_open"])
    calendar["session_opens"] = sorted(set(calendar["session_opens"]))
    calendar["sessions_sha256"] = S.canonical_sha256(calendar["session_opens"])
    calendar["slice_receipt_sha256"] = S.canonical_sha256(
        {
            "exchange_calendar": calendar["exchange_calendar"],
            "timezone": calendar["timezone"],
            "as_of": calendar["as_of"],
            "session_opens": calendar["session_opens"],
            "sessions_sha256": calendar["sessions_sha256"],
            "slice_complete": calendar["slice_complete"],
        }
    )
    _record_hash(calendar)
    calendar_sha = calendar["sessions_sha256"]
    for company in payload["companies"]:
        security = company["security_master_record"]
        security["calendar_sha256"] = calendar_sha
        security["members_sha256"] = universe["members_sha256"]
        security["membership_source_sha256"] = universe["membership_source_sha256"]
        _record_hash(security)
        anchor = company["annual_period_anchor"]
        anchor["calendar_sha256"] = calendar_sha
        anchor["query_result_sha256"] = S.canonical_sha256(
            {
                "symbol": anchor["symbol"],
                "as_of": anchor["as_of"],
                "available_annual_periods": anchor["available_annual_periods"],
                "row_count": anchor["row_count"],
                "query_complete": anchor["query_complete"],
            }
        )
        _record_hash(anchor)
        grouped = {}
        for fact in company["facts"]:
            fact["calendar_sha256"] = calendar_sha
            grouped.setdefault((fact["metric"], fact["report_period"]), []).append(fact)
        for versions in grouped.values():
            predecessor = None
            for fact in sorted(versions, key=lambda item: int(item["revision"])):
                fact["supersedes_payload_sha256"] = (
                    None if predecessor is None else predecessor["payload_sha256"]
                )
                _record_hash(fact)
                predecessor = fact
        for record in company.get("share_snapshots", []):
            record["calendar_sha256"] = calendar_sha
            _record_hash(record)
        for record in company.get("corporate_actions", []):
            record["calendar_sha256"] = calendar_sha
            _record_hash(record)
        reconciliation = company.get("share_action_reconciliation_record")
        if reconciliation is not None:
            reconciliation["calendar_sha256"] = calendar_sha
            reconciliation["action_payload_sha256s"] = sorted(
                record["payload_sha256"]
                for record in company.get("corporate_actions", [])
            )
            snapshots = company.get("share_snapshots", [])
            reconciliation["snapshot_ids"] = sorted(
                record["snapshot_id"] for record in snapshots
            )
            reconciliation["snapshot_payload_sha256s"] = sorted(
                record["payload_sha256"] for record in snapshots
            )
            reconciliation["coverage_start_date"] = (
                min(record["as_of_date"] for record in snapshots)
                if snapshots
                else None
            )
            reconciliation["coverage_end_date"] = (
                max(record["as_of_date"] for record in snapshots)
                if snapshots
                else None
            )
            _record_hash(reconciliation)
    return _rehash_top_only(payload)


def _rehash_top_only(payload):
    payload.pop("payload_sha256", None)
    payload["payload_sha256"] = S.canonical_sha256(payload)
    return payload


def _package():
    facts = []
    for year in range(2015, 2025):
        facts.extend([_fact("roe_pct", year, "12"), _fact("revenue_cny", year, "1000"),
                      _fact("net_profit_total_cny", year, "100")])
    for year in range(2020, 2025):
        facts.extend([_fact("operating_cost_cny", year, "600"),
                      _fact("operating_cash_flow_cny", year, "150"),
                      _fact("capital_expenditure_cash_paid_cny", year, "50")])
    facts.extend([_fact("ebit_cny", 2024, "100"),
                  _fact("interest_expense_cny", 2024, "20")])
    snapshots = [_snapshot("shares-start", "2020-04-30", "100"),
                 _snapshot("shares-end", "2025-04-30", "100")]
    security = {
        "symbol": "600001.SH", "name": "Fixture Industrial",
        "market": "A_SHARE_SH_SZ_MAINBOARD", "company_type": "industrial",
        "listing_date": "2000-01-01", "delisting_date": None,
        "as_of": "2025-05-06", "universe_id": "fixture-mainboard-20250506",
        "member_at_freeze": True, "members_sha256": _SHA_A,
        "membership_source_sha256": _SHA_B,
        **_timestamped_evidence("security-master-600001"),
    }
    anchor = {
        "symbol": "600001.SH", "as_of": "2025-05-06",
        "required_annual_period_at_freeze": "2024-12-31",
        "selection_rule": "latest_annual_report_available_at_freeze",
        "availability_index_role": "audited_neutral_annual_period_index",
        "available_annual_periods": [f"{year}-12-31" for year in range(2015, 2025)],
        "row_count": 10, "query_complete": True,
        "query_result_sha256": _SHA_A,
        **_timestamped_evidence("annual-anchor-600001"),
    }
    sessions = sorted({record["next_trading_session_open"] for record in facts + snapshots})
    payload = {
        "schema_version": S.INPUT_SCHEMA, "freeze_at": "2025-05-06T15:30:00+08:00",
        "market": "A_SHARE_SH_SZ_MAINBOARD",
        "strategy_identity": {
            "upstream_repository": "https://github.com/xbtlin/ai-berkshire.git",
            "upstream_commit": S.LOCKED_UPSTREAM_COMMIT,
            "fork_repository": S.APPROVED_FORK_REPOSITORY,
            "fork_commit": _git_head(), "workflow_path": S.CANONICAL_WORKFLOW,
            "workflow_sha256": S.CANONICAL_WORKFLOW_SHA256,
            "adapter_path": S.ADAPTER_PATH,
            "adapter_sha256": S._file_sha256(_ROOT / S.ADAPTER_PATH),
        },
        "source_contract": {
            "provider": "fixture",
            "provider_role": "neutral_pit_source",
            "ledger_sha256": _SHA_A,
            "selected_source_slice_row_set_receipt_sha256": _SHA_B,
            "annual_anchor_query_complete_scope": "selected_source_slice_as_frozen_by_this_receipt",
            "foundation_full_ledger_row_set_attested": False,
            "provider_query_completeness_attested": False,
        },
        "calendar_contract": {
            "exchange_calendar": "SSE_SZSE_COMMON", "timezone": "Asia/Shanghai",
            "as_of": "2025-05-06", "session_opens": sessions,
            "sessions_sha256": _SHA_A, "slice_complete": True,
            "slice_receipt_sha256": _SHA_A,
            "source_role": "audited_official_exchange_calendar_slice",
            "source": "fixture:exchange-calendar",
            "source_ref_id": "calendar-through-20250506", "source_document_sha256": _SHA_A,
        },
        "universe_contract": {
            "universe_id": "fixture-mainboard-20250506", "market": "A_SHARE_SH_SZ_MAINBOARD",
            "as_of": "2025-05-06", "historical_membership_required": True,
            "scope_kind": "fixed_pilot", "member_symbols": ["600001.SH"],
            "screen_symbols": ["600001.SH"], "member_count": 1, "screen_count": 1,
            "members_sha256": _SHA_A, "screen_sha256": _SHA_A,
            "membership_source_sha256": _SHA_B,
        },
        "companies": [{
            "symbol": "600001.SH", "security_master_record": security,
            "annual_period_anchor": anchor,
            "share_action_reconciliation_record": {
                "symbol": "600001.SH", "as_of": "2025-05-06",
                "lineage_complete": True, "reconciliation_status": "passed",
                "action_payload_sha256s": [], "snapshot_ids": [],
                "snapshot_payload_sha256s": [],
                "coverage_start_date": None, "coverage_end_date": None,
                **_timestamped_evidence("share-reconciliation-600001"),
            },
            "facts": facts,
            "share_snapshots": snapshots, "corporate_actions": [],
        }],
    }
    return _rehash(payload)


def _phase3_attestation(payload):
    attestation = {
        "schema_version": S.PHASE3_ATTESTATION_SCHEMA,
        "status": "PASSED",
        "freeze_at": payload["freeze_at"],
        "manifest_sha256": _SHA_A,
        "selected_source_slice_row_set_receipt_sha256": payload[
            "source_contract"
        ]["selected_source_slice_row_set_receipt_sha256"],
        "input_sha256": payload["payload_sha256"],
        "source_slice_sha256": payload["source_contract"]["ledger_sha256"],
        "acceptance_sha256": "c" * 64,
        "timestamp_violation_count": 0,
        "future_row_count": 0,
        "historical_identity_mismatch_count": 0,
        "unquarantined_conflict_count": 0,
        "double_source_severe_difference_count": 0,
    }
    attestation["attestation_sha256"] = S.canonical_sha256(attestation)
    return attestation


def _phase3_release(attestation):
    entry = {
        key: attestation[key] for key in S.PHASE3_RELEASE_ENTRY_KEYS
    }
    release = {
        "schema_version": S.PHASE3_RELEASE_SCHEMA,
        "status": "APPROVED_FOR_PHASE4_SMOKE_ONLY",
        "strategy_adapter_sha256": S._file_sha256(_ROOT / S.ADAPTER_PATH),
        "entries": [entry],
    }
    release["release_sha256"] = S.canonical_sha256(release)
    return release


class TestStrictScreen(unittest.TestCase):
    def test_strict_pass_is_deterministic_and_unranked(self):
        payload = _package()
        first = S.run_screen(copy.deepcopy(payload))
        second = S.run_screen(copy.deepcopy(payload))
        self.assertEqual(first, second)
        self.assertEqual(first["summary"]["status_counts"]["PASS_STRICT"], 1)
        self.assertEqual(first["results"][0]["status"], "PASS_STRICT")
        self.assertIsNone(first["strategy_rank"])
        self.assertIsNone(first["results"][0]["strategy_rank"])
        self.assertEqual(first["schema_version"], S.TEST_OUTPUT_SCHEMA)
        self.assertEqual(first["artifact_class"], "TEST_ONLY")
        self.assertEqual(
            first["release_status"], "BLOCKED_PENDING_PHASE3_ATTESTATION"
        )
        self.assertIs(first["eligible_for_phase4"], False)
        self.assertIs(
            _FORMAL_RUN_SCREEN.__kwdefaults__["require_committed_identity"], True
        )

    def test_valid_phase3_attestation_cannot_release_test_mode(self):
        payload = _package()
        first = S.run_screen(
            payload, phase3_attestation=_phase3_attestation(payload)
        )
        second = S.run_screen(
            copy.deepcopy(payload),
            phase3_attestation=_phase3_attestation(payload),
        )
        self.assertEqual(first, second)
        self.assertEqual(first["data_attestation_status"], "VALID_TEST_ONLY")
        self.assertEqual(first["release_status"], "BLOCKED_TEST_ONLY_IDENTITY")
        self.assertIs(first["eligible_for_phase4"], False)

    def test_formal_mode_without_attestation_remains_blocked(self):
        payload = _package()
        with mock.patch.object(S, "_verify_identity_paths_committed"), mock.patch.object(
            S, "_verify_repository_lineage"
        ), mock.patch.object(
            S,
            "_git_blob_sha256_at",
            return_value=S._file_sha256(_ROOT / S.ADAPTER_PATH),
        ), mock.patch.object(S, "_load_phase3_release") as release_loader:
            result = _FORMAL_RUN_SCREEN(payload)
        release_loader.assert_not_called()
        self.assertEqual(
            result["release_status"], "BLOCKED_PENDING_PHASE3_ATTESTATION"
        )
        self.assertIs(result["eligible_for_phase4"], False)

    def test_valid_phase3_attestation_releases_formal_smoke_only(self):
        payload = _package()
        attestation = _phase3_attestation(payload)
        with mock.patch.object(S, "_verify_identity_paths_committed"), mock.patch.object(
            S, "_verify_repository_lineage"
        ), mock.patch.object(
            S, "_load_phase3_release", return_value=_phase3_release(attestation)
        ), mock.patch.object(
            S,
            "_git_blob_sha256_at",
            return_value=S._file_sha256(_ROOT / S.ADAPTER_PATH),
        ):
            result = _FORMAL_RUN_SCREEN(
                payload, phase3_attestation=attestation
            )
        self.assertEqual(result["data_attestation_status"], "PASSED")
        self.assertEqual(
            result["release_status"], "RELEASED_FOR_PHASE4_SMOKE_ONLY"
        )
        self.assertIs(result["eligible_for_phase4"], True)
        self.assertEqual(result["phase3_attestation"], attestation)

    def test_unapproved_phase3_attestation_cannot_release_formal_mode(self):
        payload = _package()
        attestation = _phase3_attestation(payload)
        other = copy.deepcopy(attestation)
        other["acceptance_sha256"] = "d" * 64
        other["attestation_sha256"] = S.canonical_sha256(
            {
                key: value
                for key, value in other.items()
                if key != "attestation_sha256"
            }
        )
        with mock.patch.object(S, "_verify_identity_paths_committed"), mock.patch.object(
            S, "_verify_repository_lineage"
        ), mock.patch.object(
            S, "_load_phase3_release", return_value=_phase3_release(other)
        ), mock.patch.object(
            S,
            "_git_blob_sha256_at",
            return_value=S._file_sha256(_ROOT / S.ADAPTER_PATH),
        ), self.assertRaisesRegex(S.InputContractError, "not in the committed"):
            _FORMAL_RUN_SCREEN(payload, phase3_attestation=attestation)

    def test_phase3_attestation_is_hash_bound_and_fail_closed(self):
        payload = _package()
        attestation = _phase3_attestation(payload)
        attestation["future_row_count"] = 1
        attestation["attestation_sha256"] = S.canonical_sha256(
            {
                key: value
                for key, value in attestation.items()
                if key != "attestation_sha256"
            }
        )
        with self.assertRaisesRegex(S.InputContractError, "must be integer zero"):
            S.run_screen(payload, phase3_attestation=attestation)

        attestation = _phase3_attestation(payload)
        attestation["input_sha256"] = _SHA_B
        attestation["attestation_sha256"] = S.canonical_sha256(
            {
                key: value
                for key, value in attestation.items()
                if key != "attestation_sha256"
            }
        )
        with self.assertRaisesRegex(S.InputContractError, "does not match input"):
            S.run_screen(payload, phase3_attestation=attestation)

        attestation = _phase3_attestation(payload)
        attestation["source_slice_sha256"] = _SHA_B
        attestation["attestation_sha256"] = S.canonical_sha256(
            {
                key: value
                for key, value in attestation.items()
                if key != "attestation_sha256"
            }
        )
        with self.assertRaisesRegex(S.InputContractError, "does not match input ledger"):
            S.run_screen(payload, phase3_attestation=attestation)

        attestation = _phase3_attestation(payload)
        attestation["selected_source_slice_row_set_receipt_sha256"] = _SHA_A
        attestation["attestation_sha256"] = S.canonical_sha256(
            {
                key: value
                for key, value in attestation.items()
                if key != "attestation_sha256"
            }
        )
        with self.assertRaisesRegex(
            S.InputContractError, "row-set receipt does not match input"
        ):
            S.run_screen(payload, phase3_attestation=attestation)

        attestation = _phase3_attestation(payload)
        attestation["attestation_sha256"] = _SHA_B
        with self.assertRaisesRegex(S.InputContractError, "canonical content"):
            S.run_screen(payload, phase3_attestation=attestation)

        attestation = _phase3_attestation(payload)
        attestation["status"] = "BLOCKED"
        with self.assertRaisesRegex(S.InputContractError, "status must be PASSED"):
            S.run_screen(payload, phase3_attestation=attestation)

    def test_missing_required_window_is_unknown(self):
        payload = _package()
        company = payload["companies"][0]
        company["facts"] = [fact for fact in company["facts"] if not (
            fact["metric"] == "revenue_cny" and fact["report_period"] == "2019-12-31")]
        result = S.run_screen(_rehash(payload))
        self.assertEqual(result["results"][0]["status"], "UNKNOWN")

    def test_wrong_strategy_identity_and_adapter_are_blocked(self):
        for key, value in (("upstream_commit", "1" * 40), ("adapter_sha256", _SHA_B)):
            with self.subTest(key=key):
                payload = _package()
                payload["strategy_identity"][key] = value
                with self.assertRaisesRegex(S.InputContractError, "strategy_identity"):
                    S.run_screen(_rehash_top_only(payload))

    def test_strategy_or_ranking_source_roles_are_rejected(self):
        for role in ("candidate_ranking_engine", "ASV3_strategy_proxy"):
            with self.subTest(role=role):
                payload = _package()
                payload["source_contract"]["provider_role"] = role
                with self.assertRaisesRegex(
                    S.InputContractError, "neutral_pit_source"
                ):
                    S.run_screen(_rehash_top_only(payload))

    def test_universe_and_calendar_must_end_on_freeze_date(self):
        for contract_name in ("universe_contract", "calendar_contract"):
            with self.subTest(contract_name=contract_name):
                payload = _package()
                payload[contract_name]["as_of"] = "2025-05-05"
                _record_hash(payload[contract_name])
                with self.assertRaisesRegex(S.InputContractError, "as_of"):
                    S.run_screen(_rehash_top_only(payload))

    def test_universe_symbol_lists_counts_and_hashes_are_recomputed(self):
        payload = _package()
        universe = payload["universe_contract"]
        universe["members_sha256"] = _SHA_B
        _record_hash(universe)
        with self.assertRaisesRegex(S.InputContractError, "members_sha256"):
            S.run_screen(_rehash_top_only(payload))

        payload = _package()
        universe = payload["universe_contract"]
        universe["member_symbols"] = ["600002.SH"]
        universe["member_count"] = 1
        universe["members_sha256"] = S.canonical_sha256(universe["member_symbols"])
        _record_hash(universe)
        with self.assertRaisesRegex(S.InputContractError, "subset"):
            S.run_screen(_rehash_top_only(payload))

        payload = _package()
        universe = payload["universe_contract"]
        universe["member_symbols"].append("600002.SH")
        universe["screen_symbols"].append("600002.SH")
        universe["member_count"] = universe["screen_count"] = 2
        universe["members_sha256"] = S.canonical_sha256(universe["member_symbols"])
        universe["screen_sha256"] = S.canonical_sha256(universe["screen_symbols"])
        _record_hash(universe)
        security = payload["companies"][0]["security_master_record"]
        security["members_sha256"] = universe["members_sha256"]
        _record_hash(security)
        with self.assertRaisesRegex(S.InputContractError, "companies must exactly match"):
            S.run_screen(_rehash_top_only(payload))

        payload = _package()
        universe = payload["universe_contract"]
        universe["member_count"] = "1"
        _record_hash(universe)
        with self.assertRaisesRegex(S.InputContractError, "JSON integers"):
            S.run_screen(_rehash_top_only(payload))

    def test_non_mainboard_and_b_share_symbols_are_rejected(self):
        for symbol in (
            "300001.SZ",
            "688001.SH",
            "900901.SH",
            "200002.SZ",
        ):
            with self.subTest(symbol=symbol):
                payload = _package()
                universe = payload["universe_contract"]
                universe["member_symbols"] = [symbol]
                universe["screen_symbols"] = [symbol]
                with self.assertRaisesRegex(S.InputContractError, "mainboard symbols"):
                    S.run_screen(_rehash(payload))

    def test_frozen_calendar_derives_next_session(self):
        payload = _package()
        payload["companies"][0]["facts"][0]["next_trading_session_open"] = (
            "2016-04-05T09:30:00+08:00"
        )
        with self.assertRaisesRegex(S.InputContractError, "frozen calendar"):
            S.run_screen(_rehash(payload))

    def test_calendar_rejects_weekend_wrong_open_and_incomplete_slice(self):
        for session in (
            "2025-05-03T09:30:00+08:00",
            "2025-05-05T10:00:00+08:00",
        ):
            with self.subTest(session=session):
                payload = _package()
                payload["calendar_contract"]["session_opens"].append(session)
                with self.assertRaisesRegex(
                    S.InputContractError, "Monday-Friday opens at 09:30"
                ):
                    S.run_screen(_rehash(payload))

        payload = _package()
        payload["calendar_contract"]["slice_complete"] = False
        with self.assertRaisesRegex(S.InputContractError, "completeness"):
            S.run_screen(_rehash(payload))

    def test_future_availability_blocks_entire_bundle(self):
        payload = _package()
        fact = payload["companies"][0]["facts"][0]
        fact.update({"available_from": "2025-05-07T09:30:00+08:00",
                     "observed_at": "2025-05-07T09:30:00+08:00",
                     "publication_time_precision": "timestamp",
                     "published_at": "2025-05-07T08:00:00+08:00"})
        with self.assertRaisesRegex(S.InputContractError, "not observable"):
            S.run_screen(_rehash(payload))

    def test_date_only_publication_cannot_be_used_same_day(self):
        payload = _package()
        fact = payload["companies"][0]["facts"][0]
        fact["observed_at"] = fact["available_from"] = "2016-04-01T15:00:00+08:00"
        with self.assertRaisesRegex(S.InputContractError, "date-only"):
            S.run_screen(_rehash(payload))

    def test_non_china_timestamp_offset_is_rejected(self):
        payload = _package()
        fact = payload["companies"][0]["facts"][0]
        fact["observed_at"] = "2016-04-02T01:30:00Z"
        with self.assertRaisesRegex(S.InputContractError, r"China market \+08:00"):
            S.run_screen(_rehash(payload))

    def test_forged_record_payload_is_blocked(self):
        payload = _package()
        payload["companies"][0]["facts"][0]["value"] = "99"
        with self.assertRaisesRegex(S.InputContractError, "payload_sha256"):
            S.run_screen(_rehash_top_only(payload))

    def test_cross_company_fact_action_and_snapshot_transplants_are_rejected(self):
        selectors = (
            lambda company: company["facts"][0],
            lambda company: company["corporate_actions"][0],
            lambda company: company["share_snapshots"][0],
        )
        for index, selector in enumerate(selectors):
            with self.subTest(record_index=index):
                payload = _package()
                if index == 1:
                    payload["companies"][0]["corporate_actions"] = [
                        _action("stock_split", "2")
                    ]
                    payload["calendar_contract"]["session_opens"].append(
                        "2022-05-11T09:30:00+08:00"
                    )
                record = selector(payload["companies"][0])
                record["symbol"] = "600002.SH"
                with self.assertRaisesRegex(
                    S.InputContractError, "symbol does not match company symbol"
                ):
                    S.run_screen(_rehash(payload))

    def test_raw_normalized_mismatch_is_blocked_even_with_valid_hash(self):
        payload = _package()
        payload["companies"][0]["facts"][0]["value"] = "99"
        with self.assertRaisesRegex(S.InputContractError, "normalization_multiplier"):
            S.run_screen(_rehash(payload))

    def test_source_field_must_match_metric_allowlist(self):
        payload = _package()
        fact = payload["companies"][0]["facts"][0]
        fact["source_field"] = "income.revenue"
        with self.assertRaisesRegex(S.InputContractError, "source_field"):
            S.run_screen(_rehash(payload))

    def test_unknown_strategy_bypass_fields_are_rejected_by_record_schema(self):
        for key in ("selected_by_asv3", "alpha_signal"):
            with self.subTest(key=key, layer="source_contract"):
                payload = _package()
                payload["source_contract"][key] = True
                with self.assertRaisesRegex(S.InputContractError, "unknown fields"):
                    S.run_screen(_rehash_top_only(payload))
        payload = _package()
        payload["companies"][0]["facts"][0]["quality_value_v22"] = True
        with self.assertRaisesRegex(S.InputContractError, "unknown fields"):
            S.run_screen(_rehash(payload))

    def test_annual_fact_cannot_claim_pre_report_availability(self):
        payload = _package()
        fact = next(
            item
            for item in payload["companies"][0]["facts"]
            if item["report_period"] == "2024-12-31"
        )
        fact.update(
            {
                "published_at": "2010-04-01T15:00:00+08:00",
                "publication_time_precision": "timestamp",
                "observed_at": "2010-04-01T15:00:00+08:00",
                "available_from": "2010-04-01T15:00:00+08:00",
            }
        )
        with self.assertRaisesRegex(S.InputContractError, "report_period"):
            S.run_screen(_rehash(payload))

    def test_share_snapshot_cannot_claim_pre_as_of_availability(self):
        payload = _package()
        snapshot = payload["companies"][0]["share_snapshots"][1]
        snapshot.update(
            {
                "published_at": "2020-04-30T15:00:00+08:00",
                "publication_time_precision": "timestamp",
                "observed_at": "2020-04-30T15:00:00+08:00",
                "available_from": "2020-04-30T15:00:00+08:00",
            }
        )
        with self.assertRaisesRegex(S.InputContractError, "as_of_date"):
            S.run_screen(_rehash(payload))

    def test_daily_basic_snapshot_same_day_morning_is_rejected(self):
        payload = _package()
        snapshot = payload["companies"][0]["share_snapshots"][1]
        snapshot.update(
            {
                "published_at": "2025-04-30T14:00:00+08:00",
                "publication_time_precision": "timestamp",
                "observed_at": "2025-04-30T14:30:00+08:00",
                "available_from": "2025-04-30T14:30:00+08:00",
            }
        )
        with self.assertRaisesRegex(S.InputContractError, "15:00"):
            S.run_screen(_rehash(payload))

    def test_daily_basic_snapshot_as_of_must_be_calendar_session(self):
        payload = _package()
        company = payload["companies"][0]
        snapshot = company["share_snapshots"][1]
        snapshot["as_of_date"] = "2025-04-29"
        snapshot["published_at"] = "2025-04-29"
        snapshot["observed_at"] = snapshot["available_from"] = (
            snapshot["next_trading_session_open"]
        ) = "2025-04-30T09:30:00+08:00"
        _record_hash(snapshot)
        reconciliation = company["share_action_reconciliation_record"]
        reconciliation["snapshot_payload_sha256s"] = sorted(
            item["payload_sha256"] for item in company["share_snapshots"]
        )
        reconciliation["coverage_end_date"] = "2025-04-29"
        _record_hash(reconciliation)
        with self.assertRaisesRegex(S.InputContractError, "exchange-calendar session"):
            S.run_screen(_rehash_top_only(payload))

    def test_stale_annual_anchor_is_blocked(self):
        payload = _package()
        payload["companies"][0]["annual_period_anchor"]["required_annual_period_at_freeze"] = "2023-12-31"
        with self.assertRaisesRegex(S.InputContractError, "availability-index maximum"):
            S.run_screen(_rehash(payload))

    def test_annual_availability_index_prevents_latest_period_omission(self):
        payload = _package()
        company = payload["companies"][0]
        company["facts"] = [
            fact
            for fact in company["facts"]
            if fact["report_period"] != "2024-12-31"
        ]
        result = S.run_screen(_rehash(payload))
        self.assertEqual(result["results"][0]["status"], "UNKNOWN")

        payload = _package()
        company = payload["companies"][0]
        company["facts"] = [
            fact
            for fact in company["facts"]
            if fact["report_period"] != "2024-12-31"
        ]
        company["annual_period_anchor"]["required_annual_period_at_freeze"] = (
            "2023-12-31"
        )
        with self.assertRaisesRegex(S.InputContractError, "availability-index maximum"):
            S.run_screen(_rehash(payload))

    def test_incomplete_annual_availability_index_is_unknown(self):
        payload = _package()
        anchor = payload["companies"][0]["annual_period_anchor"]
        anchor["query_complete"] = False
        anchor["required_annual_period_at_freeze"] = None
        result = S.run_screen(_rehash(payload))
        self.assertEqual(result["results"][0]["status"], "UNKNOWN")
        self.assertEqual(result["data_attestation_status"], "EXTERNAL_PHASE3_REQUIRED")

    def test_date_only_next_session_matches_reference_scan(self):
        sessions = [S.datetime.fromisoformat(day + "T09:30:00+08:00") for day in ("2023-05-05", "2023-05-08", "2023-05-10")]
        for published in ("2023-05-04", "2023-05-05", "2023-05-06", "2023-05-07", "2023-05-08", "2023-05-09", "2023-05-10", "2023-05-11"):
            with self.subTest(published=published):
                expected = [item for item in sessions if item.date() > date.fromisoformat(published)]
                claimed = (expected[0] if expected else sessions[-1]).isoformat()
                record = {"published_at": published, "publication_time_precision": "date", "observed_at": claimed, "available_from": claimed, "next_trading_session_open": claimed, "calendar_sha256": _SHA_A}
                arguments = {"freeze_at": S.datetime.fromisoformat("2023-05-12T15:30:00+08:00"), "label": "test", "calendar_sessions": sessions, "calendar_sha256": _SHA_A}
                if expected:
                    self.assertEqual(S._validate_availability(record, **arguments), (expected[0], expected[0]))
                else:
                    with self.assertRaisesRegex(S.InputContractError, "no next session"):
                        S._validate_availability(record, **arguments)

    def test_new_listing_without_pit_statement_type_is_unknown(self):
        payload = _package()
        company = payload["companies"][0]
        company["security_master_record"]["company_type"] = "unknown"
        company["annual_period_anchor"].update(
            {
                "query_complete": False,
                "required_annual_period_at_freeze": None,
                "available_annual_periods": [],
                "row_count": 0,
            }
        )
        company["facts"] = []
        result = S.run_screen(_rehash(payload))
        self.assertEqual(result["results"][0]["status"], "UNKNOWN")
        self.assertIn(
            "statement type is unavailable",
            result["results"][0]["checks"][2]["reason"],
        )

    def test_formula_roe_fallback_is_forbidden(self):
        payload = _package()
        company = payload["companies"][0]
        company["facts"] = [fact for fact in company["facts"] if fact["metric"] != "roe_pct"]
        for year in range(2015, 2025):
            company["facts"].append(_fact("parent_equity_cny", year, "1000"))
            company["facts"].append(_fact("parent_net_profit_cny", year, "120"))
        result = S.run_screen(_rehash(payload))
        self.assertEqual(result["results"][0]["status"], "UNKNOWN")
        self.assertIn("formula fallback is forbidden", result["results"][0]["checks"][0]["reason"])

    def test_non_integer_revision_is_contract_error(self):
        payload = _package()
        fact = payload["companies"][0]["facts"][0]
        fact["revision"] = "1"
        _record_hash(fact)
        with self.assertRaisesRegex(S.InputContractError, "JSON integer"):
            S.run_screen(_rehash_top_only(payload))

    def test_revision_requires_increasing_timestamps(self):
        payload = _package()
        first = payload["companies"][0]["facts"][0]
        first.update({"published_at": "2016-04-01T08:00:00+08:00",
                      "publication_time_precision": "timestamp",
                      "observed_at": "2016-04-01T09:00:00+08:00",
                      "available_from": "2016-04-01T09:00:00+08:00"})
        revision = dict(first)
        revision.update({"fact_id": first["fact_id"] + "-r2", "revision": 2,
                         "supersedes_fact_id": first["fact_id"],
                         "published_at": "2016-04-01T08:30:00+08:00"})
        revision.pop("payload_sha256", None)
        payload["companies"][0]["facts"].append(revision)
        with self.assertRaisesRegex(S.InputContractError, "observed_at does not increase"):
            S.run_screen(_rehash(payload))

    def test_revision_requires_predecessor_payload_hash(self):
        payload = _package()
        first = payload["companies"][0]["facts"][0]
        revision = dict(first)
        revision.update({"fact_id": first["fact_id"] + "-r2", "revision": 2,
                         "supersedes_fact_id": first["fact_id"], "published_at": "2016-04-03",
                         "observed_at": "2016-04-04T09:30:00+08:00",
                         "available_from": "2016-04-04T09:30:00+08:00",
                         "next_trading_session_open": "2016-04-04T09:30:00+08:00"})
        revision.pop("payload_sha256", None)
        payload["calendar_contract"]["session_opens"].append("2016-04-04T09:30:00+08:00")
        payload["companies"][0]["facts"].append(revision)
        _rehash(payload)
        revision["supersedes_payload_sha256"] = _SHA_B
        _record_hash(revision)
        with self.assertRaisesRegex(S.InputContractError, "predecessor payload"):
            S.run_screen(_rehash_top_only(payload))

    def test_security_classification_and_listing_are_evidence_bound(self):
        for field, value in (("company_type", "bank"), ("listing_date", "1990-01-01")):
            with self.subTest(field=field):
                payload = _package()
                payload["companies"][0]["security_master_record"][field] = value
                with self.assertRaisesRegex(S.InputContractError, "payload_sha256"):
                    S.run_screen(_rehash_top_only(payload))
        payload = _package()
        payload["companies"][0]["company_type"] = "bank"
        with self.assertRaisesRegex(S.InputContractError, "unknown fields"):
            S.run_screen(_rehash(payload))

        payload = _package()
        payload["companies"][0]["name"] = "Injected Name"
        with self.assertRaisesRegex(S.InputContractError, "unknown fields"):
            S.run_screen(_rehash(payload))

        payload = _package()
        payload["companies"][0]["security_master_record"]["name"] = ""
        with self.assertRaisesRegex(S.InputContractError, "name must be non-empty"):
            S.run_screen(_rehash(payload))

    def test_active_member_cannot_carry_future_delisting_fact(self):
        payload = _package()
        payload["companies"][0]["security_master_record"]["delisting_date"] = (
            "2025-06-01"
        )
        with self.assertRaisesRegex(S.InputContractError, "after freeze_at"):
            S.run_screen(_rehash(payload))

    def test_bank_interest_metric_is_not_applicable(self):
        payload = _package()
        company = payload["companies"][0]
        company["security_master_record"]["company_type"] = "bank"
        company["facts"] = [fact for fact in company["facts"]
                            if fact["metric"] not in {"ebit_cny", "interest_expense_cny"}]
        result = S.run_screen(_rehash(payload))
        self.assertEqual(result["results"][0]["status"], "PASS_STRICT")
        self.assertEqual(result["results"][0]["checks"][2]["status"], "N/A")

    def test_zero_interest_does_not_rescue_non_positive_ebit(self):
        payload = _package()
        for fact in payload["companies"][0]["facts"]:
            if fact["metric"] in {"ebit_cny", "interest_expense_cny"}:
                fact["value"] = fact["raw_value"] = "0"
        result = S.run_screen(_rehash(payload))
        self.assertEqual(result["results"][0]["checks"][2]["status"], "FAIL")
        self.assertEqual(result["results"][0]["status"], "REJECT")

    def test_interest_fallback_is_selected_by_required_annual_year(self):
        payload = _package()
        company = payload["companies"][0]
        company["facts"] = [
            fact
            for fact in company["facts"]
            if not (
                fact["metric"] == "ebit_cny"
                and fact["report_period"] == "2024-12-31"
            )
        ]
        company["facts"].extend(
            [
                _fact("ebit_cny", 2023, "100"),
                _fact("total_profit_cny", 2024, "100"),
            ]
        )
        interest = S.run_screen(_rehash(payload))["results"][0]["checks"][2]
        self.assertEqual((interest["status"], interest["value"]), ("PASS", "6"))

    def test_blocked_anchored_ebit_cannot_trigger_profit_fallback(self):
        payload = _package()
        company = payload["companies"][0]
        first = next(
            fact
            for fact in company["facts"]
            if fact["metric"] == "ebit_cny"
            and fact["report_period"] == "2024-12-31"
        )
        revision = dict(first)
        revision.update(
            {
                "fact_id": f"{first['fact_id']}-r2",
                "revision": 2,
                "supersedes_fact_id": first["fact_id"],
                "published_at": "2025-04-03",
                "observed_at": "2025-04-04T09:30:00+08:00",
                "available_from": "2025-04-04T09:30:00+08:00",
                "next_trading_session_open": "2025-04-04T09:30:00+08:00",
                "validation_status": "quarantined",
            }
        )
        revision.pop("payload_sha256", None)
        company["facts"].extend(
            [revision, _fact("total_profit_cny", 2024, "100")]
        )
        result = S.run_screen(_rehash(payload))["results"][0]
        self.assertEqual(result["checks"][2]["status"], "UNKNOWN")
        self.assertEqual(result["status"], "UNKNOWN")

    def test_neutral_share_split_is_not_economic_dilution(self):
        payload = _package()
        end = payload["companies"][0]["share_snapshots"][1]
        end["total_shares"] = end["raw_value"] = "200"
        payload["companies"][0]["corporate_actions"] = [_action("stock_split", "2")]
        payload["calendar_contract"]["session_opens"].append("2022-05-11T09:30:00+08:00")
        dilution = S.run_screen(_rehash(payload))["results"][0]["checks"][6]
        self.assertEqual((dilution["status"], dilution["value"]), ("PASS", "0"))

    def test_quarantined_action_cannot_neutralize_dilution(self):
        payload = _package()
        end = payload["companies"][0]["share_snapshots"][1]
        end["total_shares"] = end["raw_value"] = "200"
        action = _action("stock_split", "2")
        action["validation_status"] = "quarantined"
        payload["companies"][0]["corporate_actions"] = [action]
        payload["calendar_contract"]["session_opens"].append("2022-05-11T09:30:00+08:00")
        with self.assertRaisesRegex(S.InputContractError, "validation_status"):
            S.run_screen(_rehash(payload))

    def test_duplicate_economic_action_cannot_multiply_twice(self):
        payload = _package()
        first = _action("stock_split", "2")
        second = _action("stock_split", "2")
        second["action_id"] = "action-stock-split-second-source"
        second["source_ref_id"] = "action-source-2"
        payload["companies"][0]["corporate_actions"] = [first, second]
        payload["calendar_contract"]["session_opens"].append("2022-05-11T09:30:00+08:00")
        with self.assertRaisesRegex(S.InputContractError, "duplicate same-day same-type"):
            S.run_screen(_rehash(payload))

    def test_unexplained_share_dilution_rejects(self):
        payload = _package()
        end = payload["companies"][0]["share_snapshots"][1]
        end["total_shares"] = end["raw_value"] = "130"
        result = S.run_screen(_rehash(payload))
        self.assertEqual(result["results"][0]["status"], "REJECT")
        self.assertEqual(result["results"][0]["checks"][6]["status"], "FAIL")

    def test_same_date_share_snapshot_conflict_is_blocked(self):
        payload = _package()
        conflict = _snapshot("shares-end-conflict", "2025-04-30", "130")
        payload["companies"][0]["share_snapshots"].append(conflict)
        with self.assertRaisesRegex(S.InputContractError, "conflicting or duplicate"):
            S.run_screen(_rehash(payload))

    def test_dilution_end_snapshot_cannot_slide_old(self):
        payload = _package()
        snapshots = payload["companies"][0]["share_snapshots"]
        snapshots[0]["as_of_date"] = "2020-03-02"
        snapshots[0]["published_at"] = "2020-03-02"
        snapshots[0]["observed_at"] = snapshots[0]["available_from"] = (
            snapshots[0]["next_trading_session_open"]
        ) = "2020-03-03T09:30:00+08:00"
        snapshots[1]["as_of_date"] = "2025-03-03"
        snapshots[1]["published_at"] = "2025-03-03"
        snapshots[1]["observed_at"] = snapshots[1]["available_from"] = (
            snapshots[1]["next_trading_session_open"]
        ) = "2025-03-04T09:30:00+08:00"
        result = S.run_screen(_rehash(payload))
        dilution = result["results"][0]["checks"][6]
        self.assertEqual(dilution["status"], "UNKNOWN")
        self.assertIn("more than 31 days", dilution["reason"])

    def test_reconciliation_record_is_hashed_and_matches_exact_evidence_sets(self):
        payload = _package()
        reconciliation = payload["companies"][0]["share_action_reconciliation_record"]
        reconciliation["lineage_complete"] = False
        with self.assertRaisesRegex(S.InputContractError, "payload_sha256"):
            S.run_screen(_rehash_top_only(payload))

        payload = _package()
        reconciliation = payload["companies"][0]["share_action_reconciliation_record"]
        reconciliation["action_payload_sha256s"] = [_SHA_B]
        _record_hash(reconciliation)
        with self.assertRaisesRegex(S.InputContractError, "exactly match validated actions"):
            S.run_screen(_rehash_top_only(payload))

        payload = _package()
        reconciliation = payload["companies"][0]["share_action_reconciliation_record"]
        reconciliation["snapshot_ids"] = ["shares-start"]
        _record_hash(reconciliation)
        with self.assertRaisesRegex(S.InputContractError, "exactly match validated snapshots"):
            S.run_screen(_rehash_top_only(payload))

    def test_missing_reconciliation_cannot_authorize_neutral_adjustment(self):
        payload = _package()
        company = payload["companies"][0]
        company.pop("share_action_reconciliation_record")
        end = company["share_snapshots"][1]
        end["total_shares"] = end["raw_value"] = "200"
        company["corporate_actions"] = [_action("stock_split", "2")]
        payload["calendar_contract"]["session_opens"].append("2022-05-11T09:30:00+08:00")
        dilution = S.run_screen(_rehash(payload))["results"][0]["checks"][6]
        self.assertEqual(dilution["status"], "UNKNOWN")

    def test_merger_dilution_is_unknown_without_numeric_attribution(self):
        payload = _package()
        end = payload["companies"][0]["share_snapshots"][1]
        end["total_shares"] = end["raw_value"] = "130"
        payload["companies"][0]["corporate_actions"] = [_action("merger_share_issue", "1")]
        payload["calendar_contract"]["session_opens"].append("2022-05-11T09:30:00+08:00")
        result = S.run_screen(_rehash(payload))
        self.assertEqual(result["results"][0]["status"], "UNKNOWN")
        self.assertEqual(result["results"][0]["checks"][6]["status"], "UNKNOWN")

    def test_exemption_a_never_becomes_strict_pass(self):
        payload = _package()
        company = payload["companies"][0]
        company["security_master_record"]["listing_date"] = "2019-06-01"
        company["facts"] = [fact for fact in company["facts"]
                            if int(fact["report_period"][:4]) >= 2020]
        for fact in company["facts"]:
            if fact["metric"] == "roe_pct":
                fact["value"] = fact["raw_value"] = "5"
        result = S.run_screen(_rehash(payload))
        self.assertEqual(result["results"][0]["status"], "REVIEW_EXEMPT")
        self.assertEqual(result["results"][0]["exemptions"][0]["id"], "A")

    def test_exemption_b_qualitative_branch_requires_review(self):
        payload = _package()
        for fact in payload["companies"][0]["facts"]:
            if fact["metric"] == "net_profit_total_cny":
                fact["value"] = fact["raw_value"] = "20"
                if fact["report_period"] == "2023-12-31":
                    fact["value"] = fact["raw_value"] = "30"
                elif fact["report_period"] == "2024-12-31":
                    fact["value"] = fact["raw_value"] = "40"
        result = S.run_screen(_rehash(payload))
        self.assertEqual(result["results"][0]["status"], "REVIEW_EXEMPT")
        exemption = next(item for item in result["results"][0]["exemptions"] if item["id"] == "B")
        self.assertIn("strict uptrend", exemption["reason"])

    def test_exemption_b_declining_margins_remain_rejected(self):
        payload = _package()
        for fact in payload["companies"][0]["facts"]:
            if fact["metric"] == "net_profit_total_cny":
                fact["value"] = fact["raw_value"] = "20"
                if fact["report_period"] == "2022-12-31":
                    fact["value"] = fact["raw_value"] = "40"
                elif fact["report_period"] == "2023-12-31":
                    fact["value"] = fact["raw_value"] = "30"
        result = S.run_screen(_rehash(payload))
        self.assertEqual(result["results"][0]["status"], "REJECT")
        self.assertEqual(result["results"][0]["checks"][5]["status"], "FAIL")
        self.assertNotIn(
            "B", {item["id"] for item in result["results"][0]["exemptions"]}
        )

    def test_strategy_rank_input_is_rejected(self):
        payload = _package()
        payload["companies"][0]["strategy_rank"] = 1
        with self.assertRaisesRegex(S.InputContractError, "strategy contamination"):
            S.run_screen(_rehash(payload))

    def test_nested_strategy_contamination_is_rejected_recursively(self):
        for key in (
            "score",
            "future_return",
            "asv3_score",
            "qlib_score",
            "v11_score",
            "council_action",
            "model_decision",
            "future_return_120d",
            "ASV3_QUALITY_SCORE",
            "candidate_rank",
            "target_weight",
        ):
            with self.subTest(key=key):
                payload = _package()
                payload["companies"][0]["annual_period_anchor"]["nested"] = {
                    key: "forbidden"
                }
                with self.assertRaisesRegex(
                    S.InputContractError, "strategy contamination"
                ):
                    S.run_screen(_rehash(payload))

    def test_bare_reconciliation_flags_are_rejected(self):
        payload = _package()
        company = payload["companies"][0]
        company["share_action_lineage_complete"] = True
        company["share_action_reconciliation_status"] = "passed"
        with self.assertRaisesRegex(S.InputContractError, "unknown fields"):
            S.run_screen(_rehash(payload))

    def test_output_file_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "result.json"
            output.write_text("existing", encoding="utf-8")
            with self.assertRaisesRegex(S.InputContractError, "refusing overwrite"):
                S._write_json(output, {"new": True})
            self.assertEqual(output.read_text(encoding="utf-8"), "existing")

    def test_preexisting_temporary_output_is_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "result.json"
            temporary = Path(directory) / "result.json.tmp"
            temporary.write_text("preexisting", encoding="utf-8")
            with self.assertRaisesRegex(S.InputContractError, "temporary output"):
                S._write_json(output, {"new": True})
            self.assertEqual(temporary.read_text(encoding="utf-8"), "preexisting")
            self.assertFalse(output.exists())

    def test_formal_identity_paths_must_be_committed_and_clean(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "skills").mkdir()
            (root / "tools").mkdir()
            for relative in (S.CANONICAL_WORKFLOW, S.ADAPTER_PATH):
                (root / relative).write_bytes((_ROOT / relative).read_bytes())
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            subprocess.run(
                ["git", "add", S.CANONICAL_WORKFLOW, S.ADAPTER_PATH],
                cwd=root,
                check=True,
            )
            subprocess.run(
                [
                    "git", "-c", "user.name=Fixture", "-c",
                    "user.email=fixture@example.invalid", "commit", "-q",
                    "-m", "fixture",
                ],
                cwd=root,
                check=True,
            )
            S._verify_identity_paths_committed(root)
            base_commit = subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=root, check=True,
                capture_output=True, text=True,
            ).stdout.strip()
            approved_origin = "https://example.invalid/approved-ai-berkshire.git"
            subprocess.run(
                ["git", "remote", "add", "origin", approved_origin],
                cwd=root,
                check=True,
            )
            S._verify_repository_lineage(
                root,
                expected_base_commit=base_commit,
                approved_origin_urls=(approved_origin,),
            )
            subprocess.run(
                ["git", "remote", "set-url", "origin", "https://example.invalid/wrong.git"],
                cwd=root,
                check=True,
            )
            with self.assertRaisesRegex(S.InputContractError, "origin URL"):
                S._verify_repository_lineage(
                    root,
                    expected_base_commit=base_commit,
                    approved_origin_urls=(approved_origin,),
                )
            subprocess.run(
                ["git", "remote", "set-url", "origin", approved_origin],
                cwd=root,
                check=True,
            )
            with self.assertRaisesRegex(S.InputContractError, "not an ancestor"):
                S._verify_repository_lineage(
                    root,
                    expected_base_commit="0" * 40,
                    approved_origin_urls=(approved_origin,),
                )
            with (root / S.ADAPTER_PATH).open("ab") as handle:
                handle.write(b"\n")
            with self.assertRaisesRegex(S.InputContractError, "committed HEAD"):
                S._verify_identity_paths_committed(root)


if __name__ == "__main__":
    unittest.main(verbosity=2)
