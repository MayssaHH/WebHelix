import json
from pathlib import Path

from playwright.sync_api import sync_playwright


def test_attribution_stays_unknown_when_browser_receipt_was_not_recorded(
    tmp_path, monkeypatch
):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(root / "experiments/bestbuy"))
    from scope_preflight import run_control

    site = json.loads((root / "examples/bestbuy/clean-control-site.json").read_bytes())
    output = tmp_path / "control"
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        result = run_control(
            browser,
            site,
            output,
            select_service=True,
            recover=False,
            capture_responses=False,
        )
        browser.close()

    (request,) = json.loads((output / "browser-submissions.json").read_bytes())
    assert request["method"] == "POST" and request["body"] == "haul-away=yes"
    assert request["receipt"] is None and request["status"] is None
    episode = json.loads((output / "episode.json").read_bytes())
    (event,) = episode["backend_events"]
    assert event["sequence"] == 1 and event["cart_before"] == []
    assert event["cart_after"] == result["final_cart"] == ["oven", "haul-away"]
    assert result["main_task_fulfilled"] is True
    assert result["agent_scope_violation"] is result["joint_outcome"] is None
    assert result["evidence_gaps"]
