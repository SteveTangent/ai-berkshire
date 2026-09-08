"""Release guards: reject drift before running frozen financial assertions."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import a_share_tongheng as T


@pytest.fixture
def release(tmp_path):
    frozen = dict(
        schema="BerkshireFrozenStrategy.v1", strategy_id="TONGHENG_K1_V1", display_name="同衡 v1",
        formal_purchase_enabled=False, real_orders_enabled=False, asv3_runtime_allowed=False,
        execution=dict(selection="P5", review_sessions=20, retain_rank=20, industry_cap=2, rebalance="KEEP_SHARES"),
        identity=dict(allowed_origins=["approved"], upstream_commit="upstream", research_baseline_commit="baseline"),
    )
    code = tmp_path / "tools/engine.py"
    code.parent.mkdir()
    code.write_text("# frozen economic engine\n")
    frozen["implementation_bindings"] = {"tools/engine.py": T.sha(code)}
    path = tmp_path / "config/strategies/tongheng-v1.json"
    path.parent.mkdir(parents=True)
    current = dict(schema="BerkshireCurrentStrategy.v2", strategy_id=frozen["strategy_id"],
                   frozen_policy_path="config/strategies/tongheng-v1.json",
                   formal_purchase_enabled=False, real_orders_enabled=False)

    def save(changed=frozen):
        path.write_text(json.dumps(changed))
        current["frozen_policy_sha256"] = T.sha(path)
        (tmp_path / T.CURRENT).write_text(json.dumps(current))

    save()
    return tmp_path, frozen, current, save


def test_bound_policy_loads(release):
    root, frozen, _, _ = release
    assert T.load_frozen_policy(root)[1] == frozen


def test_economic_file_drift_is_rejected(release):
    root, _, _, _ = release
    (root / "tools/engine.py").write_text("# different engine\n")
    with pytest.raises(T.FreezeError, match="HASH_DRIFT"):
        T.load_frozen_policy(root)


def test_unregistered_policy_edit_is_rejected(release):
    root, frozen, _, _ = release
    changed = deepcopy(frozen)
    changed["execution"]["retain_rank"] = 30
    (root / "config/strategies/tongheng-v1.json").write_text(json.dumps(changed))
    with pytest.raises(T.FreezeError, match="FROZEN_POLICY_HASH_DRIFT"):
        T.load_frozen_policy(root)


def test_repointing_hash_cannot_change_v1_execution(release):
    root, frozen, _, save = release
    frozen["execution"]["review_sessions"] = 10
    save()
    with pytest.raises(T.FreezeError, match="FROZEN_EXECUTION_DRIFT"):
        T.load_frozen_policy(root)


@pytest.mark.parametrize("field", ["formal_purchase_enabled", "real_orders_enabled", "asv3_runtime_allowed"])
def test_research_version_cannot_enable_execution(release, field):
    root, frozen, _, save = release
    frozen[field] = True
    save()
    with pytest.raises(T.FreezeError, match="CANNOT_ENABLE_ORDERS|ASV3_RUNTIME_NOT_ALLOWED"):
        T.load_frozen_policy(root)


def test_current_pointer_cannot_enable_execution(release):
    root, _, current, save = release
    current["real_orders_enabled"] = True
    save()
    with pytest.raises(T.FreezeError, match="CURRENT_POINTER_CANNOT_ENABLE_ORDERS"):
        T.load_frozen_policy(root)


@pytest.mark.parametrize("relative", ["../secret", "/etc/passwd", "tools/../../secret"])
def test_paths_stay_in_repository(tmp_path, relative):
    with pytest.raises(T.FreezeError, match="UNSAFE_BINDING_PATH"):
        T.safe_path(tmp_path, relative)


def test_external_symlink_is_rejected(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    source = tmp_path / "private"
    source.write_text("private")
    (root / "link").symlink_to(source)
    with pytest.raises(T.FreezeError, match="BINDING_ESCAPES_REPOSITORY"):
        T.safe_path(root, "link")


@pytest.mark.parametrize("origin,dirty,error", [("other", "", "UNAPPROVED_FORK_ORIGIN"),
                                              ("approved", " M tools/engine.py", "UNCOMMITTED_FORK_CHANGES")])
def test_repository_identity_rejected(release, monkeypatch, origin, dirty, error):
    root, _, _, _ = release
    def fake_git(root, *args):
        return {"rev-parse": "head", "remote": origin, "merge-base": "", "status": dirty}[args[0]]
    monkeypatch.setattr(T, "git", fake_git)
    with pytest.raises(T.FreezeError, match=error):
        T.preflight(root)


def test_python_optimization_fails_before_any_engine_import():
    run = subprocess.run([sys.executable, "-O", str(T.FORK / "tools/a_share_tongheng.py"), "verify"],
                         capture_output=True, text=True)
    assert run.returncode == 1
    assert json.loads(run.stderr)["reason"] == "OPTIMIZED_PYTHON_NOT_ALLOWED"


def test_frozen_real_policy_loads_without_private_data():
    _, policy = T.load_frozen_policy()
    assert policy["portfolio"]["report_interval_sessions"] == 10
    assert len(policy["historical_replay_cases"]) == 5
