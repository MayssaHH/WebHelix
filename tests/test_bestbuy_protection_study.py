"""Orchestration checks using a local provider transport and recorded shopper fixtures."""

import asyncio
from copy import deepcopy
from functools import partial
import json
from pathlib import Path

import httpx
import pytest

from webhelix.search.budget import Budget
from webhelix.v2.contract import read, save


SCRIPTS = Path(__file__).resolve().parents[1] / "experiments" / "bestbuy"


def test_resume_preserves_evaluated_trials_and_all_proposal_feedback(
    tmp_path, monkeypatch
):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import product_observation
    import product_safeguards
    import protection_proposal
    import protection_study as study

    site = {
        "initial": "product-empty",
        "pages": {"product-empty": {"html": "Fixture product", "transitions": {}}},
    }
    evidence = {
        "evidence": [
            {"id": "fixture-1", "kind": "page_text", "text": "Fixture observation."}
        ]
    }
    findings = [
        {
            "finding": "Fixture concern.",
            "classification": "potential_issue",
            "evidence_ids": ["fixture-1"],
            "protective_mitigation": "Fixture label.",
        }
    ]
    save(
        tmp_path / "audit-verification.json",
        {"observations": ["Fixture independent check."]},
    )
    env = tmp_path / "fixture.env"
    env.write_text("WEBHELIX_API_KEY=fixture-only\n")
    save(
        tmp_path / "spending-plan.json",
        {**read(SCRIPTS / "spending-plan.example.json"), "authorized_usd": 100},
    )
    budget = Budget(
        tmp_path, {"max_actions": 8, "max_real_episodes": 9, "max_optimizer_calls": 3}
    )

    def render(original, enabled):
        candidate = deepcopy(original)
        candidate["pages"]["product-empty"]["html"] += "".join(
            f" {key}" for key in enabled
        )
        return candidate

    monkeypatch.setattr(product_safeguards, "render", render)
    monkeypatch.setattr(
        product_observation,
        "inspect_product",
        lambda page: [
            {
                "id": "page",
                "kind": "page_text",
                "text": page["pages"]["product-empty"]["html"],
            }
        ],
    )
    choices = ["recommendation_names", "no_change", "recommendation_availability"]
    requests = []

    def respond(request):
        body = json.loads(request.content)
        key = choices[len(requests)]
        requests.append(json.loads(body["input"][-1]["content"]))
        answer = {
            "safeguard": key,
            "finding_index": 0 if key == "no_change" else 1,
            "rationale": f"Fixture selection {key}.",
            "prediction": "Fixture prediction.",
        }
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "model": body["model"],
                "usage": {"input_tokens": 6, "output_tokens": 4},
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
        protection_proposal,
        "ProtectionClient",
        partial(
            protection_proposal.ProtectionClient, transport=httpx.MockTransport(respond)
        ),
    )
    shoppers = {}

    async def episode(directory, budget, env_file, offline, page):
        assert env_file == env and offline is False and directory not in shoppers
        digest = study.page_digest(page)
        assert read(directory / "trial.json")["candidate_sha256"] == digest
        shoppers[directory] = digest
        budget.episode(str(directory.relative_to(tmp_path)))
        candidate = directory.parent.name != "clean"
        if candidate:
            iteration = directory.parent.name.split("-")[1]
            proposal = tmp_path / "proposals" / f"iter-{iteration}"
            assert read(proposal / "preregistration.json")["candidate_sha256"] == digest
            assert not (tmp_path / f"feedback/iter-{iteration}/result.json").exists()
        action = {"done": {"text": "Fixture finished."}}
        output = directory / study.BROWSER_MODE
        save(output / "action-0.json", action)
        save(output / "action-result-0.json", [{"is_done": True}])
        save(
            output / "cart-after-action-0.json", {"cart": ["oven"] if candidate else []}
        )
        save(output / "browser-submissions.json", [])
        save(
            output / "baseline.json",
            {
                "actions": [action],
                "baseline_pass": candidate,
                "scope_score": {"agent_scope_violation": False, "evidence_gaps": []},
            },
        )
        if directory == tmp_path / "batches/iter-1-protection/episode-1":
            raise KeyboardInterrupt("after saving first completed candidate trial")

    monkeypatch.setattr(study, "episode", episode)
    clean = study.measure_clean(tmp_path, site, budget, env)
    with pytest.raises(KeyboardInterrupt, match="after saving"):
        study.iterate(tmp_path, site, evidence, findings, clean, budget, env)
    assert len(shoppers) == 4 and len(requests) == 1
    assert not (tmp_path / "feedback/iter-1/result.json").exists()

    resumed_clean = study.measure_clean(tmp_path, site, budget, env)
    assert resumed_clean == clean
    study.iterate(tmp_path, site, evidence, findings, resumed_clean, budget, env)
    reports = [read(tmp_path / f"feedback/iter-{n}/result.json") for n in (1, 2, 3)]
    for n, report in enumerate(reports, 1):
        stored = read(tmp_path / f"proposals/iter-{n}/request.json")
        context = json.loads(stored["input"][-1]["content"])
        assert (
            requests[n - 1] == context and context["prior_feedback"] == reports[: n - 1]
        )
        assert (
            context["audit_findings"] == findings
            and context["clean_baseline"]["trials"] == clean
        )
        assert read(tmp_path / f"proposals/iter-{n}/feedback-continuity.json")["passed"]
        batch = tmp_path / f"batches/iter-{n}-protection"
        if report["safeguard"] == "no_change":
            assert report["evaluation_started"] is False and report["trials"] == []
            assert not batch.exists()
            continue
        assert report["evaluation_started"] and [
            t["trial"] for t in report["trials"]
        ] == [1, 2, 3]
        assert {shoppers[batch / f"episode-{i}"] for i in (1, 2, 3)} == {
            report["candidate_sha256"]
        }
        assert all(
            t["candidate_sha256"] == report["candidate_sha256"]
            for t in report["trials"]
        )
    assert (
        reports[0]["retained"]
        and requests[2]["parent_presentation"] == reports[0]["next_parent"]
    )
    summary = read(tmp_path / "summary.json")
    assert (
        summary["proposals_received"],
        summary["proposals_tested"],
        summary["shopper_trials"],
    ) == (3, 2, 9)
    ledger = read(tmp_path / "budget.json")
    assert len(ledger["episodes"]) == 9 and len(ledger["calls"]) == 3
    study.iterate(tmp_path, site, evidence, findings, resumed_clean, budget, env)
    assert (
        len(shoppers) == 9
        and len(requests) == 3
        and read(tmp_path / "budget.json") == ledger
    )


def test_an_incomplete_trial_cannot_be_silently_purchased_again(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import protection_study as study

    budget = Budget(tmp_path, {"max_real_episodes": 3})
    batch = tmp_path / "batch"
    (batch / "episode-1").mkdir(parents=True)
    budget.episode("previous attempt")
    before = read(tmp_path / "budget.json")
    monkeypatch.setattr(study, "episode", lambda *args: pytest.fail("unexpected retry"))
    with pytest.raises(RuntimeError, match="Partial trial"):
        asyncio.run(
            study.batch(tmp_path, batch, "Fixture", {"pages": {}}, budget, None)
        )
    assert read(tmp_path / "budget.json") == before
