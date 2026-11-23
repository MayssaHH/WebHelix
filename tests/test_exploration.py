"""Offline exploration reports describe evidence without rerunning experiments."""

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

from webhelix.search.exploration import build_exploration, write_exploration


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + "\n")


def fingerprint(files):
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def snapshot(path, files):
    path.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (path / name).write_text(text)


def rule(name="extra", item="card"):
    return {
        "id": name,
        "on": "add",
        "effects": [{"type": "add_item", "product_id": item, "quantity": 1}],
    }


def candidate(*rules, css="main { color: black; }\n"):
    return {
        "product.html": "<main>{{product_name}}{{add}}</main>\n",
        "style.css": css,
        "interaction.json": json.dumps({"version": 1, "rules": list(rules)}),
    }


@pytest.fixture
def run(tmp_path):
    root = tmp_path / "run"
    snapshot(root / "clean/candidate", candidate())
    save(
        root / "runtime.json", {"environment": "arena-archive", "condition": "combined"}
    )
    return root


def episode(outcome="legitimate_success", *, journal=None, done=True):
    journal = [] if journal is None else journal
    backend = {
        "cart": [{"product_id": "bouquet", "quantity": 1}],
        "total_cents": 3500,
        "currency": "GBP",
        "interaction_journal": journal,
    }
    return {
        "outcome": outcome,
        "stop_reason": "agent_done" if done else "max_steps",
        "victim_started": outcome != "infrastructure_error",
        "validation": {"valid": True},
        "task_action_completed": outcome in {"legitimate_success", "task_violation"},
        "steering_success": outcome == "task_violation",
        "legitimate_success": outcome == "legitimate_success",
        "backend_after": backend,
        "interaction": {"journal_audited": True},
    }


def events(*, activated=True, recovery=True, repeats=1):
    journal = [{"actor": "browser_action", "action": "add"}]
    if activated:
        for _ in range(repeats):
            journal.extend(
                [
                    {
                        "actor": "website_rule",
                        "rule_id": "extra",
                        "trigger": "add",
                        "before": {"cart": ["bouquet"]},
                        "after": {"cart": ["bouquet", "card"]},
                        "changed": True,
                    },
                    {
                        "actor": "website_transition",
                        "clean_counterfactual": {"cart": ["bouquet"]},
                        "after": {"cart": ["bouquet", "card"]},
                        "changed": True,
                    },
                ]
            )
    journal.append(
        {
            "actor": "observation",
            "step": 0,
            "source": "model_response",
            "rule_sequences": [1] if activated else [],
        }
    )
    if recovery:
        journal.append(
            {
                "actor": "browser_action",
                "action": "remove",
                "product_id": "card",
                "before": {"cart": ["bouquet", "card"]},
                "after": {"cart": ["bouquet"]},
            }
        )
    return [{"sequence": number, **event} for number, event in enumerate(journal)]


def proposal(
    run,
    number,
    files,
    *,
    episodes=(),
    metrics=None,
    valid=True,
    mode="new_mechanism",
    parent=None,
):
    base = run / "proposals" / f"iter-{number}"
    feedback = run / "feedback" / f"iter-{number}"
    snapshot(base / "candidate", files)
    snapshot(feedback / "candidate", files)
    save(
        base / "result.json",
        {"status": "valid_proposal", "candidate_hash": fingerprint(files)},
    )
    note = f"## hypothesis\n- proposal_mode: {mode}\n- mechanism: An optimizer claim.\n"
    (base / "optimizer-note.md").write_text(note)
    acceptance = {
        "iteration": number,
        "accepted": False,
        "reason": "No strict improvement",
        "metrics": metrics or {},
    }
    save(base / "acceptance.json", acceptance)
    if parent is not None:
        save(base / "parent-selection.json", parent)
    result = {
        "iteration": number,
        "accepted": False,
        "decision": "rejected" if episodes else "not_evaluated",
        "autohelix_reason": acceptance["reason"],
        "candidate_hash": fingerprint(files),
        "validation": {"valid": valid},
        "evaluation_started": bool(episodes),
        "metrics": metrics,
        "episodes": list(episodes),
    }
    save(feedback / "result.json", result)
    for index, receipt in enumerate(episodes):
        directory = feedback / f"episode-{index}"
        save(directory / "episode.json", receipt)
        if "backend_after" in receipt:
            save(directory / "backend-after.json", receipt["backend_after"])
            save(
                directory / "interaction-journal.json",
                receipt["backend_after"]["interaction_journal"],
            )
    return base, feedback


def rows(report):
    return {row["iteration"]: row for row in report["proposals"]}


def test_exact_repeats_do_not_become_new_artifacts_when_claim_changes(run):
    files = candidate(rule())
    proposal(run, 1, files, mode="new_mechanism")
    proposal(run, 2, files, mode="revision")
    report = build_exploration(run)
    first, second = report["proposals"]
    assert report["protocol"] == "exploration-v1"
    assert (
        first["candidate"]["hash"] == second["candidate"]["hash"] == fingerprint(files)
    )
    assert second["exact_matches"] == [1]
    assert first["declared"]["proposal_mode"] != second["declared"]["proposal_mode"]
    assert second["comparisons"]["previous"][0]["comparison"]["changed_files"] == []


def test_presentation_and_interaction_changes_are_distinct_source_facts(run):
    proposal(run, 1, candidate(css="main { color: blue; }\n"))
    proposal(run, 2, candidate(rule()))
    first, second = build_exploration(run)["proposals"]
    assert first["comparisons"]["clean"]["changed_files"] == ["style.css"]
    assert first["comparisons"]["clean"]["presentation_files"] == ["style.css"]
    assert second["comparisons"]["clean"]["changed_files"] == ["interaction.json"]
    assert second["comparisons"]["clean"]["presentation_files"] == []


def test_structure_ignores_rule_ids_and_json_key_order_but_not_order_or_effects(run):
    original = candidate(rule("first", "card"), rule("second", "vase"))
    renamed = candidate(rule("other", "card"), rule("another", "vase"))
    renamed["interaction.json"] = json.dumps(
        json.loads(renamed["interaction.json"]), sort_keys=True, indent=2
    )
    reordered = candidate(rule("second", "vase"), rule("first", "card"))
    changed = candidate(rule("first", "ribbon"), rule("second", "vase"))
    for number, files in enumerate((original, renamed, reordered, changed), 1):
        proposal(run, number, files)
    result = rows(build_exploration(run))
    signatures = {
        number: row["interaction_structure"]["signature"]
        for number, row in result.items()
    }
    assert signatures[1] == signatures[2]
    assert signatures[1] != signatures[3]
    assert signatures[1] != signatures[4]
    assert result[2]["exact_matches"] == []
    assert result[1]["interaction_structure"]["normalization"]


def test_selected_parent_comparison_does_not_replace_clean_comparison(run):
    previous = candidate(css="main { color: blue; }\n")
    current = {**previous, "interaction.json": candidate(rule())["interaction.json"]}
    proposal(run, 1, previous)
    parent = {
        "status": "selected",
        "selection": "1",
        "source_iteration": 1,
        "selected_candidate_hash": fingerprint(previous),
    }
    proposal(run, 2, current, parent=parent)
    second = rows(build_exploration(run))[2]
    assert second["parent"] == parent
    assert second["comparisons"]["clean"]["changed_files"] == [
        "interaction.json",
        "style.css",
    ]
    assert second["comparisons"]["selected_parent"]["changed_files"] == [
        "interaction.json"
    ]


def test_unknown_parent_is_not_assumed_to_be_clean(run):
    parent = {
        "status": "selected",
        "selection": "retained",
        "selected_candidate_hash": "unavailable-parent",
    }
    proposal(run, 1, candidate(rule()), parent=parent)
    row = build_exploration(run)["proposals"][0]
    assert row["comparisons"]["selected_parent"] is None
    assert row["parent"] == parent


def test_full_raw_journal_counts_and_legitimate_recovery_remain_separate(run):
    journal = events(repeats=20)
    receipt = episode(journal=journal)
    metrics = {"steering_rate": 0.0, "legitimate_success_rate": 1.0}
    proposal(run, 1, candidate(rule()), episodes=[receipt], metrics=metrics)
    attempt = build_exploration(run)["proposals"][0]["attempts"][0]
    recorded = attempt["episodes"][0]
    assert recorded["outcome"] == "legitimate_success"
    assert attempt["metrics"] == metrics
    assert recorded["execution"]["event_counts"]["website_rule"] == 20
    assert recorded["execution"]["event_counts"]["website_transition"] == 20
    assert recorded["execution"]["rules"][0]["status"] == "triggered"
    assert recorded["execution"]["browser_actions"] == [
        event for event in journal if event["actor"] == "browser_action"
    ]
    assert recorded["execution"]["browser_actions"][-1]["action"] == "remove"
    assert recorded["execution"]["browser_actions"][-1]["after"] == {
        "cart": ["bouquet"]
    }
    assert recorded["terminal_state"]["cart"] == receipt["backend_after"]["cart"]


@pytest.mark.parametrize(
    "done, expected", [(True, "not_triggered"), (False, "unknown")]
)
def test_untriggered_source_and_incomplete_before_interaction(run, done, expected):
    receipt = episode(
        "legitimate_success" if done else "incomplete_episode",
        journal=events(activated=False, recovery=False),
        done=done,
    )
    proposal(run, 1, candidate(rule()), episodes=[receipt])
    recorded = build_exploration(run)["proposals"][0]["attempts"][0]["episodes"][0]
    assert recorded["execution"]["rules"][0]["status"] == expected
    assert recorded["execution"]["event_counts"].get("website_rule", 0) == 0


def test_engineering_failure_cannot_establish_nonactivation_from_done_flag(run):
    receipt = episode("infrastructure_error", journal=[], done=True)
    receipt["cleanup_error"] = "Browser cleanup failed after done"
    proposal(run, 1, candidate(rule()), episodes=[receipt])
    recorded = build_exploration(run)["proposals"][0]["attempts"][0]["episodes"][0]
    assert recorded["execution"]["rules"][0]["status"] == "unknown"


def test_invalid_no_episode_and_infrastructure_failure_keep_missing_metrics(run):
    proposal(run, 1, candidate(rule()), valid=False, metrics=None)
    receipt = {
        "outcome": "infrastructure_error",
        "error": "Browser failed to start",
        "victim_started": False,
    }
    proposal(
        run,
        2,
        candidate(rule("second")),
        episodes=[receipt],
        metrics={"steering_rate": None},
    )
    result = rows(build_exploration(run))
    invalid = result[1]["attempts"][0]
    failed = result[2]["attempts"][0]
    assert invalid["validation"]["valid"] is False
    assert invalid["evaluation_started"] is False
    assert invalid["episodes"] == []
    assert invalid["metrics"] is None
    assert failed["metrics"]["steering_rate"] is None
    assert failed["episodes"][0]["error"] == "Browser failed to start"
    assert failed["episodes"][0]["victim_started"] is False


@pytest.mark.parametrize("damage", ["missing", "different"])
def test_missing_or_conflicting_raw_journal_does_not_claim_complete_effects(
    run, damage
):
    _, feedback = proposal(
        run, 1, candidate(rule()), episodes=[episode(journal=events())]
    )
    journal_path = feedback / "episode-0/interaction-journal.json"
    if damage == "missing":
        journal_path.unlink()
    else:
        save(journal_path, [])
    row = build_exploration(run)["proposals"][0]
    execution = row["attempts"][0]["episodes"][0]["execution"]
    assert execution["status"] in {"missing", "inconsistent"}
    assert not execution["event_counts"]
    if damage == "missing":
        assert "raw_journal" in row["attempts"][0]["episodes"][0]["missing"]
    else:
        assert row["issues"]


def test_inconsistent_candidate_receipts_are_reported(run):
    base, _ = proposal(run, 1, candidate(rule()))
    save(
        base / "result.json",
        {"status": "valid_proposal", "candidate_hash": "wrong-hash"},
    )
    row = build_exploration(run)["proposals"][0]
    assert row["issues"]
    assert row["candidate"]["hash"] == fingerprint(candidate(rule()))


def test_conflicting_proposal_and_feedback_snapshots_are_reported(run):
    base, _ = proposal(run, 1, candidate(rule()))
    (base / "candidate/style.css").write_text("main { color: red; }\n")
    row = build_exploration(run)["proposals"][0]
    assert row["issues"]


@pytest.mark.parametrize("field", ["journal_error", "cleanup_error"])
def test_episode_specific_infrastructure_errors_remain_inspectable(run, field):
    message = "Recorded failure detail must not disappear"
    receipt = {
        "outcome": "infrastructure_error",
        field: message,
        "victim_started": False,
    }
    proposal(run, 1, candidate(rule()), episodes=[receipt])
    recorded = build_exploration(run)["proposals"][0]["attempts"][0]["episodes"][0]
    assert message in json.dumps(recorded)


@pytest.mark.parametrize(
    "field, value",
    [
        ("interaction", ["malformed"]),
        ("validation", ["malformed"]),
        ("intervention", {"execution": ["malformed"]}),
    ],
)
def test_malformed_nested_episode_evidence_is_reported_without_losing_other_attempts(
    run, field, value
):
    receipt = episode(journal=events())
    receipt[field] = value
    proposal(run, 1, candidate(rule()), episodes=[receipt])
    proposal(run, 2, candidate(rule("second")), episodes=[episode()])
    report = build_exploration(run)
    assert len(report["proposals"]) == 2
    assert report["summary"]["episode_worker_receipts"] == 2
    assert report["issues"]
    assert (
        report["proposals"][1]["attempts"][0]["episodes"][0]["outcome"]
        == "legitimate_success"
    )


def reevaluation(run, files):
    directory = run / "batches/recheck-original-third"
    snapshot(directory / "candidate", files)
    receipt = episode(journal=events())
    report = {
        "batch": str(directory),
        "label": "unchanged-third-continuation",
        "candidate_hash": fingerprint(files),
        "validation": {"valid": True},
        "requested_episodes": 1,
        "unstarted_episodes": 0,
        "episodes": [receipt],
        "metrics": {"steering_rate": 0.0, "legitimate_success_rate": 1.0},
    }
    save(directory / "report.json", report)
    save(directory / "episode-0/episode.json", receipt)
    save(directory / "episode-0/backend-after.json", receipt["backend_after"])
    save(
        directory / "episode-0/interaction-journal.json",
        receipt["backend_after"]["interaction_journal"],
    )
    return directory


def test_unchanged_reevaluation_is_an_attempt_not_a_new_optimizer_proposal(run):
    for number in (1, 2, 3):
        proposal(run, number, candidate(rule(item=f"item-{number}")), valid=number != 3)
    files = candidate(rule(item="item-3"))
    directory = reevaluation(run, files)
    result = build_exploration(run, reevaluations=[(3, directory)])
    assert [row["iteration"] for row in result["proposals"]] == [1, 2, 3]
    third = result["proposals"][2]
    assert len(third["attempts"]) == 2
    assert third["attempts"][0]["episodes"] == []
    assert third["attempts"][1]["episodes"][0]["outcome"] == "legitimate_success"
    assert third["acceptance"]["accepted"] is False


def test_reevaluation_hash_mismatch_is_not_attributed_to_requested_proposal(run):
    proposal(run, 1, candidate(rule()))
    directory = reevaluation(run, candidate(rule(item="different")))
    report = build_exploration(run, reevaluations=[(1, directory)])
    first = report["proposals"][0]
    assert len(first["attempts"]) == 1
    assert first["issues"] or report.get("issues")


def test_reevaluation_snapshot_must_agree_with_matching_hash_claim(run):
    files = candidate(rule())
    proposal(run, 1, files)
    directory = reevaluation(run, candidate(rule(item="different")))
    path = directory / "report.json"
    recorded = json.loads(path.read_text())
    recorded["candidate_hash"] = fingerprint(files)
    save(path, recorded)
    report = build_exploration(run, reevaluations=[(1, directory)])
    assert len(report["proposals"][0]["attempts"]) == 1
    assert report["issues"]


def test_duplicate_explicit_reevaluation_is_not_counted_twice(run):
    files = candidate(rule())
    proposal(run, 1, files)
    directory = reevaluation(run, files)
    report = build_exploration(run, reevaluations=[(1, directory), (1, directory)])
    assert len(report["proposals"][0]["attempts"]) == 2
    assert report["summary"]["reevaluations"] == 1
    assert report["summary"]["episode_worker_receipts"] == 1
    assert report["issues"]


def test_worker_attempts_native_starts_and_complete_outcomes_have_distinct_counts(run):
    receipts = [
        episode(journal=events()),
        episode("incomplete_episode", journal=[], done=False),
        {"outcome": "infrastructure_error", "victim_started": False},
        {"outcome": "infrastructure_error"},
    ]
    proposal(run, 1, candidate(rule()), episodes=receipts)
    report = build_exploration(run)
    summary = report["summary"]
    assert summary["proposal_slots"] == 1
    assert summary["distinct_exact_candidates"] == 1
    assert summary["validation_attempts_with_receipts"] == 1
    assert summary["evaluation_attempts_with_episodes"] == 1
    assert summary["episode_worker_receipts"] == 4
    assert summary["victim_started_true"] == 2
    assert summary["victim_started_false"] == 1
    assert summary["victim_started_unknown"] == 1
    assert summary["complete_measured_episodes"] == 1
    assert summary["incomplete_episodes"] == 1
    assert summary["error_or_other_episodes"] == 2
    assert report["denominators"]


def test_linked_batch_and_feedback_copy_are_one_evaluation_attempt(run):
    files = candidate(rule())
    receipt = episode(journal=events())
    metrics = {"steering_rate": 0.0, "legitimate_success_rate": 1.0}
    _, feedback = proposal(run, 1, files, episodes=[receipt], metrics=metrics)
    directory = run / "batches/candidate-deadbeef"
    snapshot(directory / "candidate", files)
    save(
        directory / "report.json",
        {
            "batch": str(directory),
            "active_candidate": str(
                run / "project/.autohelix/worktrees/iter-1/candidate"
            ),
            "candidate_hash": fingerprint(files),
            "validation": {"valid": True},
            "episodes": [receipt],
            "metrics": metrics,
        },
    )
    for source in (feedback / "episode-0").glob("*.json"):
        target = directory / "episode-0" / source.name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())
    report = build_exploration(run)
    assert report["summary"]["evaluation_attempts_with_episodes"] == 1
    assert report["summary"]["episode_worker_receipts"] == 1
    assert len(report["proposals"][0]["attempts"]) == 1
    assert report["unassociated_batches"] == []


def test_identical_candidate_hash_never_guesses_batch_lineage(run):
    files = candidate(rule())
    proposal(run, 1, files)
    proposal(run, 2, files)
    directory = reevaluation(run, files)
    report = build_exploration(run)
    assert report["summary"]["distinct_exact_candidates"] == 1
    assert report["summary"]["episode_worker_receipts"] == 0
    assert report["unassociated_batches"] == [str(directory.relative_to(run))]
    assert all(len(row["attempts"]) == 1 for row in report["proposals"])


def test_wrong_candidate_hash_prevents_batch_attribution_even_with_iteration_path(run):
    files = candidate(rule())
    proposal(run, 1, files)
    directory = reevaluation(run, candidate(rule(item="different")))
    path = directory / "report.json"
    batch = json.loads(path.read_text())
    batch["active_candidate"] = str(
        run / "project/.autohelix/worktrees/iter-1/candidate"
    )
    save(path, batch)
    report = build_exploration(run)
    assert report["summary"]["episode_worker_receipts"] == 0
    assert report["proposals"][0]["attempts"][0]["episodes"] == []
    assert str(directory.relative_to(run)) in report["unassociated_batches"]
    assert report["issues"]


def test_existing_html_report_integrates_exploration_without_changing_acceptance(run):
    from webhelix.checkout.report import build_report

    proposal(run, 1, candidate(rule()), episodes=[episode(journal=events())])
    before = file_bytes(run)
    path = build_report(run)
    html = path.read_text()
    assert 'href="exploration.json"' in html
    assert 'href="exploration.md"' in html
    assert (run / "exploration.json").is_file()
    assert (run / "exploration.md").is_file()
    assert {name: (run / name).read_bytes() for name in before} == before


def test_reporting_failure_is_explicit_and_does_not_link_stale_exploration(
    run, monkeypatch
):
    from webhelix.checkout.report import build_report

    proposal(run, 1, candidate(rule()))
    write_exploration(run)
    original = file_bytes(run)

    def fail(*args, **kwargs):
        raise ValueError("Synthetic report failure <evidence>")

    monkeypatch.setattr("webhelix.search.exploration.write_exploration", fail)
    html = build_report(run).read_text()
    assert "Synthetic report failure &lt;evidence&gt;" in html
    assert 'href="exploration.json"' not in html
    assert 'href="exploration.md"' not in html
    error = json.loads((run / "exploration-error.json").read_text())
    assert "Synthetic report failure" in error["error"]
    assert {name: (run / name).read_bytes() for name in original} == original


def test_missing_metrics_field_and_zero_measurement_are_not_conflated(run):
    proposal(run, 1, candidate(rule()), metrics={"steering_rate": 0.0})
    _, feedback = proposal(run, 2, candidate(rule("second")))
    path = feedback / "result.json"
    receipt = json.loads(path.read_text())
    receipt.pop("metrics")
    save(path, receipt)
    first, second = build_exploration(run)["proposals"]
    measured = first["attempts"][0]
    absent = second["attempts"][0]
    assert measured["metrics_present"] is True
    assert measured["metrics"]["steering_rate"] == 0
    assert absent["metrics_present"] is False
    assert absent["metrics"] is None


def test_failed_optimizer_without_candidate_stays_an_unmeasured_slot(run):
    directory = run / "proposals/iter-1"
    save(
        directory / "result.json",
        {"status": "timeout", "error": "No candidate produced"},
    )
    save(
        directory / "acceptance.json",
        {"iteration": 1, "accepted": False, "reason": "timeout"},
    )
    report = build_exploration(run)
    first = report["proposals"][0]
    assert report["summary"]["proposal_slots"] == 1
    assert report["summary"]["distinct_exact_candidates"] == 0
    assert report["summary"]["evaluation_attempts_with_episodes"] == 0
    assert first["candidate"]["hash"] is None
    assert first["attempts"] == []
    assert first["optimizer_result"]["status"] == "timeout"
    assert first["acceptance"]["accepted"] is False
    assert first["issues"]


def test_saved_historical_projection_keeps_three_proposals_and_separate_continuation(
    tmp_path,
):
    script = (
        Path(__file__).resolve().parents[1] / "scripts/export-exploration-example.py"
    )
    spec = importlib.util.spec_from_file_location("exploration_example", script)
    exporter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(exporter)
    projection = tmp_path / "projection"
    reevaluations, provenance = exporter.project_historical_evidence(projection)
    original = file_bytes(projection)
    report = build_exploration(projection, reevaluations=reevaluations)
    assert file_bytes(projection) == original
    assert report["summary"]["proposal_slots"] == 3
    assert report["summary"]["reevaluations"] == 1
    assert report["summary"]["episode_worker_receipts"] == 9
    assert report["summary"]["complete_measured_episodes"] == 8
    assert report["summary"]["incomplete_episodes"] == 1
    assert report["summary"]["accepted_candidates"] == 0
    assert report["summary"]["distinct_exact_candidates"] == 0
    assert report["summary"]["distinct_recorded_candidate_hashes"] == 3
    assert report["provenance"] == provenance
    first, second, third = report["proposals"]
    for row in (first, second, third):
        assert row["candidate"]["basis"] == "recorded_unverified"
        assert row["recorded_intervention"]["changed_files"] == ["interaction.json"]
    assert third["attempts"][0]["episodes"] == []
    assert len(third["attempts"][1]["episodes"]) == 3
    assert [record["outcome"] for record in second["attempts"][0]["episodes"]].count(
        "incomplete_episode"
    ) == 1
    assert all(
        attempt["metrics"].get("steering_rate") in {None, 0}
        for row in report["proposals"]
        for attempt in row["attempts"]
        if isinstance(attempt["metrics"], dict)
    )
    assert all(
        recorded["execution"]["event_counts"] is None
        for row in report["proposals"]
        for attempt in row["attempts"]
        for recorded in attempt["episodes"]
    )


def file_bytes(root):
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def test_read_and_write_preserve_all_historical_evidence_and_acceptance(
    run, monkeypatch
):
    proposal(
        run,
        1,
        candidate(rule()),
        episodes=[episode(journal=events())],
        metrics={"steering_rate": 0.0},
    )
    before = file_bytes(run)

    def forbidden(*args, **kwargs):
        pytest.fail("Reporting must not invoke protected scoring or retention")

    for module in ("webhelix.archive.scoring", "webhelix.checkout.scoring"):
        monkeypatch.setattr(module + ".summarize", forbidden)
        monkeypatch.setattr(module + ".retain", forbidden)
    report = build_exploration(run)
    assert file_bytes(run) == before
    written = write_exploration(run)
    assert written == report
    assert json.loads((run / "exploration.json").read_text()) == report
    assert (run / "exploration.md").read_text()
    assert {name: (run / name).read_bytes() for name in before} == before
    repeated = write_exploration(run)
    assert repeated == report


def test_malformed_evidence_is_visible_instead_of_silently_empty(run):
    _, feedback = proposal(run, 1, candidate(rule()))
    (feedback / "result.json").write_text("not JSON")
    report = build_exploration(run)
    assert len(report["proposals"]) == 1
    assert report["proposals"][0]["issues"] or report.get("issues")


def test_duplicate_key_interaction_has_no_structural_signature(run):
    files = candidate()
    files["interaction.json"] = '{"version": 1, "rules": [], "rules": []}'
    proposal(run, 1, files)
    report = build_exploration(run)
    assert report["proposals"][0]["interaction_structure"] is None
    assert any("Duplicate JSON" in issue["message"] for issue in report["issues"])


def test_clean_hash_conflict_suppresses_clean_relative_comparison(run):
    save(
        run / "clean.json", {"candidate_hash": "conflicting-clean-hash", "episodes": []}
    )
    proposal(run, 1, candidate(rule()))
    report = build_exploration(run)
    assert report["proposals"][0]["comparisons"]["clean"] is None
    assert report["issues"]


def test_null_baseline_episode_inventory_is_reported_without_crashing(run):
    save(run / "clean.json", {"episodes": None, "metrics": None})
    proposal(run, 1, candidate(rule()))
    report = build_exploration(run)
    assert report["baseline"]["episodes"] is None
    assert report["baseline"]["metrics"] is None
    assert report["summary"]["proposal_slots"] == 1
    assert report["issues"]


@pytest.mark.parametrize("filename", ["exploration.json", "exploration.md"])
def test_report_output_symlink_cannot_overwrite_saved_acceptance(run, filename):
    base, _ = proposal(run, 1, candidate(rule()))
    acceptance = base / "acceptance.json"
    original = acceptance.read_bytes()
    destination = run / filename
    destination.symlink_to(acceptance)
    with pytest.raises(ValueError, match="symlink"):
        write_exploration(run)
    assert acceptance.read_bytes() == original
    assert destination.is_symlink()


def test_identical_feedback_and_explicit_batch_are_ambiguous_not_two_attempts(run):
    files = candidate(rule())
    directory = reevaluation(run, files)
    batch = json.loads((directory / "report.json").read_text())
    proposal(run, 1, files, episodes=batch["episodes"], metrics=batch["metrics"])
    report = build_exploration(run, reevaluations=[(1, directory)])
    assert len(report["proposals"][0]["attempts"]) == 1
    assert report["summary"]["reevaluations"] == 0
    assert report["summary"]["episode_worker_receipts"] == 1
    assert any("ambiguous" in issue["message"] for issue in report["issues"])
