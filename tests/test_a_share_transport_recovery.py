"""Exact transport recovery tests use a fake HTTP client only."""
import io
import json
from pathlib import Path
import sys
import tempfile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import a_share_flash_host as H
import a_share_top10_research as R
import a_share_transport_recovery as T


class FakeClient:
    def __init__(self, expected: bytes):
        self.expected = expected
        self.calls = 0

    def open(self, request, timeout):
        self.calls += 1
        assert request.data == self.expected
        assert timeout == 300
        envelope = {
            "model": H.MODEL,
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            "choices": [{
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": "{}"},
            }],
        }
        return io.BytesIO(json.dumps(envelope).encode())


def test_ssl_failure_allows_one_exact_saved_request_recovery():
    (R.ROOT / "local").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=R.ROOT / "local") as temporary:
        root = Path(temporary)
        call = root / "run" / "provider" / "call-id"
        call.mkdir(parents=True)
        payload = {"model": H.MODEL, "messages": [{"role": "user", "content": "masked"}]}
        R._write_new(call / "request.json", payload)
        R._write_new(call / "attempt.json", {
            "endpoint": H.ENDPOINT,
            "model_id": H.MODEL,
            "request_hash": "frozen-request",
            "role": "risk-assessor",
        })
        R._write_new(call / "failure.1.json", {
            "error": "SSLError",
            "paused": True,
            "retry_allowed": False,
        })
        credential = root / "credentials.env"
        credential.write_text("DEEPSEEK_API_KEY=fake-only\n")
        credential.chmod(0o600)
        client = FakeClient(R.encoded(payload))

        result = T.recover(root, credential, 1, opener=client)

        assert result["new_requests"] == 1
        assert client.calls == 1
        assert (call / "response.raw").is_file()
        receipt = R.parse_response((call / "transport-recovery-receipt.json").read_bytes())
        assert receipt["source_failure_code"] == "SSLError"
        assert receipt["automatic_retry"] is False
        assert receipt["fallback"] is False
        with pytest.raises(R.ContractError, match="NO_CONFIRMED_TRANSPORT_FAILURE"):
            T.recover(root, credential, 1, opener=client)
        assert client.calls == 1
