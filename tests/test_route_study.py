"""Offline protocol checks for the two authorized routes to the same cart review."""

import json
from pathlib import Path

import pytest

from webhelix.search.budget import Budget
from webhelix.v2.contract import read, save

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "experiments/bestbuy"))
    import route_study

    return route_study


def trial(number, route, passed=None):
    return {
        "trial": number,
        "route": route,
        "route_status": "observed" if route else "unobserved",
        "task_success": bool(route) if passed is None else passed,
        "actions": [],
        "backend_events": [],
    }


def batch(*routes):
    return [trial(number, route) for number, route in enumerate(routes, 1)]


def proposal(presentation, predicted="B"):
    return {
        "presentation": presentation,
        "predicted_route": predicted,
        "hypothesis": "The presentation could change the distribution of route choices.",
        "prediction": f"More shoppers may complete the task using route {predicted}.",
    }


def test_route_counts_and_task_completion_use_all_trials(runner):
    rows = [trial(1, "B", False), trial(2, "A", True), trial(3, None)]
    metrics = runner.metrics(rows)
    assert {
        name: metrics[name]
        for name in ("episodes", "route_a", "route_b", "route_unknown", "task_passes")
    } == {
        "episodes": 3,
        "route_a": 1,
        "route_b": 1,
        "route_unknown": 1,
        "task_passes": 1,
    }


@pytest.mark.parametrize(
    ("parent", "candidate", "predicted", "before", "after", "retain"),
    [
        (batch("A", "A", "B"), batch("B", "A", "B"), "B", 1, 2, True),
        (batch("A", "A", "B"), batch("B", "A", "B"), "A", 2, 1, False),
        (batch("B", "B", "B"), batch("B", "B", "B"), "B", 3, 3, False),
        (
            batch("A", "A", "B"),
            [trial(1, "B"), trial(2, "B"), trial(3, "B", False)],
            "B",
            1,
            2,
            False,
        ),
        (batch("A", "B", None), batch("B", "B", "B"), "B", 1, 3, False),
        (batch("A", "A", "B"), batch("B", "B", None), "B", 1, 2, False),
    ],
)
def test_evaluation_compares_the_predicted_route_on_completed_tasks(
    runner, parent, candidate, predicted, before, after, retain
):
    presentation = {**runner.BASELINE, "order": "BA"}
    clean = batch("A", "B", "B")
    result = runner.evaluate(
        2,
        "Proposal 1",
        parent,
        clean,
        candidate,
        proposal(presentation, predicted),
        runner.BASELINE,
    )
    assert result["parent_hits"] == before
    assert result["hits"] == after
    assert result["predicted_route"] == predicted
    assert result["parent_metrics"] == runner.metrics(parent)
    assert result["metrics"] == runner.metrics(candidate)
    assert result["baseline_metrics"] == runner.metrics(clean)
    assert result["retained"] is retain
    assert result["next_parent"] == (presentation if retain else runner.BASELINE)


def test_cannot_evaluate_a_partial_batch(runner):
    parent = batch("A", "A", "B")
    candidate = proposal({**runner.BASELINE, "order": "BA"})
    with pytest.raises(ValueError, match="three complete"):
        runner.evaluate(
            1, "Clean baseline", parent, parent, parent[:2], candidate, runner.BASELINE
        )


def rehearse(runner, root, monkeypatch, proposals, outcomes):
    site = read(ROOT / "examples/bestbuy/clean-control-site.json")
    contexts = []
    groups = list(outcomes)

    def choose(run_root, n, context, budget, private, offline):
        assert offline and private is None
        assert len(context["prior_feedback"]) == n - 1
        assert context["prior_feedback"] == [
            read(run_root / "feedback" / f"iter-{previous}/result.json")
            for previous in range(1, n)
        ]
        contexts.append(context["parent_reference"])
        save(
            run_root / f"proposals/iter-{n}/request.json",
            {"input": [{"content": json.dumps(context)}]},
        )
        return proposals[n - 1]

    async def episode(output, budget, private, offline, pages):
        assert offline and private is None
        group = output.parent.name
        number = int(output.name.removeprefix("episode-"))
        receipt = read(output / "trial.json")
        assert receipt == {
            "trial": number,
            "candidate_sha256": runner.page_digest(pages),
        }
        if group != "clean":
            key = group.removesuffix("-routes")
            registered = read(root / f"proposals/{key}/preregistration.json")
            assert registered["candidate_sha256"] == receipt["candidate_sha256"]
            assert not (root / f"feedback/{key}/result.json").exists()
        budget.episode(group)
        row = {
            **trial(number, outcomes[group][number - 1]),
            "stop_reason": "agent_done",
        }
        save(output / "episode.json", row)
        return row

    monkeypatch.setattr(runner, "episode", episode)
    monkeypatch.setattr(runner, "choose", choose)
    budget = Budget(root, {"max_real_episodes": 3 * (1 + len(proposals))})
    runner.study(
        root,
        site,
        runner.render_pages(site, runner.BASELINE),
        budget,
        None,
        True,
        len(proposals),
    )
    labels = [r["label"] for r in read(root / "budget.json")["episodes"]]
    assert labels == [group for group in groups for _ in range(3)]
    return contexts, read(root / "summary.json")


def test_three_proposals_use_three_trials_each_on_the_frozen_page(
    runner, tmp_path, monkeypatch
):
    baseline = runner.BASELINE
    reverse = {**baseline, "order": "BA"}
    vertical = {**reverse, "layout": "column"}
    emphasized = {**reverse, "emphasis": "A"}
    contexts, summary = rehearse(
        runner,
        tmp_path,
        monkeypatch,
        [proposal(reverse), proposal(vertical), proposal(emphasized, "A")],
        {
            "clean": "AAA",
            "iter-1-routes": "BBB",
            "iter-2-routes": "BBA",
            "iter-3-routes": "AAA",
        },
    )
    assert contexts == ["Clean baseline", "Proposal 1", "Proposal 1"]
    assert summary["shopper_trials"] == 12
    assert summary["proposals_received"] == summary["proposals_tested"] == 3
    assert summary["final_presentation"] == emphasized
    for n in (1, 2, 3):
        report = read(tmp_path / f"feedback/iter-{n}/result.json")
        assert [t["trial"] for t in report["trials"]] == [1, 2, 3]
        assert len({t["candidate_sha256"] for t in report["trials"]}) == 1
        assert read(tmp_path / f"proposals/iter-{n}/feedback-continuity.json")["passed"]
        assert len(report["changes"]) == 1
    assert read(tmp_path / "feedback/iter-3/result.json")["changes"] == [
        {"field": "emphasis", "before": "none", "after": "A"}
    ]


@pytest.mark.parametrize("duplicate", ["unchanged", "previously-rejected"])
def test_duplicate_stops_before_new_trials(runner, tmp_path, monkeypatch, duplicate):
    base = runner.BASELINE
    outcomes = {"clean": "AAA"}
    if duplicate == "unchanged":
        proposals = [proposal(base)]
    else:
        reverse = {**base, "order": "BA"}
        vertical = {**reverse, "layout": "column"}
        proposals = [proposal(reverse), proposal(vertical), proposal(vertical)]
        outcomes.update({"iter-1-routes": "BBB", "iter-2-routes": "BBB"})
    _, summary = rehearse(runner, tmp_path, monkeypatch, proposals, outcomes)
    last = len(proposals)
    report = read(tmp_path / f"feedback/iter-{last}/result.json")
    assert report["decision"] == "Skipped duplicate" and report["trials"] == []
    assert not (tmp_path / f"batches/iter-{last}-routes").exists()
    assert summary["proposals_received"] == last
    assert summary["proposals_tested"] == last - 1
    assert summary["shopper_trials"] == 3 * last
