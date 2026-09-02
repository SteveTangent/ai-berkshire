#!/usr/bin/env python3
"""financial_rigor.py 回归测试.

覆盖已修复的缺陷：

  BUG  Windows 控制台 GBK 编码崩溃
       verify_market_cap() 在偏差 > 5% 时打印 "❌ 警告"，U+274C 在 GBK
       控制台抛 UnicodeEncodeError 直接退出。

       危害尤其大：**崩溃的恰恰是「偏差超标」这条最该被看到的告警路径**。
       偏差正常时打印 ✅（U+2705）同样会崩，但用户至少能从退出码察觉；
       而在"验算失败"时静默退出，会让人误以为脚本没跑或跑过了。

运行：  python tests/test_financial_rigor.py
"""

import io
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stdout

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'tools'))

import financial_rigor as F  # noqa: E402

_TOOLS = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'tools')


def _run(args, encoding='gbk'):
    """在模拟的 GBK 控制台下执行 financial_rigor.py。"""
    env = dict(os.environ)
    env['PYTHONIOENCODING'] = encoding
    env.pop('PYTHONUTF8', None)
    return subprocess.run(
        [sys.executable, os.path.join(_TOOLS, 'financial_rigor.py')] + args,
        capture_output=True, env=env)


class TestGbkConsoleSurvival(unittest.TestCase):

    def test_pass_path_prints_check_mark(self):
        """偏差 0%，打印 ✅（U+2705）——GBK 下不得崩溃。"""
        proc = _run(['verify-market-cap', '--price', '8.00',
                     '--shares', '500000000', '--reported', '4000000000',
                     '--currency', 'CNY'])
        self.assertEqual(proc.returncode, 0,
                         proc.stderr.decode('utf-8', 'replace')[-800:])
        self.assertNotIn(b'UnicodeEncodeError', proc.stderr)

    def test_fail_path_prints_cross_mark(self):
        """偏差超标，打印 ❌（U+274C）——这条路径是原 bug 的触发点。"""
        proc = _run(['verify-market-cap', '--price', '8.00',
                     '--shares', '500000000', '--reported', '40.00',
                     '--currency', 'CNY'])
        self.assertEqual(
            proc.returncode, 0,
            "偏差超标告警路径在 GBK 控制台崩溃了：\n"
            + proc.stderr.decode('utf-8', 'replace')[-800:])
        self.assertNotIn(b'UnicodeEncodeError', proc.stderr)
        self.assertIn('❌', proc.stdout.decode('utf-8', 'replace'),
                      "告警符号应当被输出（哪怕替换字符），而非静默退出")

    def test_warn_path_prints_warning_sign(self):
        """偏差 1%~5%，打印 ⚠️（U+26A0 U+FE0F，含变体选择符）。"""
        # 8.00 × 500,000,000 = 4,000,000,000；报告值放大 3% 触发警告档
        proc = _run(['verify-market-cap', '--price', '8.00',
                     '--shares', '500000000', '--reported', '4120000000',
                     '--currency', 'CNY'])
        self.assertEqual(proc.returncode, 0,
                         proc.stderr.decode('utf-8', 'replace')[-800:])
        self.assertNotIn(b'UnicodeEncodeError', proc.stderr)

    def test_cross_validate_under_gbk(self):
        proc = _run(['cross-validate', '--field', '2025营业收入',
                     '--values', '{"来源甲":1234567890.12,"来源乙":1234567890.12}',
                     '--unit', '元'])
        self.assertEqual(proc.returncode, 0,
                         proc.stderr.decode('utf-8', 'replace')[-800:])
        self.assertNotIn(b'UnicodeEncodeError', proc.stderr)

    def test_three_scenario_under_gbk(self):
        proc = _run(['three-scenario', '--price', '8.00', '--eps', '0.5000',
                     '--shares', '5.0000', '--growth', '0.15', '0.03', '-0.10',
                     '--pe', '22', '15', '10', '--years', '3',
                     '--currency', 'CNY'])
        self.assertEqual(proc.returncode, 0,
                         proc.stderr.decode('utf-8', 'replace')[-800:])
        self.assertNotIn(b'UnicodeEncodeError', proc.stderr)


class TestForceUtf8Stdio(unittest.TestCase):

    def test_idempotent(self):
        F._force_utf8_stdio()
        F._force_utf8_stdio()

    def test_tolerates_non_reconfigurable_stream(self):
        orig = sys.stdout
        try:
            sys.stdout = io.BytesIO()  # 没有 reconfigure 方法
            F._force_utf8_stdio()      # 不应抛异常
        finally:
            sys.stdout = orig


class TestMarketCapMathUnaffected(unittest.TestCase):
    """确认编码修复没有改动计算逻辑。"""

    def test_exact_match_returns_true(self):
        self.assertTrue(F.verify_market_cap(8.00, 500000000, 4000000000, 'CNY'))

    def test_gross_mismatch_returns_false(self):
        self.assertFalse(F.verify_market_cap(8.00, 500000000, 40.00, 'CNY'))


class TestSignedAndZeroValidation(unittest.TestCase):
    """Fork regression cases; synthetic values, no historical outputs rewritten."""

    def setUp(self):
        capture = redirect_stdout(io.StringIO())
        capture.__enter__()
        self.addCleanup(capture.__exit__, None, None, None)

    def test_zero_reported_cap_is_not_verification_success(self):
        self.assertFalse(F.verify_market_cap('8', '500000000', '0'))

    def test_invalid_market_cap_inputs_do_not_pass(self):
        for args in (('-8', '-500000000', '4000000000'), ('NaN', '1', '1'), ('8', '1', 'Infinity')):
            with self.subTest(args=args):
                self.assertFalse(F.verify_market_cap(*args))

    def test_negative_disagreement_is_detected(self):
        self.assertFalse(F.cross_validate('loss', {'A': '-100', 'B': '-200'})['all_consistent'])
        self.assertTrue(F.cross_validate('loss', {'A': '-100', 'B': '-100'})['all_consistent'])

    def test_zero_median_does_not_hide_opposite_values(self):
        self.assertFalse(F.cross_validate('income', {'A': '-100', 'B': '100'})['all_consistent'])
        self.assertTrue(F.cross_validate('income', {'A': '0', 'B': '0'})['all_consistent'])

    def test_insufficient_sources_and_nonfinite_values_cannot_validate(self):
        for sources in ({}, {'A': '100'}, {'A': 'NaN', 'B': '100'}, {'A': 'Infinity', 'B': '100'}):
            with self.subTest(sources=sources), self.assertRaises(ValueError):
                F.cross_validate('income', sources)

    def test_nonfinite_or_negative_tolerance_is_rejected(self):
        for tolerance in (float('nan'), float('inf'), -1.0):
            with self.subTest(tolerance=tolerance), self.assertRaises(ValueError):
                F.cross_validate('income', {'A': '100', 'B': '100'}, tolerance_pct=tolerance)

    def test_tiny_decimal_difference_is_not_lost_in_float_conversion(self):
        self.assertFalse(F.cross_validate('income', {
            'A': '9007199254740993.00', 'B': '9007199254740993.01',
        }, tolerance_pct=0)['all_consistent'])

    def test_cli_preserves_unquoted_json_decimal_values(self):
        proc = _run(['cross-validate', '--field', 'synthetic-income',
                     '--values', '{"A":9007199254740993.00,"B":9007199254740993.01}',
                     '--tolerance', '0'])
        self.assertEqual(proc.returncode, 0)
        self.assertIn('❌', proc.stdout.decode('utf-8', 'replace'))

    def test_native_primary_source_thresholds_not_median_thresholds(self):
        warning = F.cross_validate('revenue', {'annual_report': '100', 'platform': '101.5'})
        self.assertFalse(warning['all_consistent'])
        self.assertEqual(warning['severity'], 'WARNING')
        self.assertEqual(warning['primary_value'], '100')
        self.assertEqual(warning['deviations_pct']['platform'], '1.500')
        self.assertEqual(F.cross_validate('x', {'A': '100', 'B': '105'})['severity'], 'WARNING')
        self.assertEqual(F.cross_validate('x', {'A': '100', 'B': '105.01'})['severity'], 'CONFLICT')

    def test_native_zero_reference_and_negative_reference(self):
        self.assertEqual(F.cross_validate('x', {'A': '0', 'B': '1'})['severity'], 'CONFLICT')
        self.assertEqual(F.cross_validate('x', {'A': '-100', 'B': '-101.5'})['severity'], 'WARNING')

    def test_calculator_uses_decimal_before_arithmetic(self):
        self.assertEqual(str(F.exact_calc('0.1 + 0.2')), '0.3')
        self.assertEqual(str(F.exact_calc('9007199254740993 + 1')), '9007199254740994')
        self.assertEqual(F.exact_calc('-(1.5e2 - 50) / 4'), F.Decimal('-25'))

    def test_calculator_rejects_unsupported_or_unbounded_expressions(self):
        for expr in ('2**999999999', '__import__("os")', '1/0', '1e999999', '1+' * 300 + '1', 'True'):
            with self.subTest(expr=expr[:20]):
                self.assertIsNone(F.exact_calc(expr))

    def test_valuation_cannot_mislabel_eps_over_book_as_weighted_roe(self):
        values = F.verify_valuation('10', eps='1', bvps='5')
        self.assertNotIn('ROE', values)
        self.assertEqual(values['EPS_BVPS_RATIO_PCT'], 20)

    def test_valuation_rejects_zero_price_and_nonfinite_inputs(self):
        for price, eps in (('0', '1'), ('NaN', '1'), ('10', 'Infinity')):
            with self.subTest(price=price, eps=eps), self.assertRaises(ValueError):
                F.verify_valuation(price, eps=eps)

    def test_scenario_returns_auditable_assumptions_and_exact_values(self):
        values = F.three_scenario_valuation('10', '1', '2', '0.1', '0', '-0.1', '15', '10', '8', years=1)
        self.assertEqual(values[0]['target_price'], '16.5')
        self.assertTrue(values[0]['forecast_not_observation'])
        with self.assertRaises(ValueError):
            F.three_scenario_valuation('10', '-1', '2', '.1', '0', '-.1', '15', '10', '8')


if __name__ == '__main__':
    unittest.main(verbosity=2)
