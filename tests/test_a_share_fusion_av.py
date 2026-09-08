from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from a_share_fusion_av import lifetime_history
from a_share_fusion_signals import anchored_signals
from test_a_share_fusion import bars


class AVLifetimeTests(unittest.TestCase):
    def test_warmup_does_not_precede_complete_action_coverage(self):
        days=['20191230','20191231','20200102','20200103','20200106']
        query={'start_date':'20190423','end_date':'20200106'}
        self.assertEqual(lifetime_history(days,query,days[-1],coverage_start='20200101'),days[2:])
        # Listing/query starts later than coverage must still be respected.
        query['start_date']='20200103'
        self.assertEqual(lifetime_history(days,query,days[-1],coverage_start='20200101'),days[3:])

    def test_delisted_calendar_ends_without_masking_real_gaps(self):
        days,rows=bars(90)
        query={'start_date':days[0],'end_date':days[80]}
        history=lifetime_history(days,query,days[-1],days[80])
        self.assertEqual(history,days[:80])
        rows[65]['volume']*=3
        rows[65]['amount_cny']*=3
        self.assertFalse(anchored_signals(rows[:80],history)[2])
        missing=[r for i,r in enumerate(rows[:80]) if i!=66]
        self.assertTrue(anchored_signals(missing,history)[2])
        with self.assertRaisesRegex(AssertionError,'QUERY_END_SHORT'):
            lifetime_history(days,query,days[-1])


if __name__=='__main__':unittest.main()
