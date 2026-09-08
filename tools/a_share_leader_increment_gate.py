"""Fail-closed gate for the experimental leader's explicit obligations.

Checks citation/peer structure plus labelled assertions of a frozen factor
state. It does not certify arbitrary prose or infer truth from word matches.
The existing immutable leader audit is retained as the machine-shape audit.
"""
from __future__ import annotations

import json
import re
from typing import Any

import a_share_top10_research as R
import a_share_structured_research as S


def inspect(report: dict[str, Any], request: dict[str, Any], reference: list[str]) -> dict[str, Any]:
    machine = S.inspect(report, request)
    errors = []
    if not machine["machine_valid"]:
        errors.append({"code": "BASE_REPORT_INVALID", "issues": machine.get("issues", [])})
    facts = {f["id"]: f for f in request["facts"]}
    bodies = {c["company_id"]: c for c in report.get("companies", [])}
    selected = {r["company_id"] for r in report.get("ranking", [])}
    omitted = set(reference) - selected
    obligations = []
    for rank in report.get("ranking", []):
        cid = rank["company_id"]
        body = bodies[cid]
        text = body["analysis"] + "\n" + rank["reason"]
        if cid not in reference:
            peers = sorted(peer for peer in omitted if re.search(
                r"(?<![A-Za-z0-9])" + re.escape(peer) + r"(?![A-Za-z0-9])", text))
            own_cites = sorted(fid for fid in facts if fid.startswith(cid + ".") and fid in text)
            peer_cites = sorted(fid for fid in facts if fid.split(".")[0] in peers and fid in text)
            valid = bool(peers and own_cites and peer_cites)
            obligations.append({"company_id": cid, "omitted_reference_peers": peers,
                                "own_fact_ids": own_cites, "peer_fact_ids": peer_cites, "complete": valid})
            if not valid:
                errors.append({"code": "REPLACEMENT_COMPARISON_MISSING", "company_id": cid})
        alpha = json.loads(facts[cid + ".alpha.price_volume"]["value"])
        actual = alpha["factor_confirmation"]["status"]
        # Only explicit labelled categorical assertions. General positive
        # trend language is not equated to the multi-factor confirmation.
        statements = re.findall(r"(?:量价(?:因子)?确认)\s*(?:为|是|状态为)?\s*[:：]?\s*(SUPPORT|CONFLICT|WEAK|NEUTRAL)\b", text)
        for claimed in set(statements):
            if claimed != actual:
                errors.append({"code": "FACTOR_CONFIRMATION_CONTRADICTION", "company_id": cid,
                               "claimed": claimed, "source_state": actual,
                               "fact_id": cid + ".alpha.price_volume"})
    return {"schema": "BerkshireLeaderIncrementGate.v1", "passed": not errors,
            "errors": errors, "replacement_obligations": obligations,
            "shape_passed": machine["machine_valid"],
            "unverified_free_prose": True, "manual_material_review_required": True,
            "ranking_modified": False, "fallback_used": False, "formal_purchase_enabled": False}
