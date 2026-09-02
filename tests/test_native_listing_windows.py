"""Native short-listing rule vs missing data: no relaxation of economics."""
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import a_share_pit_quality_screen as S


def company(listed="2023-01-03", years=(2023, 2024)):
    values = {"roe_pct": "12", "revenue_cny": "1000", "operating_cost_cny": "600",
              "net_profit_total_cny": "100", "operating_cash_flow_cny": "150",
              "capital_expenditure_cash_paid_cny": "50", "ebit_cny": "100",
              "interest_expense_cny": "20"}
    facts = [{"metric": metric, "report_period": f"{year}-12-31", "revision": 1,
              "validation_status": "passed", "value_decimal": Decimal(value),
              "source_ref_id": f"fixture-{metric}-{year}"}
             for year in years for metric, value in values.items()]
    snapshots = [{"as_of_date_value": date.fromisoformat(day),
                  "total_shares_decimal": Decimal(shares), "source_ref_id": "fixture-shares"}
                 for day, shares in (("2020-04-30", "50"), (listed, "100"), ("2025-04-30", "100"))]
    return {"symbol": "600001.SH", "name": "Fixture", "facts_validated": facts,
            "listing_date_value": date.fromisoformat(listed), "annual_anchor_complete": True,
            "required_annual_year": 2024, "company_type": "industrial",
            "share_snapshots_validated": snapshots, "actions_validated": [],
            "share_action_reconciliation_validated": None,
            "security_master_validated": {"source_ref_id": "fixture-master"},
            "annual_period_anchor_validated": {"required_annual_period_at_freeze": "2024-12-31",
                                                "source_ref_id": "fixture-anchor"}}


def evaluate(record):
    return S.evaluate_company(record, freeze_at=datetime.fromisoformat("2025-05-06T15:30:00+08:00"),
                              history_policy="native_available_listing_history")


def test_two_year_listed_company_complete_history_can_pass():
    result = evaluate(company())
    assert result["status"] == "PASS_STRICT"
    assert result["checks"][0]["periods"] == ["2023", "2024"]
    assert all(result["checks"][i]["window_limited"] for i in (0, 1, 3, 4, 5, 6))
    assert result["checks"][6]["periods"][0] == "2023-01-03"


def test_old_company_missing_history_remains_unknown():
    assert evaluate(company(listed="2000-01-03"))["checks"][0]["status"] == "UNKNOWN"


def test_short_listing_missing_one_required_year_remains_unknown():
    assert evaluate(company(years=(2024,)))["checks"][0]["status"] == "UNKNOWN"


def test_six_year_company_cannot_hide_missing_first_listing_year():
    assert evaluate(company(listed="2019-01-03", years=range(2020, 2025)))["checks"][0]["status"] == "UNKNOWN"


def test_short_listing_does_not_change_the_roe_threshold():
    record = company()
    for fact in record["facts_validated"]:
        if fact["metric"] == "roe_pct":
            fact["value_decimal"] = Decimal("7")
        if fact["metric"] == "operating_cost_cny":
            fact["value_decimal"] = Decimal("800")
    assert evaluate(record)["checks"][0]["status"] == "FAIL"


def test_listing_anchor_cannot_be_a_recent_replacement_snapshot():
    record = company()
    record["share_snapshots_validated"] = record["share_snapshots_validated"][-1:]
    assert evaluate(record)["checks"][6]["status"] == "UNKNOWN"


def test_zero_available_annual_periods_does_not_pass_vacuously():
    result = evaluate(company(listed="2025-01-03", years=()))
    assert result["checks"][0]["status"] == "UNKNOWN"


def test_explicit_legacy_replay_policy_is_unchanged():
    result = S.evaluate_company(company(), freeze_at=datetime.fromisoformat("2025-05-06T15:30:00+08:00"))
    assert result["checks"][0]["status"] == "UNKNOWN"


def test_newly_collected_provider_ebit_does_not_silently_replace_declared_basis():
    values = {"ebit_cny": {2020: Decimal('10')}, "total_profit_cny": {2020: Decimal('100')},
              "interest_expense_cny": {2020: Decimal('20')}}
    declared = S._interest_check(values, {}, 'industrial', required_annual_year=2020,
                                ebit_basis='profit_plus_disclosed_interest')
    assert declared['status'] == 'PASS' and declared['value'] == '6'
    del values['total_profit_cny']
    assert S._interest_check(values, {}, 'industrial', required_annual_year=2020,
                            ebit_basis='profit_plus_disclosed_interest')['status'] == 'UNKNOWN'
