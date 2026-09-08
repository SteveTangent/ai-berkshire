from pathlib import Path
import sys
import unittest
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from a_share_fusion_signal_decay import evaluate_ranking


class DecayTests(unittest.TestCase):
    def test_unknown_interior_label_is_not_filled_or_reranked(self):
        ranking = list('abcde')
        closes = np.array([[10.] * 5, [10., np.nan, 10., 10., 10.], [15., 14., 13., 12., 11.]])
        r = evaluate_ranking(ranking, closes, {s: i for i, s in enumerate(ranking)})
        self.assertEqual(r['label_count'], 4)
        self.assertEqual(r['missing_label_symbols'], ['b'])
        self.assertNotIn('2', r['quintiles'])
        self.assertEqual(r['rank_ic_high_is_better'], None)

    def test_rank_ic_direction_and_price_scale_invariance(self):
        ranking = list('abcde')
        closes = np.array([[10.] * 5, [15., 14., 13., 12., 11.]])
        si = {s: i for i, s in enumerate(ranking)}
        r = evaluate_ranking(ranking, closes, si)
        self.assertAlmostEqual(r['rank_ic_high_is_better'], 1.)
        scaled = evaluate_ranking(ranking, closes * np.array([2., 3., 5., 7., 11.]), si)
        self.assertEqual(r, scaled)


if __name__ == '__main__':
    unittest.main()
