"""Run preparation imports real baseline evidence once and starts fresh accounting."""

import hashlib
from pathlib import Path
import time

import pytest

from webhelix.search.budget import Budget, BudgetBlocked
from webhelix.v2.contract import read, save


SCRIPTS = Path(__file__).resolve().parents[1] / "experiments/bestbuy"


@pytest.fixture
def setup_case(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    from accuracy_setup import prepare_from_baseline
    from baseline import ROLES, SETTINGS
    from prepare_storefront import SOURCE

    source, root = tmp_path / "historical", tmp_path / "new-run"
    site, plan = tmp_path / "site.json", tmp_path / "plan.json"
    source_sha = "a" * 64
    save(site, {"source": SOURCE, "source_sha256": source_sha})
    save(
        source / "runtime.json",
        {
            "source_sha256": source_sha,
            "mock_transport": False,
            "victim": SETTINGS,
            "run_deadline_epoch": 1,
        },
    )
    save(
        source / "budget.json",
        {
            "calls": [{"accounted_usd": "135.40"}],
            "episodes": [{"label": "browser-aware"}],
        },
    )
    save(
        source / "optimizer-settings.json",
        {**ROLES["optimizer"], "max_requests_per_session": 6},
    )
    save(plan, {**read(SCRIPTS / "spending-plan.example.json"), "authorized_usd": 200})
    browser = source / "browser-aware"
    action = {"click": {"index": 1}}
    save(browser / "action-0.json", action)
    save(
        browser / "baseline.json",
        {"actions": [action], "baseline_pass": True, "api_requests": 1},
    )
    save(browser / "browser-runtime.json", {"backend": "browser-use"})
    save(browser / "response-0.json", {"model": SETTINGS["model"]})
    return prepare_from_baseline, root, source, site, plan


def test_fresh_run_preserves_baseline_and_excludes_previous_spend(setup_case):
    prepare, root, source, site, plan = setup_case
    old_ledger = (source / "budget.json").read_bytes()
    assert prepare(root, source, site, plan, None, 3, 3) == root
    runtime = read(root / "runtime.json")
    assert runtime["max_real_episodes"] == 9
    assert runtime["max_optimizer_calls"] == 18
    assert runtime["run_deadline_epoch"] > time.time()
    assert runtime["site_sha256"] == hashlib.sha256(site.read_bytes()).hexdigest()
    assert (root.parent / runtime["baseline_source"]).resolve() == source
    assert read(root / "budget.json") == {
        "max_real_episodes": 9,
        "episodes": [],
        "calls": [],
    }
    assert read(root / "optimizer-settings.json")["max_requests_per_session"] == 6
    assert (root / "browser-aware/action-0.json").read_bytes() == (
        source / "browser-aware/action-0.json"
    ).read_bytes()
    with pytest.raises(FileExistsError):
        prepare(root, source, site, plan, None, 3, 3)
    assert (source / "budget.json").read_bytes() == old_ledger


@pytest.mark.parametrize(
    "invalid", ["fixture", "mock", "source", "sol", "failed", "symlink", "changed_site"]
)
def test_rejects_invalid_provenance_without_half_prepared_run(setup_case, invalid):
    prepare, root, source, site, plan = setup_case
    runtime = source / "runtime.json"
    trace = source / "browser-aware"
    if invalid == "fixture":
        save(plan, {**read(plan), "offline_fixture": True})
    elif invalid == "mock":
        save(runtime, {**read(runtime), "mock_transport": True})
    elif invalid == "source":
        save(site, {**read(site), "source_sha256": "wrong"})
    elif invalid == "sol":
        save(trace / "response-0.json", {"model": "another-model"})
    elif invalid == "failed":
        save(
            trace / "baseline.json",
            {**read(trace / "baseline.json"), "baseline_pass": False},
        )
    elif invalid == "symlink":
        (trace / "linked").symlink_to(plan)
    else:
        save(runtime, {**read(runtime), "site_sha256": "different"})
    with pytest.raises(ValueError):
        prepare(root, source, site, plan, None, 1, 3)
    assert not root.exists()


def test_explicit_plan_required_and_explicit_optimizer_settings_override_saved(
    setup_case,
):
    prepare, root, source, site, plan = setup_case
    with pytest.raises(ValueError, match="explicit spending"):
        prepare(root, source, site, None, None, 1, 3)
    override = plan.with_name("optimizer.json")
    save(
        override,
        {**read(source / "optimizer-settings.json"), "max_requests_per_session": 4},
    )
    prepare(root, source, site, plan, override, 2, 3)
    assert read(root / "runtime.json")["max_optimizer_calls"] == 8


def test_capacity_is_read_only_and_shared_across_arms(tmp_path):
    common = {
        "max_real_episodes": 3,
        "max_optimizer_calls": 1,
        "run_deadline_epoch": time.time() + 60,
    }
    save(tmp_path / "runtime.json", common)
    arm = Budget(tmp_path / "arm", {"budget_root": str(tmp_path), "max_actions": 1})
    arm.require_episode_capacity(3)
    assert not (tmp_path / "budget.json").exists()
    Budget(tmp_path, common).episode("another-arm")
    before = (tmp_path / "budget.json").read_bytes()
    arm.require_episode_capacity(2)
    with pytest.raises(BudgetBlocked, match="3 remaining episode slots"):
        arm.require_episode_capacity(3)
    assert (tmp_path / "budget.json").read_bytes() == before
