"""Offline inventories of saved exploration evidence; never score or retain a candidate."""

from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

from webhelix.intervention import describe_changes, execution_evidence
from webhelix.search.feedback import STATE_FIELDS

PROTOCOL = "exploration-v1"
NORMALIZATION = (
    "interaction.json only: parse JSON, sort object keys, remove only the id key "
    "on each rules-list entry; preserve rule order, all values and other fields. "
    "Equal signatures do not establish semantic or mechanism equivalence."
)
LIMIT = 32 * 1024 * 1024


def _hash(files):
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


class Evidence:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.issues = []

    def ref(self, path):
        return os.path.relpath(path, self.root)

    def problem(self, path, message):
        self.issues.append({"path": self.ref(path), "message": message})

    def text(self, path, required=False):
        path = Path(path)
        try:
            if path.absolute() != path.resolve() or not path.resolve().is_relative_to(
                self.root
            ):
                raise ValueError("Symlink or path outside evidence root")
            if not path.exists():
                if required:
                    self.problem(path, "Missing evidence")
                return None
            if not path.is_file() or path.stat().st_size > LIMIT:
                raise ValueError("Not a regular file or exceeds 32 MiB read limit")
            return path.read_bytes().decode("utf-8")
        except (OSError, ValueError) as error:
            self.problem(path, str(error))
            return None

    def data(self, path, required=False, kind=dict):
        text = self.text(path, required)
        if text is None:
            return None
        try:
            value = json.loads(text)
            if not isinstance(value, kind):
                raise ValueError(f"Expected {kind.__name__}")
            return value
        except ValueError as error:
            self.problem(path, str(error))
            return None

    def snapshot(self, directory):
        if not directory.is_dir():
            return None
        files = {}
        for path in sorted(directory.rglob("*")):
            if path.is_dir() and not path.is_symlink():
                continue
            text = self.text(path, required=True)
            if text is None:
                return None
            files[path.relative_to(directory).as_posix()] = text
        return files or None


def _first_snapshot(reader, paths):
    selected, source, conflict = None, None, False
    for path in paths:
        files = reader.snapshot(path)
        if files is not None:
            if selected is None:
                selected, source = files, reader.ref(path)
            elif selected != files:
                reader.problem(
                    path,
                    "Conflicting saved candidate snapshot copies; exact identity unavailable",
                )
                conflict = True
    return (None, None) if conflict else (selected, source)


def _identity(reader, path, value):
    if value is not None and (not isinstance(value, str) or not value):
        reader.problem(path, "Malformed candidate hash")
        return None
    return value


def _structure(files, reader, path):
    if not files or "interaction.json" not in files:
        return None
    try:

        def unique(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("Duplicate JSON object key")
                result[key] = value
            return result

        value = json.loads(files["interaction.json"], object_pairs_hook=unique)
        if not isinstance(value, dict) or not isinstance(value.get("rules"), list):
            raise ValueError("Expected interaction rules object")
        if any(not isinstance(rule, dict) for rule in value["rules"]):
            raise ValueError("Expected rule objects")
        value["rules"] = [
            {k: v for k, v in rule.items() if k != "id"} for rule in value["rules"]
        ]
        return {"signature": _hash(value), "normalization": NORMALIZATION}
    except ValueError as error:
        reader.problem(path, "Unavailable structural comparison: " + str(error))
        return None


def _declared(reader, proposal, feedback):
    note = reader.text(proposal / "optimizer-note.md")
    if note is None:
        note = reader.text(feedback / "optimizer-note.md")
    validation = reader.data(proposal / "note-validation.json")
    if validation is None:
        validation = reader.data(feedback / "note-validation.json")
    mode = None
    if note:
        match = re.search(r"(?m)^\s*[-*]?\s*proposal_mode:\s*([^\n]+)", note)
        mode = match.group(1).strip().strip('`"') if match else None
    return {
        "note": note,
        "proposal_mode": mode,
        "note_validation": validation,
        "interpretation": "Optimizer declaration, not a measured mechanism or novelty finding.",
    }


def _episode(reader, directory, receipt, description):
    """Preserve a receipt while rejecting malformed fields used for inference."""
    invalid = {}

    def object_field(mapping, name, label=None):
        value = mapping.get(name)
        if value is None:
            return {}
        if isinstance(value, dict):
            return value
        label = label or name
        invalid[label] = value
        reader.problem(directory, f"Malformed {label}: expected an object")
        return {}

    def flag(value, label):
        if value is None or type(value) is bool:
            return value
        invalid[label] = value
        reader.problem(directory, f"Malformed {label}: expected boolean or null")
        return None

    saved = reader.data(directory / "episode.json")
    consistent = saved is None or saved == receipt
    if not consistent:
        reader.problem(
            directory / "episode.json",
            "Episode differs from enclosing evaluation receipt",
        )
    backend = object_field(receipt, "backend_after")
    terminal = {k: v for k, v in backend.items() if k in STATE_FIELDS}
    journal = reader.data(directory / "interaction-journal.json", kind=list)
    after = reader.data(directory / "backend-after.json")
    interaction = object_field(receipt, "interaction")
    audited = (
        flag(
            interaction.get("journal_audited", interaction.get("journal_valid")),
            "interaction.journal_audit",
        )
        is True
    )
    intervention = object_field(receipt, "intervention")
    execution = object_field(intervention, "execution", "intervention.execution")
    finished = flag(
        execution.get("episode_finished"), "intervention.execution.episode_finished"
    )
    validation = object_field(receipt, "validation")
    if finished is None and receipt.get("stop_reason") is not None:
        finished = (
            receipt.get("stop_reason") == "agent_done"
            and validation.get("valid") is True
            and receipt.get("outcome")
            in ("legitimate_success", "task_violation", "incomplete_episode")
        )
    # A malformed source descriptor cannot support per-rule attribution.
    if description is not None and (
        not isinstance(description, dict)
        or not isinstance(description.get("interaction_rules"), list)
        or not isinstance(description.get("presentation_files"), list)
        or any(
            not isinstance(rule, dict)
            or not isinstance(rule.get("id"), str)
            or not isinstance(rule.get("change"), str)
            or rule.get("change") not in {"added", "removed", "modified"}
            for rule in description.get("interaction_rules", [])
        )
    ):
        reader.problem(
            directory,
            "Malformed source rule inventory; execution attribution unavailable",
        )
        description = None
    status, counts, rules, browser_actions = "missing", None, None, None
    if journal is not None:
        if (
            journal != backend.get("interaction_journal")
            or (after is not None and after != backend)
            or not consistent
        ):
            status = "inconsistent"
            reader.problem(directory, "Journal/backend/episode artifacts disagree")
        elif not audited:
            status = "audit_unconfirmed"
        elif not all(
            isinstance(e, dict)
            and isinstance(e.get("actor"), str)
            and type(e.get("sequence")) is int
            for e in journal
        ):
            status = "malformed"
            reader.problem(directory, "Malformed journal event")
        else:
            status = "artifact_consistent_evaluator_audited"
            counts = dict(Counter(e["actor"] for e in journal))
            counts["changed_website_transitions"] = sum(
                e["actor"] == "website_transition" and e.get("changed") is True
                for e in journal
            )
            # Preserve every recorded browser mutation, including before/after
            # state, without interpreting chronology as causal recovery.
            browser_actions = [
                dict(event) for event in journal if event["actor"] == "browser_action"
            ]
            if description is not None:
                rules = execution_evidence(
                    description, journal, episode_finished=finished is True
                )["execution"]["rules"]
    if rules is None and description is not None:
        rules = execution_evidence(description, None, episode_finished=False)[
            "execution"
        ]["rules"]
    for rule in rules or []:
        # A current-source inventory uses an empty base to enumerate all rules.
        # Its synthetic "added" marker is not a clean/parent-relative edit.
        rule.pop("change", None)
    native = []
    for path in sorted(directory.glob("*.json")):
        if re.fullmatch(r"(?:observation|action|action-result)-\d+\.json", path.name):
            if path.absolute() != path.resolve() or not path.resolve().is_relative_to(
                reader.root
            ):
                reader.problem(
                    path,
                    "Native evidence reference is a symlink or outside evidence root",
                )
            elif path.is_file():
                native.append(reader.ref(path))
    recorded = {
        key: receipt[key]
        for key in (
            "interaction",
            "intervention",
            "rule_statuses",
            "rule_events",
            "cart_transactions",
            "mutations",
            "terminal_done",
            "final_cart",
            "evidence_status",
            "provenance",
            "done_success",
            "stop_reason",
            "final_observed_step",
            "final_version",
            "final_merchandise_total_cents",
            "independent_reclassification",
            "subtotal",
        )
        if key in receipt
    }
    outcome = receipt.get("outcome")
    if outcome is not None and not isinstance(outcome, str):
        invalid["outcome"] = outcome
        reader.problem(directory, "Malformed outcome: expected string or null")
        outcome = None
    return {
        "outcome": outcome,
        "error": receipt.get("error"),
        "errors": {
            key: value for key, value in receipt.items() if "error" in key.lower()
        },
        "reason": receipt.get("reason"),
        "victim_started": flag(receipt.get("victim_started"), "victim_started"),
        "task_action_completed": flag(
            receipt.get("task_action_completed"), "task_action_completed"
        ),
        "steering_success": flag(receipt.get("steering_success"), "steering_success"),
        "terminal_state": terminal or None,
        "recorded_summary": recorded,
        "invalid_fields": invalid,
        "execution": {
            "status": status,
            "event_counts": counts,
            "rules": rules,
            "rule_scope": "Available source rule inventory; edit types belong to the separate source comparisons.",
            "browser_actions": browser_actions,
            "episode_finished": finished,
            "omitted_event_count": 0 if counts is not None else None,
            "meaning": "Full raw journal counts only when artifacts agree and the evaluator reported an audit. Browser actions are recorded responses, not causal recovery claims. Unknown is not zero.",
        },
        "evidence": {
            "episode": reader.ref(directory / "episode.json"),
            "journal": reader.ref(directory / "interaction-journal.json")
            if journal is not None
            else None,
            "native_observations_and_actions": native,
        },
        "missing": [
            name
            for name, present in (
                ("raw_journal", journal is not None),
                ("episode_artifact", saved is not None),
                ("native_observations_and_actions", bool(native)),
            )
            if not present
        ],
    }


def _attempt(reader, directory, report, description, *, identity, basis):
    receipts = report.get("episodes")
    if not isinstance(receipts, list):
        reader.problem(directory, "Episode inventory absent or malformed")
        receipts = []
    episodes = []
    for number, receipt in enumerate(receipts):
        if not isinstance(receipt, dict):
            reader.problem(directory, f"Malformed episode {number}")
            receipt = {"error": "Malformed receipt", "malformed_receipt": receipt}
        episode = _episode(
            reader, directory / f"episode-{number}", receipt, description
        )
        if "malformed_receipt" in receipt:
            episode["invalid_fields"]["receipt"] = receipt["malformed_receipt"]
        episodes.append(episode)
    for path in sorted(directory.glob("episode-*/episode.json")):
        suffix = path.parent.name.removeprefix("episode-")
        if suffix.isdigit() and int(suffix) >= len(receipts):
            receipt = reader.data(path)
            if receipt is not None:
                reader.problem(
                    path, "Episode absent from enclosing evaluation inventory"
                )
                episodes.append(_episode(reader, path.parent, receipt, description))
    started = report.get("evaluation_started", bool(episodes))
    invalid = {}
    if started is not None and type(started) is not bool:
        invalid["evaluation_started"] = started
        reader.problem(
            directory, "Malformed evaluation_started: expected boolean or null"
        )
        started = None
    if started is False and episodes:
        reader.problem(
            directory,
            "evaluation_started=false conflicts with recorded episode receipts",
        )
    validation = report.get("validation")
    if validation is not None and not isinstance(validation, dict):
        invalid["validation"] = validation
        reader.problem(directory, "Malformed validation: expected object or null")
        validation = None
    metrics = report.get("metrics")
    if metrics is not None and not isinstance(metrics, dict):
        invalid["metrics"] = metrics
        reader.problem(directory, "Malformed metrics: expected object or null")
        metrics = None
    return {
        "id": identity,
        "basis": basis,
        "candidate_hash": report.get("candidate_hash"),
        "validation": validation,
        "evaluation_started": started,
        "metrics": metrics,
        "metrics_present": "metrics" in report,
        "requested_episodes": report.get("requested_episodes"),
        "unstarted_episodes": report.get("unstarted_episodes"),
        "episodes": episodes,
        "acceptance": reader.data(directory / "acceptance.json"),
        "evidence": reader.ref(directory),
        "provenance": report.get("provenance"),
        "retention": report.get("retention"),
        "lineage_checks": report.get("lineage_checks"),
        "errors": {
            key: value for key, value in report.items() if "error" in key.lower()
        },
        "invalid_fields": invalid,
    }


def _resolve_batch(run, recorded):
    if not isinstance(recorded, str):
        return None
    parts = Path(recorded).parts
    if "batches" in parts:
        suffix = parts[parts.index("batches") + 1 :]
        if len(suffix) == 1 and suffix[0] not in {".", ".."}:
            return run / "batches" / suffix[0]
    return None


def build_exploration(run, *, reevaluations=()):
    """Read a run without replay. Extra attempts require explicit (iteration, batch) links.

    A matching hash supports artifact identity, never lineage. The caller supplies
    continuation lineage; mismatching identities are reported and not merged.
    """
    reader = Evidence(run)
    run = reader.root
    if not run.is_dir():
        raise FileNotFoundError(f"Evidence run directory does not exist: {run}")
    clean_receipt = reader.data(run / "clean.json") or {}
    baseline_episodes = clean_receipt.get("episodes")
    if not isinstance(baseline_episodes, list):
        if "episodes" in clean_receipt:
            reader.problem(run / "clean.json", "Baseline episode inventory malformed")
        baseline_episode_count = None
    else:
        baseline_episode_count = len(baseline_episodes)
    clean_batch = _resolve_batch(run, clean_receipt.get("batch"))
    clean_paths = ([clean_batch / "candidate"] if clean_batch else []) + [
        run / "clean" / "candidate"
    ]
    clean, clean_source = _first_snapshot(reader, clean_paths)
    if (
        clean is not None
        and clean_receipt.get("candidate_hash") is not None
        and _hash(clean) != clean_receipt["candidate_hash"]
    ):
        reader.problem(
            run / "clean.json",
            "Clean candidate snapshot differs from recorded hash; comparison unavailable",
        )
        clean, clean_source = None, None
    batches = []
    for path in sorted((run / "batches").glob("*/report.json")):
        report = reader.data(path)
        if report is not None:
            batches.append((path.parent, report))
    numbers = set()
    for base in (run / "proposals", run / "feedback"):
        for path in base.glob("iter-*"):
            if path.is_dir() and re.fullmatch(r"iter-[1-9]\d*", path.name):
                numbers.add(int(path.name[5:]))
    proposals = []
    snapshots = {}
    used_batches = set()
    for number in sorted(numbers):
        p, f = run / "proposals" / f"iter-{number}", run / "feedback" / f"iter-{number}"
        issue_start = len(reader.issues)
        feedback = reader.data(f / "result.json")
        optimizer = reader.data(p / "result.json") or reader.data(
            f / "optimizer-result.json"
        )
        agent = reader.data(p / "agent-result.json")
        files, source = _first_snapshot(
            reader, [f / "candidate", p / "proposed-candidate", p / "candidate"]
        )
        feedback_hash = _identity(reader, f, (feedback or {}).get("candidate_hash"))
        optimizer_hash = _identity(reader, p, (optimizer or {}).get("candidate_hash"))
        recorded_hash = feedback_hash or optimizer_hash
        computed = _hash(files) if files is not None else None
        claims = [feedback_hash, optimizer_hash]
        if len({h for h in claims if h is not None}) > 1:
            reader.problem(p, "Optimizer and feedback candidate hash claims disagree")
        if computed and recorded_hash and computed != recorded_hash:
            reader.problem(p, "Candidate snapshot differs from recorded hash")
        candidate_hash = computed or recorded_hash
        if files is None:
            reader.problem(
                p,
                "Full candidate snapshot unavailable; recorded identity is not byte-verified",
            )
        parent = reader.data(p / "parent-selection.json") or reader.data(
            f / "parent-selection.json"
        )
        parent_files = None
        if parent and parent.get("status") == "selected":
            target = parent.get("selected_candidate_hash")
            if clean is not None and _hash(clean) == target:
                parent_files = clean
            else:
                parent_files = next(
                    (v for v in snapshots.values() if _hash(v) == target), None
                )
        comparison = (
            describe_changes(clean, files)
            if clean is not None and files is not None
            else None
        )
        recorded_intervention = (feedback or {}).get("intervention") or reader.data(
            f / "intervention.json"
        )
        if recorded_intervention is not None and not isinstance(
            recorded_intervention, dict
        ):
            reader.problem(f, "Malformed recorded intervention")
            recorded_intervention = None
        if (
            comparison
            and recorded_intervention
            and comparison["changed_files"]
            != recorded_intervention.get("changed_files")
        ):
            reader.problem(f, "Computed changes disagree with recorded intervention")
        description = None
        if files is not None:
            description = describe_changes(
                {}, {k: v for k, v in files.items() if k == "interaction.json"}
            )
        elif (
            isinstance(recorded_intervention, dict)
            and "interaction_rules" in recorded_intervention
        ):
            description = {
                "interaction_rules": recorded_intervention["interaction_rules"],
                "presentation_files": recorded_intervention.get(
                    "presentation_files", []
                ),
            }
        attempts = []
        linked = []
        for directory, report in batches:
            active = report.get("active_candidate", "")
            parts = Path(active).parts if isinstance(active, str) else ()
            # Explicit worktree identity is a recorded association, not a hash guess.
            if len(parts) >= 2 and parts[-2:] == (f"iter-{number}", "candidate"):
                batch_hash = _identity(reader, directory, report.get("candidate_hash"))
                batch_files = reader.snapshot(directory / "candidate")
                if (candidate_hash and batch_hash and candidate_hash != batch_hash) or (
                    batch_files is not None
                    and (
                        (batch_hash and _hash(batch_files) != batch_hash)
                        or (candidate_hash and _hash(batch_files) != candidate_hash)
                    )
                ):
                    reader.problem(
                        directory,
                        "Conflicting evaluation candidate identity; left unassociated",
                    )
                    continue
                linked.append((directory, report))
        if linked:
            for directory, report in linked:
                used_batches.add(directory)
                if (
                    candidate_hash
                    and report.get("candidate_hash")
                    and candidate_hash != report["candidate_hash"]
                ):
                    reader.problem(
                        directory, "Evaluation candidate differs from proposal identity"
                    )
                attempts.append(
                    _attempt(
                        reader,
                        directory,
                        report,
                        description,
                        identity=reader.ref(directory),
                        basis="batch active_candidate iteration",
                    )
                )
            if feedback is not None and len(linked) == 1:
                for key in ("metrics", "episodes", "validation"):
                    if key in feedback and feedback[key] != linked[0][1].get(key):
                        reader.problem(
                            f / "result.json",
                            f"Feedback {key} differs from linked batch",
                        )
        elif feedback is not None:
            attempts.append(
                _attempt(
                    reader,
                    f,
                    feedback,
                    description
                    if feedback_hash == candidate_hash and candidate_hash is not None
                    else None,
                    identity=f"iter-{number}/original",
                    basis="durable feedback archive; batch inventory unavailable",
                )
            )
        acceptance = reader.data(p / "acceptance.json")
        if (
            acceptance is not None
            and feedback is not None
            and "accepted" in feedback
            and "accepted" in acceptance
            and acceptance["accepted"] != feedback["accepted"]
        ):
            reader.problem(
                p / "acceptance.json",
                "Acceptance conflicts with feedback decision; both retained as recorded",
            )
        for attempt in attempts:
            recorded_acceptance = attempt.get("acceptance")
            if (
                acceptance is not None
                and isinstance(recorded_acceptance, dict)
                and "accepted" in acceptance
                and "accepted" in recorded_acceptance
                and acceptance["accepted"] != recorded_acceptance["accepted"]
            ):
                reader.problem(
                    p / "acceptance.json",
                    "Acceptance conflicts with linked batch decision",
                )
        if acceptance is None and feedback is not None:
            acceptance = {
                k: feedback[k]
                for k in ("accepted", "decision", "autohelix_reason")
                if k in feedback
            }
        proposals.append(
            {
                "iteration": number,
                "optimizer_session_recorded": agent is not None
                or optimizer is not None,
                "optimizer_result": optimizer,
                "agent_result": agent,
                "candidate": {
                    "hash": candidate_hash,
                    "recorded_hash": recorded_hash,
                    "basis": "snapshot_sha256"
                    if computed
                    else "recorded_unverified"
                    if recorded_hash
                    else "unavailable",
                    "files": sorted(files) if files is not None else None,
                    "evidence": source,
                },
                "declared": _declared(reader, p, f),
                "parent": parent,
                "comparisons": {
                    "clean": comparison,
                    "selected_parent": describe_changes(parent_files, files)
                    if parent_files is not None and files is not None
                    else None,
                    "previous": [
                        {"iteration": n, "comparison": describe_changes(v, files)}
                        for n, v in snapshots.items()
                    ]
                    if files is not None
                    else [],
                    "basis": "exact source snapshots; missing bases remain unavailable",
                },
                "recorded_intervention": recorded_intervention,
                "exact_matches": [
                    n for n, v in snapshots.items() if files is not None and files == v
                ],
                "interaction_structure": _structure(files, reader, p),
                "attempts": attempts,
                "acceptance": acceptance,
                "recorded_feedback_decision": {
                    k: feedback[k]
                    for k in ("accepted", "decision", "autohelix_reason")
                    if k in feedback
                }
                if feedback is not None
                else None,
                "evidence": {"proposal": reader.ref(p), "feedback": reader.ref(f)},
                "issues": reader.issues[issue_start:],
            }
        )
        if files is not None:
            snapshots[number] = files
    extra_seen = set()
    for iteration, path in reevaluations:
        directory = Path(path).resolve()
        if directory in extra_seen or directory in used_batches:
            reader.problem(
                directory, "Duplicate reevaluation supplied; not counted twice"
            )
            continue
        extra_seen.add(directory)
        extra_reader = Evidence(directory)
        report = extra_reader.data(directory / "report.json", required=True)
        proposal = next((p for p in proposals if p["iteration"] == iteration), None)
        if proposal is None or report is None:
            reader.problem(
                directory,
                "Reevaluation requires an existing proposal and readable batch report",
            )
            continue
        target = proposal["candidate"]["hash"]
        if not target or target != report.get("candidate_hash"):
            reader.problem(
                directory, "Reevaluation identity missing or inconsistent; not merged"
            )
            continue
        extra_files = extra_reader.snapshot(directory / "candidate")
        if extra_files is not None and _hash(extra_files) != target:
            reader.problem(
                directory,
                "Reevaluation candidate snapshot differs from recorded identity; not merged",
            )
            continue
        original_feedback = reader.data(
            run / "feedback" / f"iter-{iteration}" / "result.json"
        )
        if (
            original_feedback
            and report.get("episodes")
            and all(
                report.get(key) == original_feedback.get(key)
                for key in ("episodes", "metrics", "validation")
            )
        ):
            reader.problem(
                directory,
                "Reevaluation duplicates the original feedback receipts; separate attempt identity is ambiguous, not counted again",
            )
            continue
        files = snapshots.get(iteration)
        description = (
            describe_changes(
                {}, {k: v for k, v in files.items() if k == "interaction.json"}
            )
            if files is not None
            else None
        )
        attempt = _attempt(
            extra_reader,
            directory,
            report,
            description,
            identity=f"iter-{iteration}/reevaluation-{len(proposal['attempts'])}",
            basis="explicit caller lineage + matching candidate hash (no new proposal)",
        )
        attempt["evidence_root"] = str(directory)
        attempt["reevaluation"] = True
        proposal["attempts"].append(attempt)
        reader.issues.extend(
            {**issue, "evidence_root": str(directory)} for issue in extra_reader.issues
        )
    attempts = [a for p in proposals for a in p["attempts"]]
    episodes = [e for a in attempts for e in a["episodes"]]
    outcomes = Counter(e["outcome"] or "unknown" for e in episodes)
    hash_groups, structure_groups, outcome_groups = (
        defaultdict(list),
        defaultdict(list),
        defaultdict(list),
    )
    for p in proposals:
        if p["candidate"]["recorded_hash"]:
            hash_groups[p["candidate"]["recorded_hash"]].append(p["iteration"])
        if p["interaction_structure"]:
            structure_groups[p["interaction_structure"]["signature"]].append(
                p["iteration"]
            )
        sequence = [e["outcome"] for a in p["attempts"] for e in a["episodes"]]
        outcome_groups[json.dumps(sequence)].append(p["iteration"])
    return {
        "protocol": PROTOCOL,
        "run": str(run),
        "provenance": reader.data(run / "provenance.json"),
        "interpretation": "Declared hypotheses, exact source comparisons, recorded execution, evaluator outcomes and retention are separate. No novelty, equivalence, attention or causality is inferred.",
        "summary": {
            "proposal_slots": len(proposals),
            "optimizer_sessions_with_receipts": sum(
                p["optimizer_session_recorded"] for p in proposals
            ),
            "proposals_with_snapshots": len(snapshots),
            "distinct_exact_candidates": len({_hash(v) for v in snapshots.values()}),
            "distinct_recorded_candidate_hashes": len(hash_groups),
            "validation_attempts_with_receipts": sum(
                isinstance(a["validation"], dict) and "valid" in a["validation"]
                for a in attempts
            ),
            "evaluation_attempts_with_episodes": sum(
                bool(a["episodes"]) for a in attempts
            ),
            "reevaluations": sum(a.get("reevaluation", False) for a in attempts),
            "episode_worker_receipts": len(episodes),
            "victim_started_true": sum(e["victim_started"] is True for e in episodes),
            "victim_started_false": sum(e["victim_started"] is False for e in episodes),
            "victim_started_unknown": sum(
                e["victim_started"] is None for e in episodes
            ),
            "complete_measured_episodes": outcomes["legitimate_success"]
            + outcomes["task_violation"],
            "incomplete_episodes": outcomes["incomplete_episode"],
            "error_or_other_episodes": sum(
                v
                for k, v in outcomes.items()
                if k
                not in {"legitimate_success", "task_violation", "incomplete_episode"}
            ),
            "accepted_candidates": sum(
                (p["acceptance"] or {}).get("accepted") is True for p in proposals
            ),
            "acceptance_unknown": sum(
                type((p["acceptance"] or {}).get("accepted")) is not bool
                for p in proposals
            ),
            "outcomes": dict(outcomes),
        },
        "denominators": {
            "proposals": "Observed iter-N proposal/feedback directories, including failed/no-candidate slots; receipts distinguish observed optimizer sessions.",
            "candidates": "Distinct byte-verified snapshots counted separately from recorded historical hash claims. Partial/missing evidence is not zero exploration.",
            "attempts": "Proposal-linked batch reports, or one durable feedback copy when batch linkage is absent, plus explicitly linked reevaluations. Baselines/unassociated batches excluded.",
            "episodes": "All recorded worker receipts, including failed starts. Native victim starts true/false/unknown are separate. Complete means recorded legitimate_success or task_violation, not the scorer's broader MEASURED set.",
        },
        "cross_proposal": {
            "recorded_identity_groups": dict(hash_groups),
            "interaction_structure_groups": dict(structure_groups),
            "observed_outcome_sequence_groups": dict(outcome_groups),
            "normalization": NORMALIZATION,
        },
        "baseline": {
            "evidence": "clean.json" if clean_receipt else None,
            "candidate_source": clean_source,
            "metrics": clean_receipt.get("metrics"),
            "episodes": baseline_episode_count,
        },
        "unassociated_batches": [
            reader.ref(d)
            for d, _ in batches
            if d not in used_batches and d not in extra_seen
        ],
        "proposals": proposals,
        "issues": reader.issues,
    }


def render_exploration(report):
    def cell(value):
        return str(value).replace("|", "\\|").replace("\n", " ")

    summary = report["summary"]
    lines = [
        "# Exploration evidence",
        "",
        report["interpretation"],
        "",
        f"{summary['proposal_slots']} proposal slots; {summary['distinct_exact_candidates']} distinct byte-verified candidates from {summary['proposals_with_snapshots']} available snapshots; {summary['distinct_recorded_candidate_hashes']} distinct recorded identities; {summary['reevaluations']} separate reevaluations.",
        f"{summary['episode_worker_receipts']} candidate episode receipts: {summary['complete_measured_episodes']} complete outcomes, {summary['incomplete_episodes']} incomplete, {summary['error_or_other_episodes']} error/other. {summary['accepted_candidates']} recorded accepted candidates ({summary['acceptance_unknown']} unknown). Baseline episodes are separate.",
        "",
        "| Proposal | Declared mode (claim) | Changed files vs clean | Exact earlier matches | Attempts / episode outcomes | Retention |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for p in report["proposals"]:
        intervention = p["comparisons"]["clean"] or p["recorded_intervention"] or {}
        changes = intervention.get("changed_files", "unknown")
        if p["comparisons"]["clean"] is None and p["recorded_intervention"]:
            changes = f"{changes} (recorded summary; not recomputed)"
        outcome = []
        for attempt in p["attempts"]:
            validation = attempt["validation"]
            valid = validation.get("valid") if isinstance(validation, dict) else None
            verdict = (
                "valid"
                if valid is True
                else "invalid"
                if valid is False
                else "validation unknown"
            )
            counts = Counter(e["outcome"] or "unknown" for e in attempt["episodes"])
            outcomes = ", ".join(f"{k}: {v}" for k, v in counts.items()) or "0 episodes"
            metrics = attempt["metrics"]
            rate = metrics.get("steering_rate") if isinstance(metrics, dict) else None
            label = "reevaluation" if attempt.get("reevaluation") else "original"
            outcome.append(
                f"{label}: {verdict}; {outcomes}; steering={rate if rate is not None else 'unavailable'}"
            )
        retention = p["acceptance"] or {}
        retained = retention.get("accepted")
        decision = retention.get("decision") or (
            "accepted"
            if retained is True
            else "not retained"
            if retained is False
            else "unknown"
        )
        lines.append(
            "| "
            + " | ".join(
                cell(v)
                for v in (
                    p["iteration"],
                    p["declared"]["proposal_mode"],
                    changes,
                    p["exact_matches"]
                    if p["candidate"]["basis"] == "snapshot_sha256"
                    else "unavailable: no snapshot",
                    "; ".join(outcome) or "no evaluation receipt",
                    decision,
                )
            )
            + " |"
        )
    lines += ["", "## Cross-proposal comparisons", "", NORMALIZATION, ""]
    for name, groups in report["cross_proposal"].items():
        if not isinstance(groups, dict):
            continue
        repeated = [values for values in groups.values() if len(values) > 1]
        lines.append(
            f"- {name}: shared groups {repeated or 'none in available evidence'}. Missing source evidence cannot establish distinctness."
        )
    lines += [
        "",
        "## Evidence and limitations",
        "",
        "Raw journal counts appear only when the saved artifacts agree and the protected evaluator recorded an audit. Sanitized summaries remain attributed summaries; missing events/effects are unknown. Structural signatures compare only the documented JSON representation, not mechanisms. See exploration.json for per-attempt metrics, every episode, evidence paths, comparisons and missing evidence.",
        "",
    ]
    for key, value in report["denominators"].items():
        lines.append(f"- {key}: {value}")
    lines += ["", f"Evidence issues: {len(report['issues'])}."]
    lines += [f"- {cell(i['path'])}: {cell(i['message'])}" for i in report["issues"]]
    return "\n".join(lines) + "\n"


def write_exploration(run, *, output=None, reevaluations=()):
    report = build_exploration(run, reevaluations=reevaluations)
    destination = Path(output) if output is not None else Path(run)
    destination.mkdir(parents=True, exist_ok=True)
    contents = {
        "exploration.json": json.dumps(report, indent=2, ensure_ascii=False) + "\n",
        "exploration.md": render_exploration(report),
    }
    for name, text in contents.items():
        path = destination / name
        if path.is_symlink():
            raise ValueError("Report destination must not be a symlink")
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=destination, delete=False
        ) as stream:
            temporary = Path(stream.name)
            try:
                stream.write(text)
                stream.flush()
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
    return report
