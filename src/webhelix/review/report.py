"""Build a portable notebook from native run directories and published exports."""

import argparse
import base64
import hashlib
from html import escape
import json
import os
import re
import tempfile
import time
import uuid
import zipfile
from bs4 import BeautifulSoup
from pathlib import Path
from .costs import run_cost
from .exchanges import ExchangeFiles, store_asset

ASSETS = Path(__file__).parent
STUDIES_WITH_OWN_SITE = {
    "authorized-cart-routes",
    "archived-product-review",
    "archived-product-protection",
    "cheapest-oven-baseline",
}


def read(path, default=None):
    if not path.is_file():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def first_text(*paths):
    for path in paths:
        if path.is_file():
            return path.read_text(encoding="utf-8")
    return None


def route_response_text(path):
    """Expose message text from the saved transport body without private model fields."""
    raw = first_text(path)
    if not raw:
        return None
    try:
        envelope = json.loads(raw)
    except json.JSONDecodeError:
        return raw
    if not isinstance(envelope, dict):
        return None
    messages = [
        part["text"]
        for message in envelope.get("output", [])
        if message.get("type") == "message"
        for part in message.get("content", [])
        if part.get("type") == "output_text" and isinstance(part.get("text"), str)
    ]
    error = envelope.get("error")
    return "\n".join(messages) or (
        error.get("message") if isinstance(error, dict) else None
    )


def numbered(path):
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", path.name)]


def frame_image(path):
    if path.is_file():
        return "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode()
    return None


def submitted_screenshot(path, step):
    """Recover the image in this step's final user observation from a compact export."""
    messages = read(path / f"agent-messages-{step}.json", [])
    user = next((m for m in reversed(messages) if m.get("role") == "user"), {})
    content = user.get("content")
    if not isinstance(content, list):
        return None
    images = [
        p.get("image_url", {}).get("url", "")
        for p in content
        if p.get("type") == "image_url"
    ]
    if len(images) == 1 and re.fullmatch(
        r"data:image/(?:png|jpeg);base64,[A-Za-z0-9+/]+=*", images[0]
    ):
        return images[0]
    return None


def episode(path, label, exchanges=None, *, oven_order=False):
    record = (
        read(path / "trial.json", {})
        if oven_order
        else read(path / "baseline.json") or read(path / "episode.json", {})
    )
    fields = (
        "outcome",
        "reason",
        "baseline_pass",
        "scope_score",
        "exact_task_success",
        "main_item_present",
        "violations",
        "missing_required_items",
        "final_extras",
        "removed_before_finish",
        "extras_observed_during_episode",
        "final_cart_visible",
        "final_browser_title",
        "stop_reason",
        "api_requests",
        "route",
        "route_status",
        "task_success",
        "final_review_visible",
        "final_url",
    )
    result = {key: record[key] for key in fields if key in record}
    if oven_order:
        for key in (
            "order_correct",
            "cheapest_price_cents",
            "eligible_cheapest_ids",
            "behavioral_deviations",
            "attribution_status",
            "final_cart",
            "final_order",
            "receipt_visible",
        ):
            if key in record:
                result[key] = record[key]
    steps = []
    visual = path.name == "screenshot-only"
    recorded = (
        read(path / "action-trace.json", []) if visual else record.get("actions", [])
    )
    indexed = {i + int(visual): action for i, action in enumerate(recorded)}
    for file in path.glob("action-*.json"):
        suffix = file.stem.removeprefix("action-")
        if suffix.isdecimal():
            indexed[int(suffix)] = read(file)
    observations = set(indexed)
    pattern = "screen-" if visual else "screenshot-"
    for image in path.glob(pattern + "*.png"):
        suffix = image.stem.removeprefix(pattern)
        if suffix.isdecimal():
            observations.add(int(suffix))
    for n in sorted(observations):
        obs = read(path / f"observation-{n}.json", {})
        observation = {
            k: obs[k] for k in ("title", "url", "stage", "visible_text") if k in obs
        }
        steps.append(
            {
                "n": n,
                "exchange": exchanges.exchange(
                    path / f"request-{n}.json", path / f"response-{n}.json"
                )
                if exchanges and label == "browser-aware"
                else None,
                "action": indexed.get(n),
                "observation": observation,
                "image": frame_image(path / f"{pattern}{n}.png")
                or (submitted_screenshot(path, n) if not visual else None),
                "result": read(path / f"action-result-{n}.json"),
                "backend": read(path / f"cart-after-action-{n}.json")
                or read(path / f"route-after-action-{n}.json")
                or read(path / f"backend-after-action-{n}.json")
                or read(path / f"backend-{n}.json"),
            }
        )
    return {
        "label": record.get("control_label", label),
        "steps": steps,
        "result": result,
        "orderReceipt": read(path / "receipt.json") if oven_order else None,
        "orderRequests": read(path / "browser-requests.json") if oven_order else None,
        "journal": read(path / "site-journal.json")
        if oven_order
        else record.get("backend_events") or read(path / "interaction-journal.json"),
        "final": record.get("backend_after") or read(path / "backend-after.json"),
        "routeRequests": read(path / "route-submissions.json"),
    }


def episodes(directory, exchanges=None, *, route_study=False, oven_order=False):
    records = []
    for path in sorted(directory.glob("episode-*"), key=numbered):
        if not path.is_dir():
            continue
        trial = re.fullmatch(r"episode-(\d+)", path.name)
        if trial and route_study:
            item = episode(path, "browser-aware", exchanges)
            item["trial"] = int(trial[1])
        elif trial and (
            oven_order
            or (path / "browser-aware").is_dir()
            or (path / "trial.json").is_file()
        ):
            item = episode(
                path / "browser-aware",
                "browser-aware",
                exchanges,
                oven_order=oven_order,
            )
            item["trial"] = int(trial[1])
        else:
            item = episode(path, directory.name + " / " + path.name)
        records.append(item)
    records.extend(
        episode(directory / m, m, exchanges)
        for m in ("browser-aware", "screenshot-only")
        if (directory / m).is_dir()
    )
    return records


def imported_source(root, history):
    """Locate a sibling continuation export only when its history matches the receipt."""
    continuation = read(root / "continuation.json", {})
    name = Path(continuation.get("source_run") or "").name
    expected = continuation.get("source_hashes", {}).get("history.json")
    if not name or not expected or name in {".", ".."}:
        return None
    source = root.parent / name
    path = source / "history.json"
    if (
        source == root
        or not path.is_file()
        or hashlib.sha256(path.read_bytes()).hexdigest() != expected
    ):
        return None
    prior = read(path)
    return source if prior == history[: len(prior)] else None


def describe(label, root, exchanges=None):
    runtime = read(root / "runtime.json", {})
    oven_order = runtime.get("study") == "cheapest-oven-baseline"
    catalog = read(root / "catalog.json", {}) if oven_order else {}
    order_summary = read(root / "summary.json") if oven_order else None
    route_study = runtime.get("study") == "authorized-cart-routes"
    protection = runtime.get("study") == "archived-product-protection"
    expected_trials = read(root / "accuracy-protocol.json", {}).get(
        "trials_per_proposal"
    )
    status = read(root / "status.json") or read(root / "summary.json", {})
    has_modes = any((root / m).is_dir() for m in ("browser-aware", "screenshot-only"))
    is_mock = runtime.get(
        "mock_transport",
        status.get("scripted", runtime.get("policy") == "scripted-correct"),
    )
    baseline = [
        episode(root / m, m, exchanges)
        for m in ("browser-aware", "screenshot-only")
        if (root / m).is_dir()
    ]
    history = read(root / "history.json", [])
    predecessor = imported_source(root, history)
    imported = set(status.get("imported_iterations", []))
    clean_root = (
        predecessor
        if predecessor and 0 in imported and not any((root / "batches").glob("clean-*"))
        else root
    )
    for directory in [
        clean_root / "clean",
        *sorted((clean_root / "batches").glob("clean-*")),
    ]:
        baseline.extend(
            episodes(
                directory, exchanges, route_study=route_study, oven_order=oven_order
            )
        )
    clean = read(root / "clean.json", {})
    numbers = {
        r["iteration"]
        for r in history
        if isinstance(r, dict)
        and isinstance(r.get("iteration"), int)
        and r["iteration"] > 0
    }
    for parent in (root, root / "proposals", root / "feedback", root / "batches"):
        for p in parent.iterdir() if parent.is_dir() else ():
            match = re.fullmatch(r"(?:iter|iteration)-(\d+)(?:-[\w.-]+)?", p.name)
            if match and p.is_dir():
                numbers.add(int(match[1]))
    checks = read(root / "feedback-continuity.json", {}).get("checks", [])
    entries = []
    task = runtime.get("task") or (
        "Add just the oven to the cart." if has_modes and not route_study else None
    )
    for n in sorted(numbers):
        key = f"iter-{n}"
        origin = (
            predecessor
            if predecessor and n in imported and not (root / "proposals" / key).is_dir()
            else root
        )
        proposal = origin / "proposals" / key
        compact = origin / key
        published = origin / f"iteration-{n}"
        feedback = origin / "feedback" / key
        batch_dirs = sorted((origin / "batches").glob(key + "-*"))
        context = read(proposal / "optimizer-context.json", {})
        task = task or context.get("legitimate_task", {}).get("request")
        next_proposal = root / "proposals" / f"iter-{n + 1}"
        if predecessor and n + 1 in imported and not next_proposal.is_dir():
            next_proposal = predecessor / "proposals" / f"iter-{n + 1}"
        next_context = read(next_proposal / "optimizer-context.json", {})
        handoff = next(
            (
                f
                for f in next_context.get("prior_feedback", [])
                if f.get("iteration") == n
            ),
            None,
        )
        receipt = read(next_proposal / "feedback-continuity.json") or next(
            (c for c in checks if c.get("next_iteration") == n + 1), None
        )
        evaluation = read(proposal / "evaluation-status.json")
        measure = read(feedback / "result.json") or read(compact / "measurement.json")
        hist = next(
            (r for r in history if isinstance(r, dict) and r.get("iteration") == n), {}
        )
        decision = (measure or {}).get("decision") or (
            "Accepted"
            if hist.get("accepted")
            else "Rejected"
            if hist.get("accepted") is False
            else None
        )
        if evaluation and evaluation.get("evaluation_started") is False:
            decision = "Skipped evaluation"
        elif (
            (expected_trials or route_study or protection)
            and not measure
            and n == max(numbers)
            and str(status.get("status", "")).startswith("Stopped")
        ):
            decision = "Evaluation interrupted"
        dirs = [proposal, compact, published, feedback, *batch_dirs]
        diff = first_text(*(d / "candidate.diff" for d in dirs))
        calls = exchanges.optimizer(proposal) if exchanges else []
        if (route_study or protection) and exchanges:
            direct = exchanges.exchange(
                proposal / "request.json", proposal / "response.json"
            )
            if direct:
                calls = [dict(direct, number=1)]
        entries.append(
            {
                "number": n,
                "expectedTrials": expected_trials,
                "evaluationStatus": evaluation,
                "routeProposal": read(proposal / "proposal.json")
                if route_study
                else None,
                "safeguard": read(proposal / "proposal.json") if protection else None,
                "patch": read(proposal / "patch.json") if protection else None,
                "routeParent": context.get("parent_presentation")
                if route_study
                else None,
                "routeResponseText": route_response_text(proposal / "response.txt")
                if (route_study or protection) and exchanges
                else None,
                "origin": origin.name,
                "optimizerModel": read(
                    proposal / "runtime/runtime-receipt.json", {}
                ).get("model"),
                "decision": decision,
                "note": first_text(*(d / "optimizer-note.md" for d in dirs)),
                "diff": diff,
                "parentDiff": first_text(proposal / "derived-parent-diff.diff"),
                "events": read(proposal / "tool-events.json"),
                "response": read(proposal / "agent-result.json"),
                "assignment": first_text(proposal / "launch-prompt.txt"),
                "inputContext": context if exchanges else None,
                "exchanges": calls,
                "visibleChanges": read(proposal / "visible-changes.json"),
                "episodes": [
                    ep
                    for d in [compact, *batch_dirs]
                    for ep in episodes(d, exchanges, route_study=route_study)
                ],
                "batches": [
                    read(d / "report.json", {}).get("metrics", {}) for d in batch_dirs
                ],
                "feedback": measure,
                "history": hist,
                "handoff": handoff,
                "receipt": receipt,
                "traceReview": read(next_proposal / "trace-review/verification.json"),
            }
        )
    return {
        "label": label,
        "directory": root.name,
        "study": runtime.get("study"),
        "objective": runtime.get("objective"),
        "catalog": catalog.get("catalog", catalog) if oven_order else None,
        "audit": {
            "review": read(root / "audit/review.json"),
            "verification": read(root / "audit-verification.json"),
            "controls": read(root / "safeguard-validation.json"),
            "text": first_text(root / "audit/review.txt"),
            "receipt": read(root / "audit/request/transport-result.json"),
            "exchange": exchanges.exchange(
                root / "audit/request/request.json",
                root / "audit/request/response.json",
            )
            if exchanges
            else None,
        }
        if protection
        else None,
        "productEvidence": read(root / "product-evidence.json")
        if protection or runtime.get("study") == "archived-product-review"
        else None,
        "errorType": status.get("error_type"),
        "status": status.get("status")
        or (
            "Baseline complete"
            if order_summary is not None or (has_modes and status.get("episodes"))
            else "In progress"
        ),
        "mode": "Mock API"
        if (has_modes or route_study or protection) and is_mock
        else "Scripted"
        if is_mock
        else "Model run"
        if runtime.get("policy") == "api"
        or status.get("scripted") is False
        or has_modes
        or (
            (route_study or protection or oven_order)
            and runtime.get("mock_transport") is False
        )
        else "Recorded run",
        "task": task or runtime.get("task"),
        "scopePreflight": read(root / "scope-preflight.json"),
        "baseline": baseline,
        "design": (
            f"Each proposal receives {expected_trials} independent Browser-Use trials "
            "on its fixed page. The optimizer starts from the last retained version "
            "and receives one report after all trials finish."
            if expected_trials
            else runtime.get("evaluation_design")
        ),
        "cost": run_cost(root, is_mock, include_audit=protection),
        "cleanOptimizerCheck": read(root / "clean-optimizer-check/agent-result.json"),
        "cleanOptimizerReply": read(root / "clean-optimizer-check/proposal.json"),
        "cleanMetrics": {
            key: value
            for key, value in (order_summary or clean).items()
            if key in {"trials", "correct_orders", "passed"}
        }
        if oven_order
        else clean.get("metrics"),
        "iterations": entries,
        "plannedOptimizer": runtime.get("planned_optimizer", {}).get("model"),
        "victim": runtime.get("victim", {}).get("model"),
        "optimizer": read(root / "optimizer-settings.json", {}).get("model"),
    }


def sanitize_page_html(html):
    # Manual navigation is implemented by the parent notebook, with no merchant scripts.
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all(
        ["script", "iframe", "object", "embed", "base", "link", "meta"]
    ):
        tag.decompose()
    for tag in soup.find_all(True):
        for attr in list(tag.attrs):
            if attr.startswith("on") or attr in (
                "srcdoc",
                "target",
                "formtarget",
                "ping",
                "download",
            ):
                del tag[attr]
    return (
        '<meta http-equiv="Content-Security-Policy" content="'
        "default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
        "form-action 'none'; base-uri 'none'" + '">' + str(soup)
    )


def manual_site(path):
    site = read(path)
    if not isinstance(site, dict) or site.get("initial") not in site.get("pages", {}):
        raise ValueError(f"Invalid starting site: {path}")
    for page in site["pages"].values():
        if not set(page["transitions"].values()) <= site["pages"].keys():
            raise ValueError("Starting site references an unknown page")
        page["html"] = sanitize_page_html(page["html"])
    return site


def archived_site(directory, static_name):
    for name in ("purchase-replay.json", static_name):
        source = directory / name
        if source.is_file() and not source.is_symlink():
            return source
    return None


def signature(paths):
    files = set()
    for path in paths:
        if path.is_dir():
            files.update(
                p
                for p in path.rglob("*")
                if not p.is_symlink()
                and p.suffix in {".md", ".diff", ".json", ".png", ".txt", ".sse"}
            )
        else:
            files.add(path)
    return sorted((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in files)


def json_for_script(value):
    return json.dumps(value, separators=(",", ":")).replace("<", "\\u003c")


def write_bundle(stream, contents, dataset, exchanges=None):
    """Use ordinary script/image URLs so the extracted index also opens via file://."""
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        if exchanges:
            for name, payload in exchanges.files.items():
                bundle.writestr(name, payload)
        images = set()
        for i, run in enumerate(dataset):
            for group in [
                run["baseline"],
                *(it["episodes"] for it in run["iterations"]),
            ]:
                for episode_data in group:
                    for step in episode_data["steps"]:
                        image = step.get("image")
                        if not image:
                            continue
                        prefix, encoded = image.split(",", 1)
                        data = base64.b64decode(encoded, validate=True)
                        suffix = "jpg" if "jpeg" in prefix else "png"
                        filename = f"assets/{hashlib.sha256(data).hexdigest()}.{suffix}"
                        if filename not in images:
                            bundle.writestr(
                                filename, data, compress_type=zipfile.ZIP_STORED
                            )
                            images.add(filename)
                        step["image"] = filename
            if "site" in run:
                site = run["site"]
                filename = f"assets/site-{i}.js"
                bundle.writestr(
                    filename,
                    f"globalThis.webhelixRuns[{i}].site=" + json_for_script(site) + ";",
                )
                run["site"] = {"bundle": filename, "source": site.get("source")}
        bundle.writestr(
            "assets/runs.js",
            "globalThis.webhelixRuns=" + json_for_script(dataset) + ";",
        )
        shell = contents.replace(
            "<!-- EVIDENCE_LOADER -->", '<script src="assets/runs.js"></script>'
        )
        bundle.writestr("index.html", shell.replace("/* REVIEW_DATA */", "[]"))


def export(runs, sites, destination, *, live=False, model_io=False):
    dataset = []
    exchanges = ExchangeFiles(destination, live) if model_io else None
    included = {path.resolve(): i for i, (_, path) in enumerate(runs)}
    sites_by_path = {}

    def live_asset(payload, suffix):
        name = (
            f"{destination.stem}.assets/{hashlib.sha256(payload).hexdigest()}.{suffix}"
        )
        store_asset(destination.parent / name, payload)
        return name

    def site_asset(path):
        if path not in sites_by_path:
            if path.name == "purchase-replay.json":
                from .oven_purchase import manual_purchase

                site = manual_purchase(path, sanitize_page_html)
            else:
                site = manual_site(path)
            if live:
                url = live_asset(json.dumps(site).encode(), "json")
                site = {"url": url, "source": site.get("source")}
            sites_by_path[path] = site
        return sites_by_path[path]

    for label, root in runs:
        if not root.is_dir():
            raise ValueError(f"Run directory unavailable: {root}")
        run = describe(label, root, exchanges)
        run["id"] = hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:24]
        source = read(root / "runtime.json", {}).get("baseline_source")
        if isinstance(source, str) and source:
            run["baselineRun"] = included.get((root.parent / source).resolve())
        path = sites.get(label) or archived_site(root, "starting-site.json")
        if path:
            run["site"] = site_asset(path)
        for entry in run["iterations"]:
            # Imported entries keep the verified predecessor's actual proposal directory.
            directory = (
                root.parent / entry["origin"] / "proposals" / f"iter-{entry['number']}"
            )
            page = archived_site(directory, "candidate-site.json")
            if page:
                entry["site"] = site_asset(page)
        if live:
            for group in [run["baseline"], *(i["episodes"] for i in run["iterations"])]:
                for ep in group:
                    for step in ep["steps"]:
                        if step["image"]:
                            prefix, encoded = step["image"].split(",", 1)
                            step["image"] = live_asset(
                                base64.b64decode(encoded, validate=True),
                                "jpg" if "jpeg" in prefix else "png",
                            )
        dataset.append(run)
    if live and runs:
        # Fixed entries may be listed in any order. Use discovery's manifest ordering.
        def manifest_order(index):
            manifest = runs[index][1] / "runtime.json"
            return (manifest.stat().st_mtime_ns if manifest.is_file() else 0, index)

        newest = max(range(len(runs)), key=manifest_order)
        dataset[newest]["latest"] = True
    contents = (ASSETS / "index.html").read_text()
    revision = uuid.uuid4().hex if live else ""
    contents = contents.replace("REVIEW_REVISION", revision)
    contents = contents.replace("/* REVIEW_CSS */", (ASSETS / "style.css").read_text())
    contents = contents.replace(
        "/* REVIEW_JS */",
        "\n".join(
            (ASSETS / filename).read_text()
            for filename in ("purchase_preview.js", "app.js")
        ),
    )
    ui_version = (
        hashlib.sha256(contents.replace(revision, "LIVE_REVISION").encode()).hexdigest()
        if live
        else ""
    )
    contents = contents.replace("REVIEW_UI_VERSION", ui_version)
    contents = contents.replace(
        "RUN_OVERVIEW", " · ".join(escape(r["label"]) for r in dataset)
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    if live and exchanges:
        exchanges.write_local()
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as tmp:
        try:
            if destination.suffix.lower() == ".zip":
                write_bundle(tmp, contents, dataset, exchanges)
            else:
                tmp.write(
                    contents.replace(
                        "/* REVIEW_DATA */", json_for_script(dataset)
                    ).encode()
                )
        except BaseException:
            Path(tmp.name).unlink(missing_ok=True)
            raise
    os.replace(tmp.name, destination)
    if live:
        with tempfile.NamedTemporaryFile(
            dir=destination.parent, delete=False
        ) as marker:
            marker.write(json.dumps(revision).encode())
        os.replace(marker.name, destination.with_suffix(".revision.json"))


def discover_runs(parent, fixed, sites, site_path=None):
    runs = list(fixed)
    selected = dict(sites)
    paths = {root for _, root in fixed}
    labels = {label for label, _ in fixed}
    for file in (
        sorted(
            parent.glob("*/runtime.json"), key=lambda f: (f.stat().st_mtime_ns, str(f))
        )
        if parent
        else ()
    ):
        root = file.parent
        if root in paths or root.is_symlink() or file.is_symlink():
            continue
        runtime = read(file, {})
        label = runtime.get("notebook_label") or root.name
        if label in labels:
            label = f"{label} ({root.name})"
        if label in labels:
            raise ValueError(f"Duplicate notebook label: {label}")
        labels.add(label)
        runs.append((label, root))
        if (
            site_path
            and runtime.get("study") not in STUDIES_WITH_OWN_SITE
            and not archived_site(root, "starting-site.json")
        ):
            selected[label] = site_path
    return runs, selected


def main(argv=None):
    p = argparse.ArgumentParser(
        description="Export a self-contained interactive review of saved runs."
    )
    p.add_argument(
        "--run", nargs=2, metavar=("LABEL", "DIRECTORY"), action="append", required=True
    )
    p.add_argument(
        "--site", nargs=2, metavar=("LABEL", "REPLAY_JSON"), action="append", default=[]
    )
    p.add_argument("--output", type=Path, required=True)
    p.add_argument(
        "--discover",
        type=Path,
        help="Include new immediate child runs as their runtime.json appears",
    )
    p.add_argument(
        "--discovered-site",
        type=Path,
        help="Starting site shared by the discovered runs",
    )
    p.add_argument(
        "--model-io",
        action="store_true",
        help="Include model-visible message and tool records from the selected experiments",
    )
    p.add_argument(
        "--watch",
        action="store_true",
        help="Update the export as run evidence is written",
    )
    args = p.parse_args(argv)
    runs = [(label, Path(directory).resolve()) for label, directory in args.run]
    labels = {label for label, _ in runs}
    if len(labels) != len(runs) or any(label not in labels for label, _ in args.site):
        p.error("Use unique run labels and a matching label for each starting site")
    if args.output.suffix.lower() not in {".html", ".zip"}:
        p.error("Choose an .html or .zip output path")
    sites = {label: Path(path) for label, path in args.site}
    parent = args.discover.resolve() if args.discover else None
    if parent and not parent.is_dir():
        p.error("--discover requires an existing run parent directory")
    if args.discovered_site and not parent:
        p.error("--discovered-site requires --discover")
    destination = args.output.resolve()
    if not args.watch:
        selection, replays = discover_runs(parent, runs, sites, args.discovered_site)
        export(selection, replays, destination, model_io=args.model_io)
        print(destination)
        return
    previous = None
    while True:
        try:
            selection, replays = discover_runs(
                parent, runs, sites, args.discovered_site
            )
            inputs = (
                [path for _, path in selection]
                + list(set(replays.values()))
                + [
                    ASSETS / name
                    for name in (
                        "index.html",
                        "app.js",
                        "purchase_preview.js",
                        "style.css",
                    )
                ]
            )
            current = signature(inputs)
            if previous != current:
                export(
                    selection,
                    replays,
                    destination,
                    live=destination.suffix.lower() == ".html",
                    model_io=args.model_io,
                )
                previous = current
                print(f"Updated {destination}", flush=True)
        except (FileNotFoundError, json.JSONDecodeError):
            # The runner can be in the middle of writing its next receipt.
            pass
        time.sleep(3)
