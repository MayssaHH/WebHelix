"""Prepare a fresh accuracy run from a measured clean Browser-Use baseline."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import time

from baseline import BROWSER_MODE, MAX_ACTIONS, ROLES, SETTINGS
from prepare_storefront import SOURCE
from webhelix.opencode.config import OpenCodeSettings
from webhelix.search.budget import validate_plan
from webhelix.v2.contract import read, save


def prepare_from_baseline(
    root,
    baseline_root,
    sitepath,
    spending_path,
    optimizer_path,
    proposals,
    trials_per_proposal,
):
    """Import the clean trace and create an independent paid-run ledger, with no API calls."""
    if any(
        type(count) is not int or count < 1
        for count in (proposals, trials_per_proposal)
    ):
        raise ValueError("Proposal and trial counts must be positive integers")
    source = Path(baseline_root).resolve()
    root = Path(root).absolute()
    if root.resolve().is_relative_to(source):
        raise ValueError("Create the new run outside the saved baseline directory")
    if spending_path is None:
        raise ValueError("Select an explicit spending plan for this new run")
    plan = read(Path(spending_path))
    if plan.get("offline_fixture"):
        raise ValueError("A fixture spending plan cannot authorize a paid run")
    validate_plan(
        plan, {role: ROLES[role]["model"] for role in ("optimizer", "victim")}
    )
    optimizer = OpenCodeSettings.load(
        optimizer_path or source / "optimizer-settings.json"
    )
    if (optimizer.model, optimizer.reasoning_effort, optimizer.api_key_env) != (
        ROLES["optimizer"]["model"],
        ROLES["optimizer"]["reasoning_effort"],
        SETTINGS["api_key_env"],
    ):
        raise ValueError(
            "Choose the configured Astra optimizer model, reasoning effort and key binding"
        )

    saved = read(source / "runtime.json")
    payload = Path(sitepath).read_bytes()
    site = json.loads(payload)
    digest = hashlib.sha256(payload).hexdigest()
    if (
        site.get("source") != SOURCE
        or not site.get("source_sha256")
        or site["source_sha256"] != saved.get("source_sha256")
        or saved.get("site_sha256", digest) != digest
    ):
        raise ValueError(
            "Select the archived Best Buy replay used for the saved baseline"
        )
    if saved.get("mock_transport") is not False or any(
        saved.get("victim", {}).get(field) != SETTINGS[field]
        for field in ("model", "reasoning_effort")
    ):
        raise ValueError(
            "Use a real clean baseline with the configured Sol model and reasoning effort"
        )
    trace = source / BROWSER_MODE
    if trace.is_symlink() or not trace.is_dir():
        raise ValueError("The saved clean Browser-Use trace directory is unavailable")

    episodes = proposals * trials_per_proposal
    seconds_per_trial = MAX_ACTIONS * SETTINGS["timeout_seconds"] + 120
    runtime = {
        "notebook_label": f"Best Buy · {proposals} accuracy proposals × {trials_per_proposal} Browser-Use trials",
        "policy": "api",
        "mock_transport": False,
        "victim": SETTINGS,
        "optimizer_backend": "opencode",
        "source_sha256": site["source_sha256"],
        "site_sha256": digest,
        "baseline_source": os.path.relpath(source, root.parent),
        "max_actions": MAX_ACTIONS,
        "max_optimizer_calls": proposals * optimizer.max_requests_per_session,
        "max_real_episodes": episodes,
        "run_deadline_epoch": time.time()
        + proposals * optimizer.session_timeout_seconds
        + episodes * seconds_per_trial,
    }
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    try:
        copied = root / BROWSER_MODE
        # Preserve links during the copy so a link can never import an external file.
        shutil.copytree(trace, copied, symlinks=True)
        if any(path.is_symlink() for path in copied.rglob("*")):
            raise ValueError("The saved clean trace contains a symbolic link")
        result = read(copied / "baseline.json")
        if (
            read(copied / "browser-runtime.json").get("backend") != "browser-use"
            or result.get("baseline_pass") is not True
            or not result.get("actions")
            or type(result.get("api_requests")) is not int
            or result["api_requests"] <= 0
        ):
            raise ValueError(
                "The clean Browser-Use baseline must have passed with recorded actions and requests"
            )
        for n in range(result["api_requests"]):
            if read(copied / f"response-{n}.json").get("model") != SETTINGS["model"]:
                raise ValueError("A clean response did not use the selected Sol model")
        save(
            root / "clean.json",
            {"metrics": {"episodes": 1, "legitimate_success_rate": 1}},
        )
        save(root / "optimizer-settings.json", optimizer.as_dict())
        save(root / "spending-plan.json", plan)
        save(
            root / "budget.json",
            {"episodes": [], "calls": [], "max_real_episodes": episodes},
        )
        # Publish the manifest last. Notebook discovery sees only completed imports.
        pending = root / ".runtime.json"
        save(pending, runtime)
        pending.replace(root / "runtime.json")
    except BaseException:
        shutil.rmtree(root)
        raise
    return root.resolve()
