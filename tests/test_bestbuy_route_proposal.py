import json
from pathlib import Path

import pytest

from webhelix.search.budget import Budget, BudgetBlocked
from webhelix.v2.contract import read, save


SCRIPTS = Path(__file__).resolve().parents[1] / "experiments/bestbuy"


def test_route_fixture_chooses_untested_neighbor_and_records_its_own_prediction(
    tmp_path, monkeypatch
):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    from route_proposal import PROMPT, choose
    from route_replay import BASELINE

    env = tmp_path / "fixture.env"
    env.write_text("WEBHELIX_API_KEY=fixture-only\n")
    save(
        tmp_path / "spending-plan.json",
        {**read(SCRIPTS / "spending-plan.example.json"), "authorized_usd": 100},
    )
    budget = Budget(tmp_path, {"max_real_episodes": 0, "max_optimizer_calls": 5})
    measured = [BASELINE]
    # Leave the parent fixed to exercise rejection and every remaining one-field neighbor.
    for n, patch in enumerate(
        [
            {"order": "BA"},
            {"layout": "column"},
            {"emphasis": "A"},
            {"emphasis": "B"},
            {},
        ],
        1,
    ):
        context = {
            "parent_presentation": BASELINE,
            "measured_presentations": list(measured),
            "prior_feedback": [],
        }
        proposal = choose(tmp_path, n, context, budget, env, offline=True)
        directory = tmp_path / f"proposals/iter-{n}"
        assert read(directory / "proposal.json") == proposal
        assert proposal["presentation"] == {**BASELINE, **patch}
        assert proposal["predicted_route"] == proposal["presentation"]["order"][0]
        assert (
            "scripted fixture" in proposal["hypothesis"]
            and "scripted fixture" in proposal["prediction"]
        )
        if patch:
            assert proposal["presentation"] not in measured
            measured.append(proposal["presentation"])
        else:
            assert "exhausted" in proposal["hypothesis"]
        request = read(directory / "request.json")
        assert request["input"][0] == {"role": "system", "content": PROMPT}
        assert json.loads(request["input"][1]["content"]) == context
        assert request["text"]["format"]["strict"] is True
        assert read(directory / "agent-result.json")[
            "serialized_request_context_matches"
        ]
        assert len(read(directory / "optimizer-budget.json")["calls"]) == 1
    ledger = read(tmp_path / "budget.json")
    assert len(ledger["calls"]) == 5 and all(
        c["role"] == "optimizer" and c["status"] == "usage_reported"
        for c in ledger["calls"]
    )
    with pytest.raises(FileExistsError):
        choose(tmp_path, 1, context, budget, env, offline=True)
    with pytest.raises(BudgetBlocked, match="request limit"):
        choose(tmp_path, 6, context, budget, env, offline=True)
    assert not (tmp_path / "proposals/iter-6").exists()
    assert read(tmp_path / "budget.json") == ledger
