#!/usr/bin/env python3
"""Recover exact saved requests after a confirmed transport failure.

This is not a general retry loop. It accepts only a preserved transport-layer
failure with no complete response bytes, sends the identical saved JSON once,
and keeps both the original failure and recovery receipt.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import time
import urllib.request

import a_share_flash_host as H
import a_share_top10_research as R
from a_share_research_data import NoRedirect, load_credentials

SCHEMA = "BerkshireExactTransportRecovery.v1"
RECOVERABLE_ERRORS = {
    "URLError": "sandbox/network connection failed before a complete provider response was saved",
    "IncompleteRead": "provider HTTP connection ended before the declared response body was complete",
    "SSLError": (
        "TLS transport failed before a complete provider response was saved; "
        "provider-side processing or billing cannot be ruled out"
    ),
}


def recover(root: Path, credential_file: Path, maximum: int, *, opener=None) -> dict:
    root = root.resolve()
    R.require(root.is_relative_to(R.ROOT / "local") and 1 <= maximum <= 2,
              "TRANSPORT_RECOVERY_SCOPE")
    candidates = []
    for attempt_path in sorted(root.glob("**/provider/*/attempt.json")):
        directory = attempt_path.parent
        if (directory / "response.raw").exists() or (directory / "transport-recovery-attempt.json").exists():
            continue
        failures = sorted(directory.glob("failure.*.json"))
        if len(failures) != 1:
            continue
        failure = R.parse_response(failures[0].read_bytes())
        if failure.get("error") not in RECOVERABLE_ERRORS:
            continue
        candidates.append((attempt_path, failures[0], failure["error"]))
    selected = candidates[:maximum]
    R.require(bool(selected), "NO_CONFIRMED_TRANSPORT_FAILURE")
    token = load_credentials(credential_file, ("DEEPSEEK_API_KEY",))["DEEPSEEK_API_KEY"]
    R.require(bool(token), "MODEL_CREDENTIAL_MISSING")
    client = opener or urllib.request.build_opener(NoRedirect())
    recovered = []
    for attempt_path, failure_path, failure_code in selected:
        directory = attempt_path.parent
        attempt = R.parse_response(attempt_path.read_bytes())
        payload_path = directory / "request.json"
        payload = R.parse_response(payload_path.read_bytes())
        R.require(attempt.get("endpoint") == H.ENDPOINT and attempt.get("model_id") == H.MODEL
                  and payload.get("model") == H.MODEL, "TRANSPORT_RECOVERY_IDENTITY")
        record = {
            "schema": SCHEMA,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "diagnosis": RECOVERABLE_ERRORS[failure_code],
            "source_failure_code": failure_code,
            "source_attempt_sha256": R.file_hash(attempt_path),
            "source_failure_sha256": R.file_hash(failure_path),
            "request_file_sha256": R.file_hash(payload_path),
            "request_hash": attempt["request_hash"],
            "model_id": H.MODEL,
            "maximum_new_requests": 1,
            "automatic_retry": False,
            "fallback": False,
        }
        R._write_new(directory / "transport-recovery-attempt.json", record)
        request = urllib.request.Request(
            H.ENDPOINT, data=R.encoded(payload),
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + token},
            method="POST",
        )
        try:
            with client.open(request, timeout=300) as response:
                raw = response.read(4 * 1024 * 1024 + 1)
            R.require(len(raw) <= 4 * 1024 * 1024, "PROVIDER_RESPONSE_TOO_LARGE")
            envelope = R.parse_response(raw)
            R.require(envelope.get("model") == H.MODEL, "PROVIDER_MODEL_ID_MISMATCH")
            choices = envelope.get("choices")
            R.require(isinstance(choices, list) and len(choices) == 1,
                      "PROVIDER_CHOICES_INVALID")
            R._write_new(directory / "response.raw", raw)
            receipt = {**record, "status": "RESPONSE_SAVED", "response_sha256": R.file_hash(directory / "response.raw"),
                       "finish_reason": choices[0].get("finish_reason"), "recovered_at": datetime.now(timezone.utc).isoformat()}
            R._write_new(directory / "transport-recovery-receipt.json", receipt)
            recovered.append({"run_dir": str(directory.parent.parent.relative_to(R.ROOT)),
                              "role": attempt["role"], "request_hash": attempt["request_hash"]})
        except Exception as exc:
            code = str(exc) if isinstance(exc, R.ContractError) else type(exc).__name__
            R._write_new(directory / f"transport-recovery-failure.{time.time_ns()}.json",
                         {**record, "status": "PAUSED", "error": code})
            raise R.ContractError(code) from None
    return {"recovered": recovered, "new_requests": len(recovered),
            "remaining_confirmed_failures": len(candidates) - len(selected)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--credential-file", required=True, type=Path)
    parser.add_argument("--maximum", type=int, default=2)
    args = parser.parse_args()
    try:
        print(json.dumps(recover(args.root, args.credential_file, args.maximum), ensure_ascii=False))
        return 0
    except (R.ContractError, OSError) as exc:
        print(json.dumps({"status": "PAUSED", "error": str(exc) if isinstance(exc, R.ContractError)
                          else type(exc).__name__}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
