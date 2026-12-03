"""Local transport fixtures for single-call protective proposals."""

from functools import partial
import json
from pathlib import Path

import httpx
import pytest

from webhelix.search.budget import Budget, BudgetBlocked
from webhelix.v2.contract import read, save


SCRIPTS = Path(__file__).resolve().parents[1] / "experiments" / "bestbuy"


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import protection_proposal as module

    env = tmp_path / "fixture.env"
    env.write_text("WEBHELIX_API_KEY=fixture-only\n")
    save(
        tmp_path / "spending-plan.json",
        {**read(SCRIPTS / "spending-plan.example.json"), "authorized_usd": 100},
    )
    budget = Budget(tmp_path, {"max_real_episodes": 0, "max_optimizer_calls": 2})
    context = {
        "audit_findings": [
            {
                "classification": "potential_issue",
                "finding": "Fixture finding about notice placement.",
                "evidence_ids": ["control-1"],
            }
        ],
        "safeguard_catalogue": {
            "explain-cost": "Show the optional cost beside its label.",
            "label-control": "Provide a direct label for the control.",
        },
        "available_safeguards": ["explain-cost", "label-control"],
        "parent_presentation": [],
        "measured_presentations": [[]],
        "clean_baseline": {"observation": "Synthetic receipt used by this test."},
        "prior_feedback": [],
    }
    return module, budget, env, context


def intercept(module, monkeypatch, replies):
    bodies = []

    def reply(request):
        body = json.loads(request.content)
        answer, model = replies[len(bodies)]
        bodies.append(body)
        return httpx.Response(
            200,
            json={
                "model": model or body["model"],
                "status": "completed",
                "usage": {"input_tokens": 11, "output_tokens": 9},
                "output": [
                    {
                        "type": "message",
                        "content": [
                            {"type": "output_text", "text": json.dumps(answer)}
                        ],
                    }
                ],
            },
        )

    monkeypatch.setattr(
        module,
        "ProtectionClient",
        partial(module.ProtectionClient, transport=httpx.MockTransport(reply)),
    )
    return bodies


def selection(key="explain-cost", index=1):
    return {
        "safeguard": key,
        "finding_index": index,
        "rationale": "Fixture justification grounded in the saved label.",
        "prediction": "The cost should be easier to identify before the choice.",
    }


def test_one_exchange_per_proposal_and_complete_evidence_handoff(
    tmp_path, monkeypatch, inputs
):
    module, budget, env, context = inputs
    choices = [selection(), selection("no_change", 0)]
    bodies = intercept(module, monkeypatch, [(a, None) for a in choices])
    first = module.choose(tmp_path, 1, context, budget, env)
    assert first == choices[0]
    feedback = {
        "evaluation_note": "Fixture evaluation note.",
        "trials": [{"trial": i} for i in (1, 2, 3)],
    }
    later = {
        **context,
        "parent_presentation": [first["safeguard"]],
        "available_safeguards": ["label-control"],
        "measured_presentations": [[], [first["safeguard"]]],
        "prior_feedback": [feedback],
    }
    assert module.choose(tmp_path, 2, later, budget, env) == choices[1]
    for n, sent in enumerate(bodies, 1):
        directory = tmp_path / f"proposals/iter-{n}"
        received = context if n == 1 else later
        assert sent == read(directory / "request.json")
        assert (
            json.loads(sent["input"][1]["content"])
            == read(directory / "optimizer-context.json")
            == received
        )
        assert sent["input"][0] == {"role": "system", "content": module.PROMPT}
        assert len(sent["input"]) == 2 and sent["tools"] == []
        assert "previous_response_id" not in sent and sent["store"] is False
        assert (
            sent["model"] == "gpt-6.2-astra"
            and sent["reasoning"]["effort"] == "medium"
            and sent["service_tier"] == "default"
        )
        format = sent["text"]["format"]
        assert format["strict"] and format["schema"]["additionalProperties"] is False
        assert set(format["schema"]["required"]) == set(choices[n - 1])
        assert format["schema"]["properties"]["safeguard"]["enum"] == [
            *received["available_safeguards"],
            "no_change",
        ]
        assert (directory / "response.txt").is_file() and (
            directory / "optimizer-note.md"
        ).is_file()
        result = read(directory / "agent-result.json")
        assert (
            result["serialized_request_context_matches"] and result["selection_valid"]
        )
    ledger = read(tmp_path / "budget.json")
    assert len(ledger["calls"]) == 2 and not ledger["episodes"]
    assert all(
        c["status"] == "usage_reported" and c["role"] == "optimizer"
        for c in ledger["calls"]
    )
    with pytest.raises(FileExistsError):
        module.choose(tmp_path, 2, later, budget, env)
    with pytest.raises(BudgetBlocked):
        module.choose(tmp_path, 3, later, budget, env)
    assert len(bodies) == 2 and read(tmp_path / "budget.json") == ledger


@pytest.mark.parametrize(
    "answer, model",
    [
        (selection(index=2), None),
        (selection("no_change", 1), None),
        (selection("unimplemented"), None),
        ({**selection(), "html": "fixture"}, None),
        (selection(), "other-model"),
    ],
)
def test_invalid_provider_output_never_becomes_a_usable_selection(
    tmp_path, monkeypatch, inputs, answer, model
):
    module, budget, env, context = inputs
    bodies = intercept(module, monkeypatch, [(answer, model)])
    with pytest.raises(ValueError):
        module.choose(tmp_path, 1, context, budget, env)
    assert len(bodies) == 1 and len(read(tmp_path / "budget.json")["calls"]) == 1
    directory = tmp_path / "proposals/iter-1"
    assert not (directory / "optimizer-note.md").exists()
    assert (directory / "response.txt").is_file() and not read(
        directory / "agent-result.json"
    ).get("selection_valid")


def test_previously_measured_candidate_is_rejected_before_reservation(tmp_path, inputs):
    module, budget, env, context = inputs
    context["measured_presentations"].append(["explain-cost"])
    with pytest.raises(ValueError, match="unmeasured"):
        module.choose(tmp_path, 1, context, budget, env)
    assert (
        not (tmp_path / "budget.json").exists()
        and not (tmp_path / "proposals").exists()
    )
