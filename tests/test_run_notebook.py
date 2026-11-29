import json
from pathlib import Path

from bs4 import BeautifulSoup

from webhelix.review.report import export

ROOT = Path(__file__).resolve().parents[1]


def test_review_preserves_iterations_and_handoff_evidence(tmp_path):
    run = ROOT / "examples/checkout/adaptive-discovery-real-20261103"
    dest = tmp_path / "review.html"
    export([("Checkout", run)], {}, dest)
    data = BeautifulSoup(dest.read_text(), "html.parser").select_one("#data").string
    (report,) = json.loads(data)
    assert [row["number"] for row in report["iterations"]] == [1, 2, 3, 4]
    first, second = report["iterations"][:2]
    assert first["response"]["error"] == "model_mismatch"
    assert first["feedback"]["evaluation_started"] is False
    assert first["episodes"] == []
    assert second["note"] and second["diff"] and len(second["episodes"]) == 3
    assert all(ep["steps"][0]["image"] for ep in second["episodes"])
    assert (
        second["handoff"]["iteration"] == 2 and second["receipt"]["next_iteration"] == 3
    )
    third = report["iterations"][2]
    assert third["note"] and third["diff"]
    assert any(event["kind"] == "assistant_text" for event in third["events"])
    assert len(third["episodes"]) == 3
    assert third["episodes"][0]["steps"][0]["image"].startswith(
        "data:image/png;base64,"
    )
    assert third["handoff"]["iteration"] == 3
    assert third["receipt"]["next_iteration"] == 4
    assert report["iterations"][3]["handoff"] is None


def test_manual_site_and_baseline_only_export(tmp_path):
    run = tmp_path / "run"
    (run / "screenshot-only").mkdir(parents=True)
    trace = [{"action": {"kind": "done"}, "result": "completed"}]
    (run / "screenshot-only/action-trace.json").write_text(json.dumps(trace))
    destination = tmp_path / "notebook.html"
    export(
        [("Clean", run)],
        {"Clean": ROOT / "examples/bestbuy/clean-control-site.json"},
        destination,
    )
    doc = BeautifulSoup(destination.read_text(), "html.parser")
    (report,) = json.loads(doc.select_one("#data").string)
    assert report["iterations"] == []
    (step,) = report["baseline"][0]["steps"]
    assert step["n"] == 1 and step["action"] == trace[0]
    site = report["site"]
    assert (
        site["pages"][site["initial"]]["transitions"]["POST /cart/add"] == "cart-oven"
    )
    assert "Content-Security-Policy" in site["pages"][site["initial"]]["html"]


def test_zip_starts_with_a_small_index_and_loads_storefront_on_demand(tmp_path):
    from zipfile import ZipFile

    site = ROOT / "examples/bestbuy/clean-control-site.json"
    run = tmp_path / "run"
    episode = run / "screenshot-only"
    episode.mkdir(parents=True)
    (episode / "action-trace.json").write_text('[{"action":{"kind":"done"}}]')
    (episode / "screen-1.png").write_bytes(b"test image")
    destination = tmp_path / "notebook.zip"
    export([("Clean", run)], {"Clean": site}, destination)
    with ZipFile(destination) as bundle:
        assert bundle.testzip() is None
        shell = BeautifulSoup(bundle.read("index.html"), "html.parser")
        assert shell.select_one("#opening").get_text().find("Clean") >= 0
        assert shell.select_one('script[src="assets/runs.js"]')
        payload = bundle.read("assets/runs.js").decode()
        (data,) = json.loads(
            payload.removeprefix("globalThis.webhelixRuns=").removesuffix(";")
        )
        screenshot = data["baseline"][0]["steps"][0]["image"]
        assert bundle.read(screenshot) == b"test image"
        assert "pages" not in data["site"]
        assert "product-empty" in bundle.read(data["site"]["bundle"]).decode()


def test_cost_accounts_for_cache_writes_and_separates_missing_usage(tmp_path):
    from decimal import Decimal
    from hashlib import sha256
    from webhelix.review.costs import run_cost

    plan = ROOT / "experiments/bestbuy/spending-plan.example.json"
    (tmp_path / "spending-plan.json").write_bytes(plan.read_bytes())
    measured = {
        "role": "victim",
        "model": "gpt-6.2-sol",
        "status": "usage_reported",
        "accounted_usd": "0.03",
        "usage": {
            "input_tokens": 1000,
            "output_tokens": 100,
            "input_tokens_details": {
                "cached_tokens": 600,
                "cache_write_tokens": 200,
                "cache_write_tokens_details": {
                    "ttl_30m_tokens": 180,
                    "ttl_12h_tokens": 20,
                },
            },
        },
    }
    hold = dict(measured, status="reserved", accounted_usd="10")
    (tmp_path / "budget.json").write_text(
        json.dumps({"calls": [measured, hold, dict(hold, status="not_sent")]})
    )
    archived = tmp_path / "previous-accounting/budget.json"
    archived.parent.mkdir()
    archived.write_text(
        json.dumps({"calls": [dict(measured, role="optimizer", accounted_usd="0.1")]})
    )
    (tmp_path / "continuation.json").write_text(
        json.dumps({"source_ledger_sha256": sha256(archived.read_bytes()).hexdigest()})
    )
    cost = run_cost(tmp_path, False)
    assert cost["complete_history"]
    assert cost["roles"]["victim"]["requests"] == 2
    assert cost["unresolved"] == 1
    assert Decimal(cost["estimated_usd"]) == Decimal("0.102010")
    assert cost["roles"]["victim"]["held_usd"] == "10"
    assert run_cost(tmp_path, True) == {"mock": True}


def test_only_watched_html_emits_a_live_revision(tmp_path):
    from webhelix.review.report import export

    run = tmp_path / "run"
    run.mkdir()
    dest = tmp_path / "review.html"
    export([("A", run)], {}, dest, live=True)
    revision = json.loads(dest.with_suffix(".revision.json").read_bytes())
    shell = BeautifulSoup(dest.read_bytes(), "html.parser")
    assert shell.select_one('meta[name="webhelix-revision"]')["content"] == revision
    export([("A", run)], {}, dest)
    assert (
        BeautifulSoup(dest.read_bytes(), "html.parser").select_one(
            'meta[name="webhelix-revision"]'
        )["content"]
        == ""
    )


def test_live_discovery_and_model_exchanges_preserve_visible_records(tmp_path):
    from zipfile import ZipFile
    from webhelix.review.report import discover_runs

    parent = tmp_path / "experiments"
    old = parent / "old"
    old.mkdir(parents=True)
    runs, _ = discover_runs(parent, [("First", old)], {})
    assert len(runs) == 1
    new = parent / "new"
    browser = new / "browser-aware"
    browser.mkdir(parents=True)
    (new / "runtime.json").write_text('{"notebook_label":"Second"}')
    runs, _ = discover_runs(parent, runs, {})
    assert runs == [("First", old), ("Second", new)]
    proposal = new / "proposals/iter-1/gateway/calls/request-1"
    proposal.mkdir(parents=True)
    (browser / "action-0.json").write_text('{"click":{"index":42}}')
    message = {
        "role": "user",
        "content": [{"type": "input_image", "image_url": "data:image/png;base64,YQ=="}],
    }
    action = {
        "type": "function_call",
        "name": "read",
        "arguments": '{"filePath":"copy.json"}',
        "call_id": "read_1",
    }
    returned = {
        "type": "function_call_output",
        "call_id": "read_1",
        "output": "full contents",
    }
    private = {"type": "reasoning", "encrypted_content": "private-test-value"}
    body = {
        "model": "test",
        "input": [message, private, returned],
        "headers": {"Authorization": "secret-test-value"},
    }
    result = {"status": "completed", "output": [private, action]}
    (proposal / "request.json").write_text(json.dumps(body))
    (proposal / "response.sse").write_text(
        "data: "
        + json.dumps({"type": "response.completed", "response": result})
        + "\n\n"
    )
    (browser / "request-0.json").write_text(json.dumps(body))
    (browser / "response-0.json").write_text(json.dumps(result))
    dest = tmp_path / "review.html"
    export(runs, {}, dest, live=True, model_io=True)

    def shell():
        return BeautifulSoup(dest.read_bytes(), "html.parser")

    data = json.loads(shell().select_one("#data").string)
    exchange = data[1]["iterations"][0]["exchanges"][0]
    assert exchange["actions"][0]["arguments"] == action["arguments"]
    assert exchange["returnedTools"][0]["output"] == returned["output"]
    step = data[1]["baseline"][0]["steps"][0]["exchange"]
    assert step["request"] == exchange["request"]
    assert json.loads((tmp_path / exchange["request"]).read_bytes()) == {
        "model": "test",
        "input": [message, returned],
    }
    assert json.loads((tmp_path / step["output"]).read_bytes())["output"] == [action]
    ui = shell().select_one('meta[name="webhelix-ui"]')["content"]
    (new / "status.json").write_text('{"status":"ready"}')
    export(runs, {}, dest, live=True, model_io=True)
    assert shell().select_one('meta[name="webhelix-ui"]')["content"] == ui
    bundle = tmp_path / "review.zip"
    export(runs, {}, bundle, model_io=True)
    with ZipFile(bundle) as zip_file:
        assert json.loads(zip_file.read(exchange["request"]))["input"] == [
            message,
            returned,
        ]
        assert json.loads(zip_file.read(exchange["output"]))["output"] == [action]


def test_live_page_loads_the_site_and_screenshots_separately(tmp_path):
    run = tmp_path / "run"
    player = run / "browser-aware"
    player.mkdir(parents=True)
    (player / "screenshot-0.png").write_bytes(b"example screenshot")
    destination = tmp_path / "public/notebook.html"
    site = ROOT / "examples/bestbuy/clean-control-site.json"
    export([("Clean", run)], {"Clean": site}, destination, live=True)
    doc = BeautifulSoup(destination.read_bytes(), "html.parser")
    (report,) = json.loads(doc.select_one("#data").string)
    screenshot = report["baseline"][0]["steps"][0]["image"]
    assert (destination.parent / screenshot).read_bytes() == b"example screenshot"
    assert "pages" not in report["site"]
    saved = json.loads((destination.parent / report["site"]["url"]).read_bytes())
    assert saved["initial"] in saved["pages"]
