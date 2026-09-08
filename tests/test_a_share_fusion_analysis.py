from pathlib import Path
import sys
import unittest
import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from a_share_fusion_analysis import holm,circular_intervals


class InferenceTests(unittest.TestCase):
    def test_known_holm_example_with_blocked_comparison(self):
        np.testing.assert_allclose(holm([.01,.04,.03,1.]),[.04,.09,.09,1.])

    def test_constant_daily_difference_has_no_sampling_uncertainty(self):
        point,ci,p=circular_intervals(np.full((100,1),.001),30,199,1)
        np.testing.assert_allclose(point,[.252]);np.testing.assert_allclose(ci,[[.252],[.252]])
        self.assertEqual(float(p[0]),.005)

    def test_joint_blocks_preserve_opposite_pair_dependence(self):
        x=np.random.default_rng(4).normal(size=123)
        point,ci,p=circular_intervals(np.column_stack([x,-x]),30,199,7)
        self.assertAlmostEqual(point[0],-point[1]);self.assertAlmostEqual(ci[0,0],-ci[1,1]);self.assertEqual(p[0],p[1])


if __name__=='__main__':unittest.main()
