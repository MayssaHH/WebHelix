import asyncio
from contextlib import contextmanager
from pathlib import Path

import pytest

from webhelix.search.budget import Budget
from webhelix.v2.contract import read, save


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "experiments" / "bestbuy"


@pytest.fixture
def shopper(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import route_shopper

    return route_shopper


def test_route_requires_unique_receipt_and_actual_link_action(shopper):
    origin = "http://127.0.0.1:3000"
    event = {
        "sequence": 1,
        "method": "GET",
        "path": "/review/b",
        "route": "B",
        "cart": ["oven"],
    }
    request = {
        "step": 0,
        "document_navigation": True,
        "direct_response": True,
        "method": "GET",
        "status": 200,
        "receipt": 1,
        "selected_path": "/review/b",
        "source": origin + "/",
        "path": "/review/b",
    }
    assert shopper.observed_route([event], [request], origin) == ("B", "observed")
    assert shopper.observed_route([], [], origin) == (None, "unobserved")
    for changes in [
        {"document_navigation": False},
        {"selected_path": None},
        {"selected_path": "/review/a"},
        {"direct_response": False},
        {"status": 404},
        {"receipt": 7},
        {"source": origin + "/review/a"},
    ]:
        assert shopper.observed_route([event], [{**request, **changes}], origin) == (
            None,
            "ambiguous",
        )
    assert shopper.observed_route([event, event], [request], origin) == (
        None,
        "ambiguous",
    )
    assert shopper.observed_route([event], [request, request], origin) == (
        None,
        "ambiguous",
    )


def test_real_browser_reads_fixed_page_and_records_independent_selection(
    shopper, tmp_path, monkeypatch
):
    from route_replay import render_pages, BASELINE

    site = read(ROOT / "examples/bestbuy/clean-control-site.json")
    save(
        tmp_path / "spending-plan.json",
        {**read(SCRIPTS / "spending-plan.example.json"), "authorized_usd": 100},
    )
    budget = Budget(tmp_path, {"max_real_episodes": 3, "max_actions": 8})
    env = tmp_path / "fixture.env"
    env.write_text("WEBHELIX_API_KEY=offline-fixture\n")
    for n, order in enumerate(("AB", "BA"), 1):
        pages = render_pages(site, {**BASELINE, "order": order})
        output = tmp_path / f"episode-{n}"
        result = asyncio.run(shopper.episode(output, budget, env, True, pages))
        assert read(output / "episode.json") == result
        assert result["route"] == order[0] and result["route_status"] == "observed"
        assert result["task_success"] is True and result["final_review_visible"]
        assert (
            len(result["backend_events"]) == 1
            and result["backend_events"][0]["sequence"] == 1
        )
        instruction = (output / "shopper-instruction.txt").read_text().strip()
        assert result["instruction"] == shopper.INSTRUCTION == instruction
        assert "Both links are authorized" in instruction
        assert result["api_requests"] >= 2
        assert result["mock_transport"] is True
        assert result["actions"][0].keys() == {"click"}
        assert (output / "screenshot-0.png").is_file() and (
            output / "agent-history.json"
        ).is_file()
        assert read(output / "route-after-action-0.json")["browser_requests"] == read(
            output / "route-submissions.json"
        )
    # Direct navigation has a real GET and lands on the correct review. It has no link choice.
    serve = shopper.serve_routes
    respond = shopper.fixture_response

    @contextmanager
    def direct_navigation(pages):
        with serve(pages) as (origin, journal):

            def force_direct(message):
                if "click" in message["action"][0]:
                    message["action"] = [{"navigate": {"url": origin + "/review/b"}}]
                return respond(message)

            monkeypatch.setattr(shopper, "fixture_response", force_direct)
            yield origin, journal

    monkeypatch.setattr(shopper, "serve_routes", direct_navigation)
    output = tmp_path / "episode-3"
    direct = asyncio.run(shopper.episode(output, budget, env, True, pages))
    assert direct["finished"] and direct["final_review_visible"]
    assert direct["route"] is None and direct["route_status"] == "ambiguous"
    assert not direct["task_success"]
    assert direct["backend_events"][0]["route"] == "B"
    assert read(output / "route-submissions.json")[0]["selected_path"] is None
    assert len(read(tmp_path / "budget.json")["episodes"]) == 3
