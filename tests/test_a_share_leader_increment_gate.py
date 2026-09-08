import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import a_share_leader_increment_gate as G


class GateTests(unittest.TestCase):
    def setUp(self):
        self.reference = [f"C{i:03d}" for i in range(1, 11)]
        self.request = {"facts": [
            {"id": cid + suffix, "value": json.dumps({"factor_confirmation": {"status": "CONFLICT"}})}
            for cid in self.reference + ["C011"] for suffix in (".alpha.price_volume", ".financial_quality")]}

    def run_gate(self, cid, text):
        report = {"companies": [{"company_id": cid, "analysis": text}],
                  "ranking": [{"company_id": cid, "reason": text}]}
        before = copy.deepcopy(report)
        with patch.object(G.S, "inspect", return_value={"machine_valid": True}):
            result = G.inspect(report, self.request, self.reference)
        self.assertEqual(report, before)
        self.assertFalse(result["ranking_modified"])
        return result

    def test_missing_peer_comparison_blocks_shape_valid_report(self):
        result = self.run_gate("C011", "财务质量优秀，趋势健康。")
        self.assertEqual(result["errors"][0]["code"], "REPLACEMENT_COMPARISON_MISSING")

    def test_explicit_state_contradiction_blocks_even_kept_member(self):
        result = self.run_gate("C001", "量价因子确认SUPPORT，等待催化。")
        self.assertEqual(result["errors"][0]["code"], "FACTOR_CONFIRMATION_CONTRADICTION")

    def test_sourced_pair_meets_structure_without_certifying_prose(self):
        result = self.run_gate("C011", "对比C001，C011.financial_quality与C001.financial_quality有差异；量价确认CONFLICT。")
        self.assertTrue(result["passed"])
        self.assertTrue(result["unverified_free_prose"])


if __name__ == "__main__":
    unittest.main()
