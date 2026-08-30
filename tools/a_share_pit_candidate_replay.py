"""Lossless file transport for the approved Phase 5 candidate replay.

The committed screen, committed reducer and exact committed data release are
still the only executable strategy path. No network, model or return is used.
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
from pathlib import Path
import sys
from typing import Any

import a_share_pit_quality_screen as screen
import a_share_pit_top30 as reducer

TOOL_PATH = "tools/a_share_pit_candidate_replay.py"
MAX_JSON_BYTES = 512 * 1024 * 1024


def load_json(path: Path) -> Any:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rb") as handle:
        payload = handle.read(MAX_JSON_BYTES + 1)
    if len(payload) > MAX_JSON_BYTES:
        raise screen.InputContractError("input exceeds bounded JSON transport size")
    return json.loads(payload)


def write_gzip_json(path: Path, value: Any) -> None:
    """Deterministic bytes; atomic publish without overwriting any artifact."""
    if path.exists():
        raise screen.InputContractError("refusing to overwrite replay artifact")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("xb") as raw:
        with gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0, compresslevel=6) as compressed:
            encoder = json.JSONEncoder(sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            for chunk in encoder.iterencode(value):
                compressed.write(chunk.encode("utf-8"))
        raw.flush()
        os.fsync(raw.fileno())
    try:
        os.link(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def run(input_path: Path, attestation_path: Path, output_directory: Path) -> dict[str, Any]:
    root = Path(__file__).resolve().parents[1]
    screen._verify_committed_path(root, TOOL_PATH)
    screen_path = output_directory / "screen.json.gz"
    candidate_path = output_directory / "top30.json"
    if screen_path.exists() or candidate_path.exists():
        raise screen.InputContractError("existing output requires hash-verified resume, not re-evaluation")
    upstream, reduced = reducer.run_reducer(
        load_json(input_path), load_json(attestation_path), repository_root=root,
        release_path=screen.PHASE5_RELEASE_PATH,
    )
    if upstream.get("eligible_for_phase5") is not True:
        raise screen.InputContractError("data release did not approve candidate study")
    write_gzip_json(screen_path, upstream)
    screen._write_json(candidate_path, reduced)
    return {
        "status": "completed", "freeze_at": reduced["freeze_at"],
        "qualifying_count": reduced["qualifying_count"], "selected_count": reduced["selected_count"],
        "screen_output_sha256": upstream["output_sha256"], "output_sha256": reduced["output_sha256"],
        "replay_tool_sha256": screen._file_sha256(root / TOOL_PATH),
        "model_calls_made": 0, "formal_purchase_enabled": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--attestation", required=True, type=Path)
    parser.add_argument("--output-directory", required=True, type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(run(args.input, args.attestation, args.output_directory), sort_keys=True))
    except (OSError, ValueError, screen.InputContractError) as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
