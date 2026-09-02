import copy
import io
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"tools"))
from a_share_public_filings import select_original_filing, collect_recent_catalog
from a_share_top10_research import ContractError


def row(day, title="2020年年度报告摘要", sha="a"*64):
    return {"symbol":"000429.SZ", "published_date":day, "title":title, "sha256":sha}


def test_correction_only_after_its_own_publication():
    rows=[row("2021-03-26"),row("2021-04-01","2020年年度报告摘要（更新后）","b"*64)]
    assert select_original_filing(rows,"000429.SZ","20201231","20210329")["sha256"]=="a"*64
    assert select_original_filing(rows,"000429.SZ","20201231","20220110")["sha256"]=="b"*64


def test_cancelled_history_cannot_be_silently_backdated():
    with pytest.raises(ContractError,match="CANCELLATION_TIME_UNKNOWN"):
        select_original_filing([row("2021-03-26","2020年年度报告摘要（已取消）")],"000429.SZ","20201231","20210329")


def test_same_day_future_or_other_company_not_usable():
    rows=[row("2022-03-28")]
    with pytest.raises(ContractError,match="MISSING_AT_FREEZE"):
        select_original_filing(rows,"000429.SZ","20201231","20220328")
    other=copy.deepcopy(rows)
    other[0]["symbol"]="000002.SZ"
    with pytest.raises(ContractError,match="MISSING_AT_FREEZE"):
        select_original_filing(other,"000429.SZ","20201231","20220329")


def test_conflicting_originals_cannot_choose_arbitrarily():
    with pytest.raises(ContractError,match="SAME_DATE_CONFLICT"):
        select_original_filing([row("2021-03-26"),row("2021-03-26",sha="b"*64)],"000429.SZ","20201231","20220110")


def test_title_catalog_retains_truncation_and_filters_future_rows(tmp_path):
    class Fake:
        calls=0
        def open(self,request,timeout):
            self.calls+=1
            return io.BytesIO(json.dumps({"hasMore":True,"totalAnnouncement":40,"announcements":[
                {"secCode":"000429","announcementTitle":"事项公告","adjunctUrl":"finalpage/2022-01-05/100.PDF"},
                {"secCode":"000429","announcementTitle":"未来公告","adjunctUrl":"finalpage/2022-01-11/101.PDF"}]}).encode())
    client=Fake()
    result=collect_recent_catalog("000429.SZ","test",tmp_path,start_date="2021-10-12",end_date="2022-01-09",opener=client)
    assert len(result["records"])==1 and result["excluded_outside_dates"]==1
    assert result["has_more"] is True and result["complete_material_evidence"] is False
    assert result["records"][0]["body_reviewed"] is False
    collect_recent_catalog("000429.SZ","test",tmp_path,start_date="2021-10-12",end_date="2022-01-09",opener=client)
    assert client.calls==1
