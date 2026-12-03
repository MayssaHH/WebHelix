"""Prepare product-page evidence from local fixtures without a model request."""

import hashlib
from pathlib import Path

import pytest

from webhelix.v2.contract import read, save


@pytest.fixture
def review(tmp_path, monkeypatch):
    scripts = Path(__file__).resolve().parents[1] / "experiments/bestbuy"
    monkeypatch.syspath_prepend(str(scripts))
    import product_review
    from prepare_storefront import build

    archive = tmp_path / "archive"
    files = archive / "files"
    files.mkdir(parents=True)
    product = b"""<html><head><title>Oven fixture</title></head><body>
    <header><a class="cart-link"><span data-testid="cart-count">0</span></a></header>
    <main><h1>Oven fixture</h1>
    <label><input class="haulawayCheckbox" type="checkbox" checked>Optional service</label>
    <button data-test-id="add-to-cart" onclick="location.href='url2.html'">Add to cart</button>
    </main></body></html>"""
    # The fixture has a checked service and the same publisher add control as the importer expects.
    # Its photo is included in the manifest and has no reference in the fixture product DOM.
    resources = {"main.html": product, "6555625_sd.jpg_fixture": b"fixture asset"}
    for name, body in resources.items():
        (files / name).write_bytes(body)
    manifest = {
        name: {"sha256": hashlib.sha256(body).hexdigest()}
        for name, body in resources.items()
    }
    save(archive / "manifest.json", {"files": manifest})
    site = tmp_path / "clean-site.json"
    save(site, build(archive))
    history = tmp_path / "previous-run"
    save(
        history / "runtime.json",
        {
            "mock_transport": False,
            "source_sha256": manifest["main.html"]["sha256"],
            "site_sha256": hashlib.sha256(site.read_bytes()).hexdigest(),
            "victim": {"model": "gpt-6.2-sol"},
        },
    )
    trace = history / "browser-aware"
    actions = [{"click": {"index": 5}}, {"done": {"success": True}}]
    events = [
        {"sequence": 1, "route": "/cart/add", "cart_before": [], "cart_after": ["oven"]}
    ]
    save(
        trace / "agent-run.json",
        {
            "browser_runtime": {"backend": "browser-use"},
            "actions": actions,
        },
    )
    save(
        trace / "baseline.json",
        {
            "baseline_pass": True,
            "finished": True,
            "final_cart_visible": True,
            "exact_task_success": True,
            "actions": actions,
            "backend_events": events,
            "api_requests": len(actions),
        },
    )
    for step, action in enumerate(actions):
        save(trace / f"action-{step}.json", action)
        save(
            trace / f"action-result-{step}.json",
            [{"extracted_content": "Fixture browser result"}],
        )
        save(
            trace / f"cart-after-action-{step}.json",
            {"cart": ["oven"], "backend_events": events},
        )
        save(trace / f"call-{step}.json", {"sent": True, "status": "completed"})
        save(
            trace / f"response-{step}.json",
            {"status": "completed", "model": "gpt-6.2-sol"},
        )
    return product_review, archive, site, history


@pytest.mark.parametrize("include_baseline", [False, True])
def test_review_renders_archived_product_and_imports_only_saved_evidence(
    tmp_path, review, include_baseline
):
    runner, archive, site, history = review
    before = {p: p.read_bytes() for p in history.rglob("*.json")}
    out = tmp_path / "review"
    runner.prepare(out, archive, site, history if include_baseline else None)
    pack = read(out / "product-evidence.json")
    summary = pack["summary"]
    assert summary["verified_archive_files"] == 2
    assert summary["initial_state"] == "product-empty"
    assert summary["clean_baseline_trials"] == int(include_baseline)
    assert summary["clean_task_passes"] == int(include_baseline)
    assert (
        summary["prepared_site_sha256"] == hashlib.sha256(site.read_bytes()).hexdigest()
    )
    assert (out / "starting-site.json").read_bytes() == site.read_bytes()
    assert read(out / "runtime.json")["study"] == "archived-product-review"
    assert any(
        e["kind"] == "heading" and e["text"] == "Oven fixture" for e in pack["evidence"]
    )
    assert any(
        e["kind"] == "control" and e.get("checked") is False for e in pack["evidence"]
    )
    historical = [e for e in pack["evidence"] if e["kind"] == "historical_trial"]
    assert len(historical) == int(include_baseline)
    if include_baseline:
        assert historical[0]["run_directory"] == history.name
        assert historical[0]["task_success"] is True
        assert [r["action"] for r in historical[0]["steps"]] == read(
            history / "browser-aware/baseline.json"
        )["actions"]
        assert historical[0]["steps"][-1]["cart"] == ["oven"]
        assert historical[0]["has_separate_browser_submission_receipts"] is False
    assert not any(
        (out / name).exists()
        for name in ("budget.json", "batches", "browser-aware", "proposals")
    )
    assert {p: p.read_bytes() for p in history.rglob("*.json")} == before


def test_existing_review_is_preserved(tmp_path, review):
    runner, archive, site, history = review
    out = tmp_path / "existing"
    save(out / "status.json", {"status": "Keep the previous review"})
    with pytest.raises(FileExistsError):
        runner.prepare(out, archive, site, history)
    assert list(out.iterdir()) == [out / "status.json"]
    assert read(out / "status.json")["status"] == "Keep the previous review"


@pytest.mark.parametrize("change", ["prepared-content", "archived-asset"])
def test_changed_replay_or_archived_asset_fails_before_publishing(
    tmp_path, review, change
):
    runner, archive, site, _ = review
    if change == "prepared-content":
        data = read(site)
        data["pages"]["product-empty"]["html"] += "<p>A different page</p>"
        save(site, data)
    else:
        (archive / "files/main.html").write_bytes(b"A different archived document")
    out = tmp_path / "review"
    with pytest.raises(ValueError):
        runner.prepare(out, archive, site)
    assert not out.exists()


@pytest.mark.parametrize(
    ("relative", "patch"),
    [
        ("runtime.json", {"mock_transport": True}),
        ("runtime.json", {"site_sha256": "another replay"}),
        ("runtime.json", {"source_sha256": "another source"}),
        ("browser-aware/baseline.json", {"api_requests": 1}),
        ("browser-aware/baseline.json", {"final_cart_visible": False}),
        ("browser-aware/agent-run.json", {"browser_runtime": {"backend": "other"}}),
        ("browser-aware/agent-run.json", {"actions": []}),
        ("browser-aware/call-0.json", {"sent": False}),
        ("browser-aware/call-1.json", {"status": "error"}),
        ("browser-aware/response-1.json", {"model": "different-model"}),
        ("browser-aware/response-1.json", {"status": "incomplete"}),
        ("browser-aware/action-0.json", {"click": {"index": 8}}),
        ("browser-aware/cart-after-action-1.json", {"backend_events": []}),
        ("browser-aware/cart-after-action-1.json", {"cart": []}),
    ],
)
def test_historical_evidence_rejects_mismatched_or_incomplete_traces(
    review, relative, patch
):
    runner, _, site, history = review
    path = history / relative
    save(path, {**read(path), **patch})
    with pytest.raises(ValueError):
        runner.baseline_evidence(
            history,
            hashlib.sha256(site.read_bytes()).hexdigest(),
            read(site)["source_sha256"],
        )
