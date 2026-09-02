import io
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import a_share_research_data as D
import pytest


def record(value, pub="20210401", *, field="n_income", report_type="1"):
    return {"row_id": str(value)+pub, "retrieved_at": "2026-08-31T02:00:00+00:00",
            "source_hash": "a"*64,
            "payload": {"end_date": "20201231", "ann_date": pub, "f_ann_date": pub,
                        "report_type": report_type, field: value}}


def test_future_revision_excluded_and_real_collection_time_preserved():
    selected = D.selected_financial([record(100), record(200, "20220401")], "20220110")
    value = selected["periods"]["20201231"]["n_income"]
    assert value["value"] == "100"
    assert value["observed_at"].startswith("2026")
    assert selected["excluded"]["future_disclosure"] == 1


def test_same_disclosure_conflicting_values_not_silently_averaged():
    selected = D.selected_financial([record(100), record(200)], "20220110")
    assert "n_income" not in selected["periods"]["20201231"]
    assert selected["conflicts"][0]["field"] == "n_income"


def test_equal_numeric_serializations_do_not_create_a_data_gap():
    selected = D.selected_financial([record(100), record(100.0)], "20220110")
    assert selected["periods"]["20201231"]["n_income"]["value"] in ("100", "100.0")
    assert not selected["conflicts"]


def test_native_mapping_preserves_weighted_roe_not_a_different_roe_formula():
    assert D.METRICS["roe_pct"][:2] == ("fina_indicator", "roe_waa")


def test_explicit_new_null_never_uses_older_value():
    selected = D.selected_financial([record(100), record(None, "20210901")], "20220110")
    assert "n_income" not in selected["periods"]["20201231"]


def test_same_day_date_only_disclosure_not_available_at_close():
    assert not D.selected_financial([record(100, "20220110")], "20220110")["periods"]


class Response(io.BytesIO):
    pass


class Client:
    def __init__(self, code=0):
        self.calls = 0
        self.code = code

    def open(self, request, timeout):
        self.calls += 1
        return Response(json.dumps({"code": self.code, "data": {
            "fields": ["ts_code", "close", "trade_date"],
            "items": [["000333.SZ", 10, "20220110"]]}}).encode())


def task():
    return {"api_name": "daily", "params": {"ts_code": "000333.SZ"},
            "fields": ["ts_code", "close", "trade_date"]}


CREDS = {"ASV3_OFFICIAL_TUSHARE_TOKEN": "SYNTHETIC_SECRET",
         "ASV3_OFFICIAL_TUSHARE_API_URL": "https://tuaremax.top"}


def test_real_source_checkpoint_no_retry_and_no_secret_saved(tmp_path):
    client = Client()
    first = D.collect_task(task(), tmp_path, CREDS, opener=client)
    again = D.collect_task(task(), tmp_path, CREDS, opener=client)
    assert first == again and client.calls == 1
    assert first["source_class"] == "user_attested_official_mirror"
    assert D.read_rows([tmp_path / "source.sqlite"], "daily", "000333.SZ")[0]["payload"]["close"] == 10
    assert all(b"SYNTHETIC_SECRET" not in p.read_bytes() for p in tmp_path.rglob("*.json"))


def test_failed_task_never_automatically_resent(tmp_path):
    client = Client(code=100)
    with pytest.raises(D.ContractError, match="PROVIDER_RESPONSE_ERROR"):
        D.collect_task(task(), tmp_path, CREDS, opener=client)
    with pytest.raises(D.ContractError, match="PRIOR_FAILED_TASK"):
        D.collect_task(task(), tmp_path, CREDS, opener=client)
    assert client.calls == 1
    assert len(list(tmp_path.rglob("response.raw"))) == 1


def test_different_source_symbol_stops_batch(tmp_path):
    t = task()
    t["params"]["ts_code"] = "000002.SZ"
    with pytest.raises(D.ContractError, match="SOURCE_SYMBOL_MISMATCH"):
        D.collect_task(t, tmp_path, CREDS, opener=Client())


@pytest.mark.parametrize("api,fields,items", [
    ("stk_limit", ["ts_code","trade_date","pre_close","up_limit","down_limit"],
     [["000333.SZ","20220111",10.0,11.0,9.0]]),
    ("suspend_d", ["ts_code","trade_date","suspend_timing","suspend_type"], []),
])
def test_outcome_queries_preserve_records_and_empty_query_receipts(tmp_path, api, fields, items):
    class OutcomeClient:
        calls = 0

        def open(self, request, timeout):
            self.calls += 1
            return Response(json.dumps({"code":0,"data":{"fields":fields,"items":items}}).encode())

    client = OutcomeClient()
    query = {"api_name":api,"params":{"ts_code":"000333.SZ","start_date":"20211228","end_date":"20220817"},"fields":fields}
    receipt = D.collect_task(query, tmp_path, CREDS, opener=client)
    assert receipt["row_count"] == len(items) and receipt["status"] == "COLLECTED"
    assert D.collect_task(query, tmp_path, CREDS, opener=client) == receipt
    assert client.calls == 1
    response = json.loads(next(tmp_path.glob("*/response.raw")).read_bytes())
    assert response["data"] == {"fields":fields,"items":items}
