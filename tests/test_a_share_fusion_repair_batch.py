from pathlib import Path
from copy import deepcopy
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from a_share_fusion_repair_batch import adjudicate
from a_share_portfolio_io import digest


class DuplicateAdjudicationTests(unittest.TestCase):
    def test_exact_hash_only_exclusion_keeps_original_in_audit(self):
        zero={'ex_date':'20210618','cash_div_tax':'0'};actual={**zero,'cash_div_tax':'.16'}
        rows=[zero,actual,{'ex_date':'20220620','cash_div_tax':'.17'}]
        data={'securities':{'s':{'dividend':deepcopy(rows)}}}
        record={'ts_code':'s','ex_date':'20210618','before_row_sha256s':[digest(zero),digest(actual)],
            'exclude_row_sha256s':[digest(zero)],'evidence':{'ex_date':'20210618','raw_row_sha256':digest(actual)}}
        audit=adjudicate(data,{'records':[record]})
        self.assertEqual(data['securities']['s']['dividend'],rows[1:])
        self.assertEqual(audit[0]['excluded_original_rows'],[zero])
        with self.assertRaisesRegex(AssertionError,'SOURCE_MISMATCH'):adjudicate(data,{'records':[record]})


if __name__=='__main__':unittest.main()
