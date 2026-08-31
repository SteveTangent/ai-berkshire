"""Synthetic reuse tests only. No released outcomes, models, or network."""
import copy
import hashlib
import importlib.util
from pathlib import Path
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import a_share_candidate_event_study as E
from tools import a_share_pit_recency_measurement as M
# Reuse the existing synthetic fixture without an installed package named
# "tests" shadowing this repository's namespace directory.
_spec = importlib.util.spec_from_file_location("event_study_synthetic_fixture", ROOT / "tests/test_a_share_candidate_event_study.py")
assert _spec is not None and _spec.loader is not None
_fixture = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_fixture)
add_action = _fixture.add_action
add_action_evidence = _fixture.add_action_evidence
non_implemented_dividend_policy = _fixture.non_implemented_dividend_policy
payload = _fixture.payload
protocol = _fixture.protocol


OWNER = "c" * 40
REPLAY_RELEASE_SHA = "5" * 64


def seal(value, field):
    value.pop(field, None)
    value[field] = M.canonical_sha256(value)
    return value


def source_fixture():
    data = payload(31, session_count=155)
    rules = protocol(30, [5, 10, 20, 40, 60, 120])
    rules["expected_period_count"] = 20
    candidates = copy.deepcopy(data["periods"][0]["candidates"][:30])
    for candidate in candidates:
        candidate.update(selected=True, upstream_status="PASS_STRICT", sort_values={"roe_mean_pct": "18"})
    data["periods"] = [{"as_of": day, "freeze_at": f"{day[:4]}-{day[4:6]}-{day[6:]}T15:30:00+08:00",
                        "candidate_output_sha256": "a" * 64, "candidates": copy.deepcopy(candidates)}
                       for day in data["calendar_sessions"][:20]]
    data["lineage"] = {"asv3_strategy_used": False, "candidate_owner_commit": E.CANDIDATE_OWNER_COMMIT,
                       "raw_receipt_sha256": "b" * 64, "event_protocol_sha256": M.canonical_sha256(rules)}
    return seal(data, "input_sha256"), rules


def candidate_artifacts(source, arm="ORIGINAL", replace_last=False, reverse=False, count=2):
    artifacts = []
    for period in source["periods"][:count]:
        candidates = copy.deepcopy(period["candidates"])
        if replace_last:
            candidates[-1]["symbol"] = "600031.SH"
        if reverse:
            candidates.reverse()
            for index, row in enumerate(candidates, 1):
                row["candidate_rank"] = index
        symbols = [row["symbol"] for row in candidates]
        artifacts.append(seal({
            # Synthetic publication identity only; no real candidate artifacts are read.
            "schema_version": "AsharePITRecencyCandidates.v1", "artifact_class": "FORMAL", "arm_id": arm,
            "candidate_owner_commit": OWNER, "replay_release_sha256": REPLAY_RELEASE_SHA,
            "freeze_at": period["freeze_at"], "input_sha256": "1" * 64, "screen_output_sha256": "2" * 64,
            "policy_sha256": "3" * 64, "features_sha256": "4" * 64, "candidates": candidates,
            "candidate_members_sha256": M.canonical_sha256(sorted(symbols)),
            "candidate_order_sha256": M.canonical_sha256(symbols),
            "recency_audit": [{"symbol": row["symbol"], "roe_statistic_pct": "18", "annual_review_cautious": False}
                              for row in candidates],
        }, "output_sha256"))
    return artifacts


def released_fixture(source=None, baseline=None, artifacts=None):
    if source is None or baseline is None:
        source, baseline = source_fixture()
    artifacts = artifacts if artifacts is not None else candidate_artifacts(source)
    data = M.build_arm_input(source, artifacts, baseline, candidate_owner_commit=OWNER, sample_mode="smoke2")
    rules = copy.deepcopy(baseline)
    rules.update(data["lineage"]["required_evidence_sha256"])
    rules["expected_period_count"] = 2
    auth = seal({
        "schema_version": M.AUTHORIZATION_SCHEMA, "approved_by": "user", "outcome_only": True,
        "candidate_owner_commit": OWNER, "source_input_sha256": source["input_sha256"],
        "approved_measurements": [{"arm_id": data["lineage"]["arm_id"], "sample_mode": "smoke2",
                                   "input_sha256": data["input_sha256"],
                                   "candidate_artifacts_sha256": data["lineage"]["candidate_artifacts_sha256"],
                                   "protocol_body_sha256": M.protocol_body_sha256(rules)}],
    }, "authorization_sha256")
    for key in M.POLICY_KEYS:
        if key in rules:
            rules[key]["authorization_sha256"] = auth["authorization_sha256"]
    release = seal({
        "schema_version": M.RELEASE_SCHEMA, "arm_id": data["lineage"]["arm_id"], "sample_mode": "smoke2",
        "candidate_owner_commit": OWNER,
        "execution_fork": {"repository": E.FORK_REPOSITORY, "commit": OWNER,
                           "upstream_repository": E.UPSTREAM_REPOSITORY, "upstream_commit": E.UPSTREAM_COMMIT},
        "code_files_sha256": {path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in M.CODE_FILES},
        "baseline_engine": {"commit": "d" * 40, "file_sha256": hashlib.sha256((ROOT / M.ENGINE_PATH).read_bytes()).hexdigest()},
        "baseline_protocol_sha256": M.canonical_sha256(baseline), "source_input_sha256": source["input_sha256"],
        "candidate_artifacts_sha256": data["lineage"]["candidate_artifacts_sha256"], "input_sha256": data["input_sha256"],
        "protocol_sha256": M.canonical_sha256(rules), "measurement_authorization_sha256": auth["authorization_sha256"],
        "expected_periods": [period["as_of"] for period in data["periods"]], "expected_candidate_slots": 60,
        "paper_only": True, "formal_purchase_enabled": False,
    }, "release_sha256")
    return data, rules, release, auth, baseline


def fake_git(root, *arguments):
    if arguments == ("rev-parse", "HEAD"):
        return OWNER.encode()
    if arguments == ("config", "--get", "remote.origin.url"):
        return b"git@github.com:SteveTangent/ai-berkshire.git"
    if arguments[0] in {"merge-base", "status", "diff"}:
        return b""
    if arguments[0] == "show":
        return (ROOT / arguments[1].split(":", 1)[1]).read_bytes()
    raise AssertionError(arguments)


def measurement_revision(baseline, engine):
    policy = copy.deepcopy(_fixture.pre_entry_gift_fixture()[1]["pre_entry_share_gift_policy"])
    policy.pop("authorization_sha256")
    return {"schema_version": M.REVISION_SCHEMA, "approved_by": "user", "authorization_date": "2026-08-31",
            "outcome_only": True, "candidate_membership_or_order_modified": False, "source_values_modified": False,
            "allowed_protocol_changes": ["horizons_sessions", "pre_entry_share_gift_policy"],
            "candidate_owner_commit": OWNER, "baseline_engine": engine,
            "baseline_protocol_sha256": M.canonical_sha256(baseline), "horizons_sessions": [30, 60, 90, 120],
            "pre_entry_share_gift_policy": policy, "placeholder_policy": {
                "maximum_unresolved_companies": 1, "unknown_return": None, "complete_aggregate_when_missing": False,
                "second_company_or_structural_error": "STOP", "local_error_codes": sorted(M.LOCAL_PLACEHOLDER_CODES)}}


def revised_fixture():
    data, rules, release, auth, baseline = released_fixture()
    revision = measurement_revision(baseline, release["baseline_engine"])
    rules["horizons_sessions"] = revision["horizons_sessions"]
    rules["pre_entry_share_gift_policy"] = copy.deepcopy(revision["pre_entry_share_gift_policy"])
    auth["measurement_revision"] = revision
    auth["approved_measurements"][0]["protocol_body_sha256"] = M.protocol_body_sha256(rules)
    seal(auth, "authorization_sha256")
    for key in M.POLICY_KEYS:
        if key in rules:
            rules[key]["authorization_sha256"] = auth["authorization_sha256"]
    release.update(protocol_sha256=M.canonical_sha256(rules), measurement_authorization_sha256=auth["authorization_sha256"],
                   measurement_revision_sha256=M.canonical_sha256(revision), code_files_sha256={
                       path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in M.REVISION_CODE_FILES})
    seal(release, "release_sha256")
    return data, rules, release, auth, baseline


class RecencyMeasurementTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(E, "_git_output", side_effect=fake_git)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_build_new_membership_uses_exact_blocks_and_never_edits_sources(self):
        source, rules = source_fixture()
        artifacts = candidate_artifacts(source, "MEAN5", replace_last=True)
        before = M.canonical_sha256([source, rules, artifacts])
        data = M.build_arm_input(source, artifacts, rules, candidate_owner_commit=OWNER, sample_mode="smoke2")
        self.assertEqual(before, M.canonical_sha256([source, rules, artifacts]))
        self.assertNotEqual(source["input_sha256"], data["input_sha256"])
        self.assertNotIn("600030.SH", data["securities"])
        self.assertIn("600031.SH", data["securities"])
        self.assertEqual(data["securities"]["600031.SH"], source["securities"]["600031.SH"])
        self.assertIsNot(data["securities"]["600031.SH"], source["securities"]["600031.SH"])
        self.assertEqual(data["periods"][0]["candidates"], artifacts[0]["candidates"])
        self.assertEqual(data["lineage"]["source_lineage"], source["lineage"])
        self.assertEqual(data["lineage"]["candidate_replay_release_sha256"], REPLAY_RELEASE_SHA)
        self.assertTrue(all(row["artifact_class"] == "FORMAL" and row["candidate_owner_commit"] == OWNER
                            and row["replay_release_sha256"] == REPLAY_RELEASE_SHA
                            for row in data["lineage"]["candidate_artifacts"]))

    def test_unpublished_wrong_owner_or_mixed_replay_candidates_are_rejected(self):
        source, rules = source_fixture()
        for field, value, error in (
            ("artifact_class", "TEST_ONLY", "unsupported candidate artifact"),
            ("candidate_owner_commit", "d" * 40, "candidate artifact owner mismatch"),
            ("candidate_owner_commit", None, "candidate artifact owner mismatch"),
            ("replay_release_sha256", None, "candidate replay release missing"),
            ("replay_release_sha256", "not-a-hash", "candidate replay release missing"),
            ("replay_release_sha256", "6" * 64, "mixed candidate replay releases"),
        ):
            with self.subTest(field=field, value=value):
                artifacts = candidate_artifacts(source)
                artifacts[1][field] = value
                seal(artifacts[1], "output_sha256")
                with self.assertRaisesRegex(E.StudyContractError, error):
                    M.build_arm_input(source, artifacts, rules, candidate_owner_commit=OWNER, sample_mode="smoke2")

    def test_release_rechecks_publication_identity_after_input_is_resealed(self):
        for target, value in (("artifact_class", "TEST_ONLY"), ("candidate_owner_commit", "d" * 40),
                              ("replay_release_sha256", "6" * 64), ("lineage_replay", None)):
            with self.subTest(target=target):
                data, rules, release, auth, baseline = released_fixture()
                if target == "lineage_replay":
                    data["lineage"]["candidate_replay_release_sha256"] = value
                    error = "candidate replay release identity missing"
                else:
                    data["lineage"]["candidate_artifacts"][1][target] = value
                    error = "candidate publication identity drift"
                seal(data, "input_sha256")
                release["input_sha256"] = data["input_sha256"]
                auth["approved_measurements"][0]["input_sha256"] = data["input_sha256"]
                seal(auth, "authorization_sha256")
                release["measurement_authorization_sha256"] = auth["authorization_sha256"]
                seal(release, "release_sha256")
                with mock.patch.object(E, "run_study", side_effect=AssertionError("no returns for bad identity")):
                    with self.assertRaisesRegex(E.StudyContractError, error):
                        M.measure_arm(data, rules, release, auth, baseline)

    def test_bad_candidate_hash_date_status_and_count_stop_without_filling(self):
        source, rules = source_fixture()
        for case in ("hash", "date", "count", "status", "mixed_arm"):
            with self.subTest(case=case):
                artifacts = candidate_artifacts(source)
                if case == "date":
                    artifacts[0]["freeze_at"] = source["periods"][1]["freeze_at"]
                elif case == "count":
                    artifacts[0]["candidates"].pop()
                elif case == "status":
                    artifacts[0]["candidates"][0]["upstream_status"] = "FAIL"
                elif case == "mixed_arm":
                    artifacts[0]["arm_id"] = "LATEST1"
                if case != "hash":
                    seal(artifacts[0], "output_sha256")
                else:
                    artifacts[0]["output_sha256"] = "f" * 64
                with self.assertRaises(E.StudyContractError):
                    M.build_arm_input(source, artifacts, rules, candidate_owner_commit=OWNER, sample_mode="smoke2")

    def test_default_dry_run_computes_nothing_and_preserves_all_denominators(self):
        args = released_fixture()
        with mock.patch.object(E, "run_study", side_effect=AssertionError("must not calculate")):
            response = M.measure_arm(*args)
        self.assertEqual(response["status"], "DRY_RUN_VERIFIED")
        self.assertEqual(response["returns_computed"], 0)
        self.assertEqual(response["expected_candidate_slots"], 60)
        self.assertEqual(response["expected_event_count"], 360)

    def test_smoke_protocol_declares_two_periods_not_baseline_twenty(self):
        data, rules, release, auth, baseline = released_fixture()
        self.assertEqual(baseline["expected_period_count"], 20)
        self.assertEqual(rules["expected_period_count"], 2)
        self.assertEqual(M.measure_arm(data, rules, release, auth, baseline)["status"], "DRY_RUN_VERIFIED")
        rules["expected_period_count"] = 20
        with self.assertRaisesRegex(E.StudyContractError, "protocol sample count mismatch"):
            M.measure_arm(data, rules, release, auth, baseline)

    def test_missing_security_or_coverage_blocks_without_dropping_candidates(self):
        for missing in ("security", "coverage"):
            with self.subTest(missing=missing):
                source, rules = source_fixture()
                if missing == "security":
                    del source["securities"]["600001.SH"]
                else:
                    del source["securities"]["600001.SH"]["query_coverage"]["daily"]
                seal(source, "input_sha256")
                with mock.patch.object(E, "run_study", side_effect=AssertionError("no partial averages")):
                    result = M.measure_arm(*released_fixture(source, rules), execute=True)
                self.assertEqual(result["status"], "BLOCKED")
                self.assertEqual(result["returns_computed"], 0)
                self.assertEqual(result["expected_event_count"], 360)
                self.assertEqual(result["alarms"][0]["symbol"], "600001.SH")

    def test_all_eight_arms_and_only_registered_sample_modes(self):
        source, rules = source_fixture()
        for arm in M.ARM_IDS:
            data = M.build_arm_input(source, candidate_artifacts(source, arm), rules,
                                     candidate_owner_commit=OWNER, sample_mode="smoke2")
            self.assertEqual(data["lineage"]["arm_id"], arm)
        for mode in ("quick", "pilot19"):
            with self.assertRaises(E.StudyContractError):
                M.build_arm_input(source, candidate_artifacts(source), rules, candidate_owner_commit=OWNER, sample_mode=mode)
        full = M.build_arm_input(source, candidate_artifacts(source, count=20), rules,
                                  candidate_owner_commit=OWNER, sample_mode="pilot20")
        self.assertEqual(sum(len(period["candidates"]) for period in full["periods"]), 600)

    def test_evidence_subset_hash_is_rebound_without_altering_any_fact(self):
        source, rules = source_fixture()
        action = add_action(source, cash="0", stock="0")
        add_action_evidence(source, rules, action)
        # A fact for the unused 31st security must not leak into the arm input.
        other = copy.deepcopy(action)
        other["ts_code"] = "600031.SH"
        source["securities"]["600031.SH"]["dividend"].append(other)
        add_action_evidence(source, rules, other)
        seal(source, "input_sha256")
        args = released_fixture(source, rules)
        data, rebound = args[:2]
        self.assertNotEqual(rules["approved_corporate_action_evidence_sha256"], rebound["approved_corporate_action_evidence_sha256"])
        self.assertEqual(data["securities"]["600001.SH"], source["securities"]["600001.SH"])
        self.assertEqual(M.measure_arm(*args)["status"], "DRY_RUN_VERIFIED")
        corrupt = copy.deepcopy(source)
        corrupt["securities"]["600001.SH"]["corporate_action_evidence"][0]["source_sha256"] = "9" * 64
        seal(corrupt, "input_sha256")
        with self.assertRaises(E.StudyContractError):
            M.build_arm_input(corrupt, candidate_artifacts(corrupt), rules, candidate_owner_commit=OWNER, sample_mode="smoke2")

    def test_rank_only_does_not_change_equal_weight_economic_results(self):
        source, rules = source_fixture()
        one = M.measure_arm(*released_fixture(source, rules), execute=True)["result"]
        two = M.measure_arm(*released_fixture(source, rules, candidate_artifacts(source, "MEAN5", reverse=True)), execute=True)["result"]
        self.assertNotEqual(one["candidate_identity_sha256"], two["candidate_identity_sha256"])
        self.assertEqual(one["horizon_summaries"], two["horizon_summaries"])
        self.assertEqual(M.economic_results_sha256(one), M.economic_results_sha256(two))

    def test_saved_result_reuse_checks_full_summaries_without_repricing(self):
        args = released_fixture()
        result = M.measure_arm(*args, execute=True)["result"]
        with mock.patch.object(E, "run_study", side_effect=AssertionError("must not reprice")):
            reused = M.measure_arm(*args, execute=True, existing_result=result)
            self.assertTrue(reused["reused_existing_result"])
            self.assertEqual(reused["returns_computed"], 0)
            bad = copy.deepcopy(result)
            bad["horizon_summaries"][0]["frozen_period_count"] = 999
            seal(bad, "result_sha256")
            with self.assertRaises(E.StudyContractError):
                M.measure_arm(*args, existing_result=bad)

    def test_new_policy_scope_required_but_economic_parameters_unchanged(self):
        source, baseline = source_fixture()
        baseline["non_implemented_dividend_policy"] = non_implemented_dividend_policy()
        args = released_fixture(source, baseline)
        self.assertEqual(M.measure_arm(*args)["status"], "DRY_RUN_VERIFIED")
        data, rules, release, auth, baseline = copy.deepcopy(args)
        rules["non_implemented_dividend_policy"]["authorization_sha256"] = baseline["non_implemented_dividend_policy"]["authorization_sha256"]
        release["protocol_sha256"] = M.canonical_sha256(rules)
        seal(release, "release_sha256")
        with self.assertRaisesRegex(E.StudyContractError, "old authorization scope"):
            M.measure_arm(data, rules, release, auth, baseline)
        data, rules, release, auth, baseline = copy.deepcopy(args)
        rules["slippage_bps"] = "0"
        release["protocol_sha256"] = M.canonical_sha256(rules)
        seal(release, "release_sha256")
        with self.assertRaisesRegex(E.StudyContractError, "economic protocol changed"):
            M.measure_arm(data, rules, release, auth, baseline)

    def test_wrong_authorization_new_input_head_or_engine_is_rejected(self):
        for target in ("scope", "source", "owner", "engine", "HEAD"):
            with self.subTest(target=target):
                data, rules, release, auth, baseline = released_fixture()
                if target == "scope":
                    auth["approved_measurements"][0]["input_sha256"] = "f" * 64
                    seal(auth, "authorization_sha256")
                    release["measurement_authorization_sha256"] = auth["authorization_sha256"]
                elif target == "source":
                    release["source_input_sha256"] = "f" * 64
                elif target == "owner":
                    release["candidate_owner_commit"] = E.CANDIDATE_OWNER_COMMIT
                elif target == "engine":
                    release["baseline_engine"]["file_sha256"] = "f" * 64
                else:
                    release["execution_fork"]["commit"] = "e" * 40
                seal(release, "release_sha256")
                with self.assertRaises(E.StudyContractError):
                    M.measure_arm(data, rules, release, auth, baseline, execute=True)

    def test_engine_contract_failure_is_blocked_not_partial_success(self):
        source, rules = source_fixture()
        source["benchmark_daily"][0]["ts_code"] = "WRONG"
        seal(source, "input_sha256")
        result = M.measure_arm(*released_fixture(source, rules), execute=True)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["returns_computed"], 0)
        self.assertEqual(result["expected_event_count"], 360)
        self.assertEqual(result["alarms"][0]["code"], "ENGINE_CONTRACT_BLOCKED")

    def test_internal_missing_quote_keeps_slots_and_suppresses_complete_means(self):
        source, rules = source_fixture()
        del source["securities"]["600001.SH"]["daily"][3]
        seal(source, "input_sha256")
        response = M.measure_arm(*released_fixture(source, rules), execute=True)
        self.assertEqual(response["status"], "BLOCKED")
        self.assertEqual(response["events_evaluated"], 360)
        self.assertEqual(response["returns_computed"], 348)
        self.assertEqual(response["result"]["event_count"], 360)
        self.assertTrue(all(row["period_equal_weight_means"] is None for row in response["result"]["horizon_summaries"]))

    def test_old_baseline_exact_reproduction_and_mismatch_detection(self):
        original = payload(1)
        baseline = protocol(1)
        seal(original, "input_sha256")
        reference = E.run_study(original, baseline)
        reference.update(paper_only=True, lineage={"input": {"input_sha256": original["input_sha256"]},
                                                  "protocol": {"protocol_sha256": M.canonical_sha256(baseline)}})
        seal(reference, "result_sha256")
        with mock.patch.object(E, "run_study", side_effect=AssertionError("baseline dry-run")):
            self.assertEqual(M.reproduce_baseline(original, baseline, reference)["returns_computed"], 0)
        self.assertEqual(M.reproduce_baseline(original, baseline, reference, execute=True)["status"], "EXACT_REPRODUCTION")
        reference["events"][0]["net_return"] = "99"
        seal(reference, "result_sha256")
        with self.assertRaisesRegex(E.StudyContractError, "exact reproduction failed"):
            M.reproduce_baseline(original, baseline, reference, execute=True)

    def test_explicit_revision_four_horizons_only_and_saved_reuse(self):
        args = revised_fixture()
        with mock.patch.object(E, "run_study", side_effect=AssertionError("dry run must not price")):
            self.assertEqual(M.measure_arm(*args)["status"], "DRY_RUN_VERIFIED")
        run = M.measure_arm(*args, execute=True)
        self.assertEqual(run["expected_event_count"], 240)
        self.assertEqual(run["status"], "COMPLETED")
        self.assertIn("pre_entry_share_gift_audit", run["result"])
        with mock.patch.object(E, "run_study", side_effect=AssertionError("reuse must not price")):
            self.assertTrue(M.measure_arm(*args, execute=True, existing_result=run["result"])["reused_existing_result"])

    def test_revision_cannot_change_costs_time_candidates_or_tolerance(self):
        for field, value in (("slippage_bps", "0"), ("shares_per_event", 200), ("commission_rate", "0"),
                             ("cutoff_date", "20991231"), ("maximum_exit_delay_sessions", 5),
                             ("reference_price_tolerance_ticks", "99"), ("horizons_sessions", [30, 60])):
            with self.subTest(field=field):
                data, rules, release, auth, baseline = revised_fixture()
                rules[field] = value
                release["protocol_sha256"] = M.canonical_sha256(rules)
                seal(release, "release_sha256")
                with self.assertRaises(E.StudyContractError):
                    M.measure_arm(data, rules, release, auth, baseline, execute=True)

    def test_revision_does_not_allow_candidate_code_changes_or_unbound_original_engine(self):
        args = revised_fixture()
        def changed_git(root, *arguments):
            if arguments[0] == "diff":
                return b"tools/a_share_pit_top30.py\0"
            return fake_git(root, *arguments)
        with mock.patch.object(E, "_git_output", side_effect=changed_git):
            with self.assertRaisesRegex(E.StudyContractError, "candidate code changed"):
                M.measure_arm(*args)
        data, rules, release, auth, baseline = revised_fixture()
        release["baseline_engine"]["file_sha256"] = "f" * 64
        seal(release, "release_sha256")
        with self.assertRaises(E.StudyContractError):
            M.measure_arm(data, rules, release, auth, baseline)

    def test_local_placeholder_is_unknown_not_success_and_rejects_structural_errors(self):
        revision = revised_fixture()[3]["measurement_revision"]
        row = {"status": "BLOCKED", "as_of": "20220110", "symbol": "600001.SH", "horizon_sessions": 30,
               "net_return": None, "blocker": {"code": "INVALID_DATE", "detail": "dividend.ex_date"}}
        run = {"status": "BLOCKED", "result": {"events": [row]}}
        self.assertIsNone(M.local_placeholder_issues(run, None))
        self.assertIsNone(M.local_placeholder_issues({**run, "alarms": [{"code": "PREFLIGHT"}]}, revision))
        issues = M.local_placeholder_issues(run, revision)
        self.assertEqual(issues[0]["net_return"], None)
        for code, detail in (("INVALID_DATE", "trade_date"), ("CASH_PRECISION_EXCESSIVE", "0.2"),
                             ("CANDIDATE_ORDER_CHANGED", "rank"), ("BENCHMARK_OPEN_MISSING", "date")):
            row["blocker"] = {"code": code, "detail": detail}
            self.assertIsNone(M.local_placeholder_issues(run, revision))


if __name__ == "__main__":
    unittest.main()
