"""Offline contract tests. All companies, facts and responses are synthetic."""

import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import a_share_top10_research as R


def fixture():
    facts = []
    for company in ("SYN_A", "SYN_B", "SYN_C"):
        facts.append({
            "id": company + "_revenue", "company_id": company,
            "kind": "NUMBER", "value": "100.00", "unit": "CNY",
            "status": "KNOWN", "core": True, "reason": "synthetic fixture",
            "source_url": "https://example.invalid/synthetic/" + company,
            "source_hash": R.digest(company), "revision_id": "fixture-v1",
            "availability_proof": "synthetic archived revision",
            "published_at": "2024-04-01T15:00:00+08:00",
            "available_at": "2024-04-01T15:00:00+08:00",
            "observed_at": "2024-04-01T16:00:00+08:00",
            "fetched_at": "2024-04-02T16:00:00+08:00",
        })
    alpha = copy.deepcopy(facts[0])
    alpha.update(id="SYN_A_factor", value="0.8", unit="ratio", core=False)
    return {
        "schema": R.INPUT_SCHEMA, "data_kind": "SYNTHETIC_TEST",
        "mode": "HISTORICAL_PIT_RESTRICTED",
        "freeze_at": "2024-04-03T18:00:00+08:00",
        "comparison_scope": ["SYN_A", "SYN_B", "SYN_C"], "top_n": 2,
        "research_horizon_trading_days": [60, 120], "background_horizon_years": [1, 3],
        "model_id": "offline-fixture", "workers": 2,
        "retries": 0, "fallback": False,
        "public_facts": facts,
        "alpha": {"public_facts_hash": R.digest(facts), "facts": [alpha]},
    }


def response(request):
    referenced = request.get("response_schema") == "BerkshireTop10ReferenceResponse.v2"
    companies = []
    for company in request["comparison_scope"]:
        fact = next(f for f in request["facts"] if f["company_id"] == company)
        companies.append({
            "company_id": company,
            "analysis": "历史报告与10-K是叙述，不是新的财务数值。",
            "claims": [fact["id"]] if referenced else [{"fact_id": fact["id"], "value": fact["value"], "unit": fact["unit"]}],
            "assumptions": ["仅为测试假设，不是真实预测"],
            "risks": ["合成资料不能支持投资结论"],
            "conclusion": "仅在合成样例中用于比较，非真实推荐。",
        })
    result = {
        "schema": request.get("response_schema", R.RESPONSE_SCHEMA), "role": request["role"],
        "request_hash": request["request_hash"], "model_id": "offline-fixture",
        "companies": companies,
    }
    if request["role"] == R.LEAD:
        # Deliberately not alphabetical: the validator must not rerank.
        result["ranking"] = [
            {"company_id": c, "status": "WAIT_FOR_CATALYST", "reason": "合成等待理由"}
            for c in ("SYN_C", "SYN_A")
        ]
    return result


class Top10OfflineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.run_dir = Path(self.temp.name) / "run"
        self.spec = fixture()

    def prepare(self):
        return R.prepare(self.spec, self.run_dir)

    def ingest(self, role, change=None):
        obj = response(R.request(self.run_dir, role))
        if change:
            change(obj)
        raw = json.dumps(obj, ensure_ascii=False).encode()
        return R.ingest(self.run_dir, role, raw)

    def test_full_fixture_preserves_leader_order_and_is_not_publishable(self):
        self.prepare()
        for role in R.RESEARCHERS:
            self.assertTrue(self.ingest(role)["valid"])
        self.assertEqual(R.status(self.run_dir)["state"], "RESEARCHERS_VALIDATED")
        audit = self.ingest(R.LEAD)
        self.assertEqual([r["company_id"] for r in audit["parsed"]["ranking"]], ["SYN_C", "SYN_A"])
        state = R.status(self.run_dir)
        self.assertEqual(state["state"], "OFFLINE_COMPLETE")
        self.assertFalse(state["publishable"])
        self.assertEqual(state["provider_calls"], 0)

    def test_native_four_do_not_see_alpha_and_hash_is_unaffected_by_alpha(self):
        self.prepare()
        other = copy.deepcopy(self.spec)
        other["alpha"]["facts"][0]["value"] = "99"
        second = Path(self.temp.name) / "second"
        R.prepare(other, second)
        for role in R.NATIVE_ROLES:
            first = R.request(self.run_dir, role)
            self.assertNotIn("SYN_A_factor", json.dumps(first))
            self.assertEqual(first["request_hash"], R.request(second, role)["request_hash"])
            self.assertIn("#### 任务", first["native_task"])
        self.assertNotEqual(R.request(self.run_dir, R.QUANT)["request_hash"], R.request(second, R.QUANT)["request_hash"])

    def test_future_publication_and_late_observation_cannot_enter_strict_mode(self):
        for field in ("published_at", "available_at", "observed_at"):
            with self.subTest(field=field):
                spec = fixture()
                spec["public_facts"][0][field] = "2024-04-04T15:00:00+08:00"
                spec["alpha"]["public_facts_hash"] = R.digest(spec["public_facts"])
                with self.assertRaisesRegex(R.ContractError, "FUTURE_EVIDENCE"):
                    R.validate_input(spec)

    def test_reconstruction_is_explicit_and_does_not_rewrite_late_observation(self):
        self.spec["public_facts"][0]["observed_at"] = "2026-08-31T10:00:00+08:00"
        self.spec["public_facts"][0]["fetched_at"] = "2026-08-31T10:00:00+08:00"
        self.spec["alpha"]["public_facts_hash"] = R.digest(self.spec["public_facts"])
        with self.assertRaises(R.ContractError):
            R.validate_input(self.spec)
        self.spec["mode"] = "HISTORICAL_DISCLOSURE_RECONSTRUCTION"
        self.prepare()
        self.assertEqual(R.request(self.run_dir, R.NATIVE_ROLES[0])["facts"][0]["observed_at"], "2026-08-31T10:00:00+08:00")

    def test_core_unknown_does_not_become_zero_or_complete_scope(self):
        self.spec["public_facts"][0].update(status="UNKNOWN", value=None, reason="synthetic missing source")
        self.spec["alpha"]["public_facts_hash"] = R.digest(self.spec["public_facts"])
        self.prepare()
        self.assertIsNone(R.request(self.run_dir, R.NATIVE_ROLES[0])["facts"][0]["value"])
        self.assertEqual(R.status(self.run_dir)["state"], "PAUSED_DATA_GAP")
        with self.assertRaisesRegex(R.ContractError, "LEAD_NOT_READY"):
            R.request(self.run_dir, R.LEAD)

    def test_not_applicable_preserves_source_value_and_optional_unknown_can_continue(self):
        self.spec["public_facts"][0].update(status="NOT_APPLICABLE", reason="synthetic applicability proof")
        self.spec["public_facts"][1].update(status="UNKNOWN", value=None, core=False, reason="optional synthetic gap")
        self.spec["alpha"]["public_facts_hash"] = R.digest(self.spec["public_facts"])
        self.prepare()
        self.assertEqual(R.request(self.run_dir, R.NATIVE_ROLES[0])["facts"][0]["value"], "100.00")
        self.assertEqual(R.status(self.run_dir)["state"], "PREPARED")

    def test_known_zero_is_distinct_from_missing_and_nonzero(self):
        self.spec["public_facts"][0].update(status="KNOWN_ZERO", value="0")
        self.spec["alpha"]["public_facts_hash"] = R.digest(self.spec["public_facts"])
        R.validate_input(self.spec)
        self.spec["public_facts"][0]["value"] = "1"
        self.spec["alpha"]["public_facts_hash"] = R.digest(self.spec["public_facts"])
        with self.assertRaisesRegex(R.ContractError, "KNOWN_ZERO_CONFLICT"):
            R.validate_input(self.spec)

    def test_wrong_unit_value_identity_and_cross_view_reference_are_rejected(self):
        self.prepare()
        req = R.request(self.run_dir, R.NATIVE_ROLES[0])
        mutations = [
            lambda r: r["companies"][0]["claims"][0].update(unit="USD"),
            lambda r: r["companies"][0]["claims"][0].update(value="200"),
            lambda r: r.update(model_id="deepseek-pro"),
            lambda r: r.update(request_hash="wrong"),
            lambda r: r["companies"][0]["claims"][0].update(fact_id="SYN_A_factor"),
            lambda r: r["companies"].pop(),
        ]
        for mutate in mutations:
            obj = response(req)
            mutate(obj)
            with self.subTest(obj=obj), self.assertRaises(R.ContractError):
                R.validate_response(obj, req)

    def test_raw_saved_before_failure_and_local_revalidation_costs_zero(self):
        self.prepare()
        role = R.NATIVE_ROLES[0]
        raw = json.dumps(response(R.request(self.run_dir, role)), ensure_ascii=False).encode()
        with patch.object(R, "validate_response", side_effect=R.ContractError("SIMULATED_VALIDATOR_BUG")):
            failed = R.ingest(self.run_dir, role, raw)
        self.assertFalse(failed["valid"])
        self.assertEqual((self.run_dir / (role + ".raw")).read_bytes(), raw)
        self.assertEqual(R.status(self.run_dir)["state"], "PAUSED")
        corrected = R.revalidate(self.run_dir, role)
        self.assertTrue(corrected["valid"])
        self.assertEqual(failed["raw_hash"], corrected["raw_hash"])
        self.assertEqual(len(list(self.run_dir.glob(role + ".audit.*.json"))), 2)
        self.assertEqual(R.status(self.run_dir)["provider_calls"], 0)
        with self.assertRaises(FileExistsError):
            R.ingest(self.run_dir, role, b"replacement forbidden")

    def test_provider_error_is_preserved_and_blocks_leader(self):
        self.prepare()
        role = R.NATIVE_ROLES[0]
        raw = b'{"error":{"type":"permission_denied"}}'
        audit = R.ingest(self.run_dir, role, raw)
        self.assertFalse(audit["valid"])
        self.assertEqual(audit["error"], "MODEL_ERROR")
        self.assertEqual((self.run_dir / (role + ".raw")).read_bytes(), raw)
        with self.assertRaisesRegex(R.ContractError, "LEAD_NOT_READY"):
            R.request(self.run_dir, R.LEAD)

    def test_only_unambiguous_outer_fence_is_normalized(self):
        self.prepare()
        role = R.NATIVE_ROLES[0]
        raw = ("```json\n" + json.dumps(response(R.request(self.run_dir, role))) + "\n```").encode()
        self.assertTrue(R.ingest(self.run_dir, role, raw)["valid"])
        self.assertEqual((self.run_dir / (role + ".raw")).read_bytes(), raw)
        for value in ('{"role":"a","role":"b"}', '{"value":NaN}', 'text {"a":1} more text'):
            with self.subTest(value=value), self.assertRaises(R.ContractError):
                R.parse_response(value.encode())

    def test_offline_entry_rejects_live_models_fallback_and_unbounded_scope(self):
        for key, value in (("model_id", "deepseek-flash"), ("retries", 1), ("workers", 3), ("fallback", True), ("data_kind", "REAL"), ("top_n", 3)):
            spec = fixture()
            spec[key] = value
            with self.subTest(key=key), self.assertRaises(R.ContractError):
                R.validate_input(spec)

    def test_changed_frozen_input_is_detected(self):
        self.prepare()
        # Tamper only with this test's temporary artifact.
        (self.run_dir / "input.json").write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(R.ContractError, "FROZEN_INPUT_CHANGED"):
            R.status(self.run_dir)

    def test_arrived_raw_is_saved_even_if_frozen_input_was_damaged(self):
        self.prepare()
        role = R.NATIVE_ROLES[0]
        raw = json.dumps(response(R.request(self.run_dir, role))).encode()
        (self.run_dir / "input.json").write_text("{}", encoding="utf-8")
        audit = R.ingest(self.run_dir, role, raw)
        self.assertFalse(audit["valid"])
        self.assertEqual(audit["error"], "FROZEN_INPUT_CHANGED")
        self.assertEqual((self.run_dir / (role + ".raw")).read_bytes(), raw)

    def test_copied_response_from_another_freeze_is_not_a_valid_checkpoint(self):
        self.prepare()
        role = R.NATIVE_ROLES[0]
        self.ingest(role)
        second = Path(self.temp.name) / "second"
        other = fixture()
        other["freeze_at"] = "2024-04-04T18:00:00+08:00"
        R.prepare(other, second)
        for path in [self.run_dir / (role + ".raw"), *self.run_dir.glob(role + ".audit.*.json")]:
            (second / path.name).write_bytes(path.read_bytes())
        self.assertEqual(R.status(second)["state"], "PAUSED")
        self.assertFalse(R.revalidate(second, role)["valid"])

    def test_leader_can_revalidate_its_own_saved_response_after_validator_fix(self):
        self.prepare()
        for role in R.RESEARCHERS:
            self.ingest(role)
        with patch.object(R, "validate_response", side_effect=R.ContractError("SIMULATED_VALIDATOR_BUG")):
            failed = self.ingest(R.LEAD)
        self.assertFalse(failed["valid"])
        self.assertTrue(R.revalidate(self.run_dir, R.LEAD)["valid"])
        self.assertEqual(R.status(self.run_dir)["state"], "OFFLINE_COMPLETE")

    def test_empty_leader_list_is_not_padded(self):
        self.prepare()
        for role in R.RESEARCHERS:
            self.ingest(role)
        audit = self.ingest(R.LEAD, lambda obj: obj.update(ranking=[]))
        self.assertTrue(audit["valid"])
        self.assertEqual(audit["parsed"]["ranking"], [])

    def test_leader_checkpoint_must_match_this_runs_research_reports(self):
        self.prepare()
        for role in R.ROLES:
            self.ingest(role)
        second = Path(self.temp.name) / "second"
        other = fixture()
        other["freeze_at"] = "2024-04-04T18:00:00+08:00"
        R.prepare(other, second)
        for role in R.RESEARCHERS:
            req = R.request(second, role)
            self.assertTrue(R.ingest(second, role, json.dumps(response(req)).encode())["valid"])
        for path in [self.run_dir / "leader-request.json", self.run_dir / (R.LEAD + ".raw"), *self.run_dir.glob(R.LEAD + ".audit.*.json")]:
            (second / path.name).write_bytes(path.read_bytes())
        self.assertEqual(R.status(second)["state"], "PAUSED")


if __name__ == "__main__":
    unittest.main()
