import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import a_share_architecture_diagnostic as D


class DiagnosticTests(unittest.TestCase):
    def test_empty_slots_and_changed_denominator_reconcile(self):
        ref = list("abcdefghij")
        selected = list("abcdefxy")
        returns = dict.fromkeys(ref + selected, .10)
        result = D.decompose(ref, selected, returns)
        self.assertAlmostEqual(result["membership_effect"], -.02)
        self.assertAlmostEqual(result["normalization_effect"], .02)
        self.assertAlmostEqual(result["published_mean_gap"], 0)
        self.assertEqual(result["empty_slots"], 2)

    def test_order_has_no_equal_slot_effect_and_duplicates_fail(self):
        ref = list("abcdefghij")
        returns = {s: i / 100 for i, s in enumerate(ref)}
        self.assertAlmostEqual(D.decompose(ref, ref[::-1], returns)["membership_effect"], 0)
        with self.assertRaises(Exception):
            D.partition(ref, ["a", "a"])
        with self.assertRaises(Exception):
            D.decompose(ref, ref, {})


if __name__ == "__main__":
    unittest.main()
