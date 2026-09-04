import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import a_share_batched_team_public_outcomes as P


def test_mainboard_limit_derivation_and_volume_units_are_deterministic():
    snapshot = {"rows": [{"date": "2025-06-19", "open": "10", "high": "10.5", "low": "9.5",
        "close": "10.1", "preclose": "10.01", "volume": "123400", "amount": "1234567",
        "tradestatus": "1", "isST": "0"}]}
    daily, limits, suspensions = P._history_rows(snapshot, "600000.SH")
    assert not suspensions
    assert daily[0]["vol"] == "1234"
    assert daily[0]["adjustment"] == "raw_unadjusted"
    assert limits[0]["up_limit"] == "11.01"
    assert limits[0]["down_limit"] == "9.01"


def test_st_and_full_day_suspension_are_not_silently_treated_as_normal():
    snapshot = {"rows": [
        {"date": "2025-06-19", "open": "10", "high": "10", "low": "10", "close": "10",
         "preclose": "10", "volume": "10000", "amount": "100000", "tradestatus": "1", "isST": "1"},
        {"date": "2025-06-20", "open": "", "high": "", "low": "", "close": "",
         "preclose": "10", "volume": "", "amount": "", "tradestatus": "0", "isST": "1"},
    ]}
    daily, limits, suspensions = P._history_rows(snapshot, "600000.SH")
    assert len(daily) == len(limits) == len(suspensions) == 1
    assert limits[0]["up_limit"] == "10.50" and limits[0]["down_limit"] == "9.50"
    assert suspensions[0]["suspend_type"] == "S"


def test_baostock_cash_before_tax_maps_to_engine_gross_cash():
    snapshot = {"rows": [{"dividOperateDate": "2025-06-27", "dividRegistDate": "2025-06-26",
        "dividCashPsBeforeTax": "0.16", "dividCashPsAfterTax": "0.144", "dividStocksPs": "",
        "dividReserveToStockPs": "", "dividPayDate": "2025-06-27"}]}
    rows = P._dividend_rows([snapshot], "600988.SH")
    assert rows[0]["cash_div_tax"] == "0.16"
    assert rows[0]["cash_div"] == "0.144"
    assert rows[0]["stk_div"] == "0"


def test_baostock_stock_market_date_maps_to_share_availability_date():
    snapshot = {"rows": [{"dividOperateDate": "2022-08-24", "dividRegistDate": "2022-08-23",
        "dividCashPsBeforeTax": "0.324998", "dividCashPsAfterTax": "0.324998",
        "dividStocksPs": "0", "dividReserveToStockPs": "0.399998",
        "dividPayDate": "2022-08-24", "dividStockMarketDate": "2022-08-24"}]}
    rows = P._dividend_rows([snapshot], "002049.SZ")
    assert rows[0]["div_listdate"] == "20220824"


def test_exact_duplicate_provider_dividend_is_collapsed_and_audited():
    raw = {"dividOperateDate": "2021-06-18", "dividRegistDate": "2021-06-17",
        "dividCashPsBeforeTax": "0.12", "dividCashPsAfterTax": "0.10",
        "dividStocksPs": "0", "dividReserveToStockPs": "0",
        "dividPayDate": "2021-06-18", "dividStockMarketDate": "",
        "dividPreNoticeDate": "2021-06-10"}
    snapshot = {"rows": [raw, dict(raw)]}
    audit = []

    rows = P._dividend_rows([snapshot], "600761.SH", audit)

    assert len(rows) == 1
    assert audit == [{
        "ts_code": "600761.SH",
        "normalized_row_sha256": P.E._canonical_sha256(rows[0]),
        "provider_occurrences": 2,
        "retained_rows": 1,
    }]


def test_snapshot_creates_its_private_parent_before_immutable_write(tmp_path):
    path = tmp_path / "nested" / "raw.json"
    P._snapshot(path, {"query": {"symbol": "600000.SH"}, "rows": []})
    assert path.is_file()
    saved = json.loads(path.read_text())
    assert saved["payload_sha256"] == P.R.digest({"query": {"symbol": "600000.SH"}, "rows": []})


def test_manifest_can_cover_full_research_list_and_coalesces_repeated_symbols(monkeypatch):
    days = [
        {"day": "20220110", "funded_top5": [{"symbol": "600000.SH"}],
         "ordered_top10": [{"symbol": "600000.SH"}, {"symbol": "000001.SZ"}]},
        {"day": "20220112", "funded_top5": [{"symbol": "600000.SH"}],
         "ordered_top10": [{"symbol": "600000.SH"}, {"symbol": "000002.SZ"}]},
    ]
    monkeypatch.setattr(P.B, "validate_frozen", lambda frozen, capital: days)
    sessions = [f"202201{day:02d}" for day in range(1, 32)] + [f"202202{day:02d}" for day in range(1, 29)]
    capital = {
        "outcome_security_scope": "ordered_top10",
        "measurement_horizons_trading_days": [2],
        "maximum_exit_delay_trading_days": 1,
    }
    manifest = P.build_manifest({"release_sha256": "frozen"}, capital, sessions)
    histories = [query for query in manifest["queries"] if query["kind"] == "unadjusted_history"]
    assert manifest["security_scope"] == "ordered_top10"
    assert manifest["selected_row_count"] == 4
    assert manifest["unique_security_count"] == 3
    assert len(histories) == 3
    repeated = next(query for query in histories if query["ts_code"] == "600000.SH")
    assert repeated["start_date"] == "20220102"
    assert repeated["end_date"] == "20220116"


def test_prepare_creates_new_run_directory(tmp_path, monkeypatch):
    frozen_path, capital_path = tmp_path / "frozen.json", tmp_path / "capital.json"
    frozen_path.write_text("{}")
    capital_path.write_text("{}")
    monkeypatch.setattr(P.B, "load_neutral_calendar", lambda capital, project: ({"calendar_sessions": []}, "sha"))
    monkeypatch.setattr(P, "build_manifest", lambda frozen, capital, sessions: {"created_at": "fixed", "queries": []})
    run = tmp_path / "new" / "run"
    result = P.prepare(run, frozen_path, capital_path)
    assert result == {"created_at": "fixed", "queries": []}
    assert (run / "public-outcome-query-manifest.json").is_file()


def test_audited_action_attachment_replaces_dividends_but_never_raw_prices(monkeypatch):
    evidence = [{"ts_code": "600000.SH", "ex_date": "20250102", "raw_row_sha256": "a" * 64}]
    audited_security = {
        "dividend": [{"ts_code": "600000.SH", "cash_div_tax": "1"}],
        "query_coverage": {"dividend": {"complete_query": True, "all_provider_rows_retained": True}},
        "corporate_action_evidence": evidence,
    }
    source = {"securities": {"600000.SH": audited_security}, "lineage": {"asv3_strategy_used": False}}
    source["input_sha256"] = P.E._canonical_sha256(source)
    monkeypatch.setattr(P.E, "_read_artifact", lambda path: (source, "f" * 64))
    securities = {"600000.SH": {"daily": [{"close": "10"}], "dividend": [{"cash_div_tax": "9"}],
                                  "query_coverage": {"dividend": {}}}}
    binding = {"allowed_fields": ["dividend", "query_coverage.dividend", "corporate_action_evidence"],
               "raw_price_source_changed": False, "asv3_strategy_used": False,
               "path": "unused", "file_sha256": "f" * 64,
               "approved_complete_evidence_sha256": P.E._canonical_sha256(evidence)}
    audit = P._attach_audited_corporate_actions(
        securities, {"audited_corporate_action_evidence_source": binding})
    assert securities["600000.SH"]["daily"] == [{"close": "10"}]
    assert securities["600000.SH"]["dividend"] == audited_security["dividend"]
    assert securities["600000.SH"]["corporate_action_evidence"] == evidence
    assert audit["raw_price_source_changed"] is False


def test_source_bound_supplement_changes_only_bound_dividend_field(tmp_path, monkeypatch):
    evidence = tmp_path / "evidence.pdf"
    evidence.write_bytes(b"issuer evidence")
    provider = {"source_id": P.SOURCE_ID, "query_sha256": "a" * 64,
                "snapshot_file_sha256": "b" * 64, "snapshot_payload_sha256": "c" * 64,
                "raw_row_sha256": "d" * 64}
    row = {"ts_code": "600188.SH", "cash_div_tax": "1.6", "record_date": "20220713",
           "ex_date": "20220714", "pay_date": "20220714"}
    config = {
        "schema": "BerkshireOutcomeSourceSupplements.v1",
        "status": "APPROVED_SOURCE_BOUND_OUTCOME_ONLY",
        "allowed_operations": ["replace_incomplete_cash_dividend_with_issuer_total"],
        "raw_price_source_changed": False, "candidate_membership_changed": False,
        "asv3_strategy_used": False,
        "records": [{"record_id": "test", "operation": "replace_incomplete_cash_dividend_with_issuer_total",
                     "ts_code": "600188.SH", "ex_date": "20220714", "target_field": "cash_div_tax",
                     "expected_value": "1.6", "replacement_value": "2.00",
                     "expected_normalized_row_sha256": P.R.digest(row), "provider_source": provider,
                     "issuer_evidence": {"source_url": "https://static.cninfo.com.cn/test.pdf",
                         "path": "evidence.pdf", "file_sha256": P.R.file_hash(evidence),
                         "record_date": "20220713", "ex_date": "20220714", "pay_date": "20220714",
                         "ordinary_cash_div_tax": "1.60", "special_cash_div_tax": "0.40",
                         "total_cash_div_tax": "2.00", "differential_distribution": False}}],
    }
    config["payload_sha256"] = P.R.digest(config)
    config_path = tmp_path / "supplements.json"
    config_path.write_text(json.dumps(config))
    monkeypatch.setattr(P.R, "ROOT", tmp_path)
    capital = {"audited_outcome_source_supplements": {
        "path": "supplements.json", "file_sha256": P.R.file_hash(config_path),
        "allowed_operations": ["replace_incomplete_cash_dividend_with_issuer_total"],
        "raw_price_source_changed": False, "candidate_membership_changed": False,
        "asv3_strategy_used": False}}
    securities = {"600188.SH": {"daily": [{"close": "10"}], "dividend": [row.copy()]}}
    audit = P._apply_audited_outcome_supplements(
        securities, {("600188.SH", "20220714"): [provider]}, capital)
    assert securities["600188.SH"]["daily"] == [{"close": "10"}]
    assert securities["600188.SH"]["dividend"][0]["cash_div_tax"] == "2.00"
    assert audit["candidate_membership_changed"] is False


def test_source_bound_bonus_tax_basis_adds_only_exact_evidence_and_rejects_file_drift(
        tmp_path, monkeypatch):
    issuer, tax = tmp_path / "issuer.pdf", tmp_path / "tax.pdf"
    issuer.write_bytes(b"issuer evidence")
    tax.write_bytes(b"tax rule")
    provider = {"source_id": P.SOURCE_ID, "query_sha256": "a" * 64,
                "snapshot_file_sha256": "b" * 64, "snapshot_payload_sha256": "c" * 64,
                "raw_row_sha256": "d" * 64}
    row = {"ts_code": "600486.SH", "end_date": "20230717", "ann_date": "20230717",
           "div_proc": "实施", "stk_div": "0.300000", "stk_bo_rate": "0.300000",
           "stk_co_rate": "0", "cash_div": "1.14或1.3", "cash_div_tax": "1.3",
           "record_date": "20230714", "ex_date": "20230717", "pay_date": "20230717",
           "div_listdate": "20230717", "imp_ann_date": "20230717",
           "base_date": None, "base_share": None}
    config = {
        "schema": "BerkshireOutcomeSourceSupplements.v1",
        "status": "APPROVED_SOURCE_BOUND_OUTCOME_ONLY",
        "allowed_operations": ["attach_bonus_share_tax_basis_from_issuer"],
        "raw_price_source_changed": False, "candidate_membership_changed": False,
        "asv3_strategy_used": False,
        "records": [{
            "record_id": "test-bonus", "operation": "attach_bonus_share_tax_basis_from_issuer",
            "ts_code": "600486.SH", "ex_date": "20230717",
            "target_field": "bonus_share_taxable_value_per_share",
            "bonus_share_taxable_value_per_share": "1",
            "expected_normalized_row_sha256": P.R.digest(row),
            "raw_row_sha256": P.E._canonical_sha256(row), "provider_source": provider,
            "issuer_evidence": {
                "source_url": "https://static.cninfo.com.cn/test.pdf", "path": "issuer.pdf",
                "file_sha256": P.R.file_hash(issuer), "record_date": "20230714",
                "ex_date": "20230717", "pay_date": "20230717", "div_listdate": "20230717",
                "cash_div_tax": "1.3", "stk_div": "0.300000", "stk_bo_rate": "0.300000",
                "stk_co_rate": "0", "distribution_source": "undistributed_profit"},
            "tax_rule_evidence": {
                "source_url": "https://www.chinatax.gov.cn/test.pdf", "path": "tax.pdf",
                "file_sha256": P.R.file_hash(tax), "rule_number": "国税发〔1994〕089号",
                "taxable_income_basis": "stock_face_value", "issuer_stock_face_value_cny": "1",
                "issuer_face_value_derivation": {
                    "issuer_file_sha256": P.R.file_hash(issuer),
                    "ordinary_stock_dividend_transferred_to_share_capital_cny": "93777842",
                    "bonus_shares_issued": "93777842"}},
        }],
    }
    config["payload_sha256"] = P.R.digest(config)
    config_path = tmp_path / "supplements.json"
    config_path.write_text(json.dumps(config))
    monkeypatch.setattr(P.R, "ROOT", tmp_path)
    capital = {"audited_outcome_source_supplements": {
        "path": "supplements.json", "file_sha256": P.R.file_hash(config_path),
        "allowed_operations": ["attach_bonus_share_tax_basis_from_issuer"],
        "raw_price_source_changed": False, "candidate_membership_changed": False,
        "asv3_strategy_used": False}}
    securities = {"600486.SH": {"daily": [{"close": "10"}], "dividend": [row.copy()]}}
    audit = P._apply_audited_outcome_supplements(
        securities, {("600486.SH", "20230717"): [provider]}, capital)

    assert securities["600486.SH"]["daily"] == [{"close": "10"}]
    assert securities["600486.SH"]["dividend"] == [row]
    assert securities["600486.SH"]["corporate_action_evidence"] == [{
        "ts_code": "600486.SH", "ex_date": "20230717",
        "raw_row_sha256": P.E._canonical_sha256(row),
        "source_sha256": P.R.file_hash(issuer), "cash_div_tax": "1.3",
        "stk_div": "0.300000", "stk_bo_rate": "0.300000", "stk_co_rate": "0",
        "bonus_share_taxable_value_per_share": "1"}]
    assert audit["raw_price_source_changed"] is False

    tax.write_bytes(b"changed tax rule")
    with pytest.raises(P.R.ContractError, match="OUTCOME_SUPPLEMENT_TAX_FILE_CHANGED"):
        P._apply_audited_outcome_supplements(
            {"600486.SH": {"daily": [{"close": "10"}], "dividend": [row.copy()]}},
            {("600486.SH", "20230717"): [provider]}, capital)


@pytest.mark.parametrize(("bonus_rate", "reserve_rate", "expected_targets"), [
    ("0.100000", "0.200000", [
        "bonus_share_taxable_value_per_share", "share_premium_capital_reserve_non_taxable"]),
    ("0.000000", "0.700000", ["share_premium_capital_reserve_non_taxable"]),
])
def test_source_bound_share_action_tax_treatment_supports_mixed_and_reserve_only(
        tmp_path, monkeypatch, bonus_rate, reserve_rate, expected_targets):
    files = {
        name: tmp_path / name for name in (
            "issuer.pdf", "face.pdf", "bonus-tax.pdf", "reserve-source.pdf",
            "reserve-tax.html", "reserve-scope.html")
    }
    for name, path in files.items():
        path.write_bytes(name.encode())
    provider = {"source_id": P.SOURCE_ID, "query_sha256": "a" * 64,
                "snapshot_file_sha256": "b" * 64, "snapshot_payload_sha256": "c" * 64,
                "raw_row_sha256": "d" * 64}
    stock_rate = str(P.Decimal(bonus_rate) + P.Decimal(reserve_rate))
    row = {"ts_code": "603288.SH", "end_date": "20210517", "ann_date": "20210517",
           "div_proc": "实施", "stk_div": stock_rate, "stk_bo_rate": bonus_rate,
           "stk_co_rate": reserve_rate, "cash_div": "0.917或1.03", "cash_div_tax": "1.03",
           "record_date": "20210514", "ex_date": "20210517", "pay_date": "20210517",
           "div_listdate": "20210518", "imp_ann_date": "20210517",
           "base_date": None, "base_share": None}
    record = {
        "record_id": "test-share-action", "operation": "attach_share_action_tax_treatment_from_issuer",
        "ts_code": "603288.SH", "ex_date": "20210517", "target_fields": expected_targets,
        "expected_normalized_row_sha256": P.R.digest(row),
        "raw_row_sha256": P.E._canonical_sha256(row), "provider_source": provider,
        "issuer_evidence": {
            "source_url": "https://static.cninfo.com.cn/issuer.pdf", "path": "issuer.pdf",
            "file_sha256": P.R.file_hash(files["issuer.pdf"]), "record_date": "20210514",
            "ex_date": "20210517", "pay_date": "20210517", "div_listdate": "20210518",
            "cash_div_tax": "1.03", "stk_div": stock_rate,
            "stk_bo_rate": bonus_rate, "stk_co_rate": reserve_rate,
            "bonus_shares_issued": "100", "capital_reserve_shares_issued": "200",
        },
        "share_premium_capital_reserve_non_taxable": True,
        "capital_reserve_source_evidence": {
            "source_url": "https://static.cninfo.com.cn/reserve.pdf", "path": "reserve-source.pdf",
            "file_sha256": P.R.file_hash(files["reserve-source.pdf"]),
            "distribution_source": "capital_reserve_share_premium",
            "capital_reserve_shares_issued": "200",
        },
        "capital_reserve_tax_rule_evidence": {
            "source_url": "https://fgk.chinatax.gov.cn/reserve.html", "path": "reserve-tax.html",
            "file_sha256": P.R.file_hash(files["reserve-tax.html"]),
            "rule_number": "国税发〔1997〕198号", "tax_treatment": "not_personal_income",
            "share_premium_scope_clarification": {
                "source_url": "https://fgk.chinatax.gov.cn/scope.html", "path": "reserve-scope.html",
                "file_sha256": P.R.file_hash(files["reserve-scope.html"]),
                "rule_number": "国税函〔1998〕289号",
                "eligible_capital_reserve_source": "share_premium",
            },
        },
    }
    if P.Decimal(bonus_rate) > 0:
        record.update({
            "bonus_share_taxable_value_per_share": "1",
            "bonus_tax_rule_evidence": {
                "source_url": "https://www.chinatax.gov.cn/bonus.pdf", "path": "bonus-tax.pdf",
                "file_sha256": P.R.file_hash(files["bonus-tax.pdf"]),
                "rule_number": "国税发〔1994〕089号", "taxable_income_basis": "stock_face_value",
            },
            "issuer_face_value_evidence": {
                "source_url": "https://static.cninfo.com.cn/face.pdf", "path": "face.pdf",
                "file_sha256": P.R.file_hash(files["face.pdf"]), "stock_face_value_cny": "1",
            },
        })
    config = {
        "schema": "BerkshireOutcomeSourceSupplements.v1",
        "status": "APPROVED_SOURCE_BOUND_OUTCOME_ONLY",
        "allowed_operations": ["attach_share_action_tax_treatment_from_issuer"],
        "raw_price_source_changed": False, "candidate_membership_changed": False,
        "asv3_strategy_used": False, "records": [record],
    }
    config["payload_sha256"] = P.R.digest(config)
    config_path = tmp_path / "supplements.json"
    config_path.write_text(json.dumps(config))
    monkeypatch.setattr(P.R, "ROOT", tmp_path)
    capital = {"audited_outcome_source_supplements": {
        "path": "supplements.json", "file_sha256": P.R.file_hash(config_path),
        "allowed_operations": ["attach_share_action_tax_treatment_from_issuer"],
        "raw_price_source_changed": False, "candidate_membership_changed": False,
        "asv3_strategy_used": False}}
    securities = {"603288.SH": {"daily": [{"close": "10"}], "dividend": [row.copy()]}}
    audit = P._apply_audited_outcome_supplements(
        securities, {("603288.SH", "20210517"): [provider]}, capital)

    proof = securities["603288.SH"]["corporate_action_evidence"][0]
    assert securities["603288.SH"]["daily"] == [{"close": "10"}]
    assert securities["603288.SH"]["dividend"] == [row]
    assert proof["share_premium_capital_reserve_non_taxable"] is True
    assert ("bonus_share_taxable_value_per_share" in proof) == (P.Decimal(bonus_rate) > 0)
    assert audit["candidate_membership_changed"] is False

    files["reserve-tax.html"].write_bytes(b"changed")
    with pytest.raises(P.R.ContractError, match="OUTCOME_SUPPLEMENT_CAPITAL_RESERVE_FILE_OR_AMOUNT_CHANGED"):
        P._apply_audited_outcome_supplements(
            {"603288.SH": {"daily": [{"close": "10"}], "dividend": [row.copy()]}},
            {("603288.SH", "20210517"): [provider]}, capital)


def test_source_bound_cash_only_reference_values_do_not_change_settlement_cash(tmp_path, monkeypatch):
    issuer = tmp_path / "issuer.pdf"
    issuer.write_bytes(b"issuer evidence")
    provider = {"source_id": P.SOURCE_ID, "query_sha256": "a" * 64,
                "snapshot_file_sha256": "b" * 64, "snapshot_payload_sha256": "c" * 64,
                "raw_row_sha256": "d" * 64}
    row = {"ts_code": "603337.SH", "end_date": "20250606", "ann_date": "20250606",
           "div_proc": "实施", "stk_div": "0.000000", "stk_bo_rate": "0.000000",
           "stk_co_rate": "0", "cash_div": "0.45或0.5", "cash_div_tax": "0.5",
           "record_date": "20250605", "ex_date": "20250606", "pay_date": "20250606",
           "div_listdate": None, "imp_ann_date": "20250606", "base_date": None,
           "base_share": None}
    operation = "attach_corporate_action_reference_values_from_issuer"
    config = {
        "schema": "BerkshireOutcomeSourceSupplements.v1",
        "status": "APPROVED_SOURCE_BOUND_OUTCOME_ONLY", "allowed_operations": [operation],
        "raw_price_source_changed": False, "candidate_membership_changed": False,
        "asv3_strategy_used": False,
        "records": [{"record_id": "test-reference", "operation": operation,
                     "ts_code": "603337.SH", "ex_date": "20250606",
                     "target_fields": ["reference_cash_div_tax", "reference_stk_div"],
                     "reference_cash_div_tax": "0.4746", "reference_stk_div": "0",
                     "expected_normalized_row_sha256": P.R.digest(row),
                     "raw_row_sha256": P.E._canonical_sha256(row), "provider_source": provider,
                     "issuer_evidence": {
                         "source_url": "https://static.cninfo.com.cn/issuer.pdf", "path": "issuer.pdf",
                         "file_sha256": P.R.file_hash(issuer), "record_date": "20250605",
                         "ex_date": "20250606", "pay_date": "20250606", "div_listdate": None,
                         "cash_div_tax": "0.5", "stk_div": "0.000000",
                         "differential_distribution": True,
                         "reference_cash_div_tax": "0.4746", "reference_stk_div": "0"}}],
    }
    config["payload_sha256"] = P.R.digest(config)
    path = tmp_path / "supplements.json"
    path.write_text(json.dumps(config))
    monkeypatch.setattr(P.R, "ROOT", tmp_path)
    capital = {"audited_outcome_source_supplements": {
        "path": path.name, "file_sha256": P.R.file_hash(path), "allowed_operations": [operation],
        "raw_price_source_changed": False, "candidate_membership_changed": False,
        "asv3_strategy_used": False}}
    securities = {"603337.SH": {"daily": [{"close": "10"}], "dividend": [row.copy()]}}

    P._apply_audited_outcome_supplements(
        securities, {("603337.SH", "20250606"): [provider]}, capital)

    assert securities["603337.SH"]["dividend"] == [row]
    assert securities["603337.SH"]["corporate_action_evidence"][0]["reference_cash_div_tax"] == "0.4746"


def test_source_bound_misclassified_action_replaces_only_allowlisted_fields(tmp_path, monkeypatch):
    issuer = tmp_path / "issuer.pdf"
    issuer.write_bytes(b"issuer evidence")
    provider = {"source_id": P.SOURCE_ID, "query_sha256": "a" * 64,
                "snapshot_file_sha256": "b" * 64, "snapshot_payload_sha256": "c" * 64,
                "raw_row_sha256": "d" * 64}
    row = {"ts_code": "001323.SZ", "end_date": "20250821", "ann_date": "20250821",
           "div_proc": "实施", "stk_div": "0.000000", "stk_bo_rate": "0.000000",
           "stk_co_rate": "0", "cash_div": None, "cash_div_tax": "1",
           "record_date": "20250820", "ex_date": "20250821", "pay_date": None,
           "div_listdate": "20250821", "imp_ann_date": "20250821", "base_date": None,
           "base_share": None}
    fields = ["cash_div", "cash_div_tax", "stk_div", "stk_bo_rate",
              "stk_co_rate", "pay_date", "div_listdate"]
    before = {key: row[key] for key in fields}
    after = {"cash_div": None, "cash_div_tax": "0", "stk_div": "0.100000",
             "stk_bo_rate": "0.000000", "stk_co_rate": "0.100000", "pay_date": None,
             "div_listdate": "20250821"}
    operation = "replace_misclassified_corporate_action_from_issuer"
    config = {
        "schema": "BerkshireOutcomeSourceSupplements.v1",
        "status": "APPROVED_SOURCE_BOUND_OUTCOME_ONLY", "allowed_operations": [operation],
        "raw_price_source_changed": False, "candidate_membership_changed": False,
        "asv3_strategy_used": False,
        "records": [{"record_id": "test-replace", "operation": operation,
                     "ts_code": "001323.SZ", "ex_date": "20250821", "target_fields": fields,
                     "expected_values": before, "replacement_values": after,
                     "expected_normalized_row_sha256": P.R.digest(row), "provider_source": provider,
                     "issuer_evidence": {
                         "source_url": "https://static.cninfo.com.cn/issuer.pdf", "path": "issuer.pdf",
                         "file_sha256": P.R.file_hash(issuer), "record_date": "20250820",
                         "ex_date": "20250821", "pay_date": None, "div_listdate": "20250821",
                         "cash_div_tax": "0", "stk_div": "0.100000",
                         "stk_bo_rate": "0.000000", "stk_co_rate": "0.100000",
                         "distribution_source": "capital_reserve_share_premium",
                         "differential_distribution": True}}],
    }
    config["payload_sha256"] = P.R.digest(config)
    path = tmp_path / "supplements.json"
    path.write_text(json.dumps(config))
    monkeypatch.setattr(P.R, "ROOT", tmp_path)
    capital = {"audited_outcome_source_supplements": {
        "path": path.name, "file_sha256": P.R.file_hash(path), "allowed_operations": [operation],
        "raw_price_source_changed": False, "candidate_membership_changed": False,
        "asv3_strategy_used": False}}
    securities = {"001323.SZ": {"daily": [{"close": "10"}], "dividend": [row.copy()]}}

    P._apply_audited_outcome_supplements(
        securities, {("001323.SZ", "20250821"): [provider]}, capital)

    assert securities["001323.SZ"]["daily"] == [{"close": "10"}]
    assert all(securities["001323.SZ"]["dividend"][0][key] == value for key, value in after.items())
    assert securities["001323.SZ"]["dividend"][0]["record_date"] == "20250820"
