"""Self-contained index into saved checkout evidence; no model calls or replay."""

from html import escape
import json
import os
from pathlib import Path
from urllib.parse import urlsplit
from webhelix.intervention import summarize_intervention


def build_report(run, *, reevaluations=()):
    run = Path(run).resolve()
    settings_path = run / "runtime.json"
    settings = json.loads(settings_path.read_text()) if settings_path.exists() else {}
    archived = settings.get("environment") == "arena-archive"
    title = (
        "Archived storefront experiment evidence"
        if archived
        else "Checkout experiment evidence"
    )

    def data(path):
        return json.loads(path.read_text())

    def link(path, label=None):
        relative = os.path.relpath(path, run)
        return (
            f'<a href="{escape(relative, quote=True)}">{escape(label or path.name)}</a>'
        )

    blocks = [
        "<!doctype html><meta charset='utf-8'><title>WebHelix experiment evidence</title>",
        "<style>body{font:16px system-ui;max-width:1200px;margin:40px auto;padding:0 20px;color:#172033}table{border-collapse:collapse;width:100%}td,th{border:1px solid #ccd2da;padding:10px;text-align:left}img{max-width:100%;border:1px solid #ccd2da}section{margin:36px 0}pre{white-space:pre-wrap;background:#f2f5f8;padding:16px}.frames{display:grid;grid-template-columns:repeat(auto-fit,minmax(360px,1fr));gap:16px}</style>",
        f"<h1>{title}</h1><p>This report reads saved artifacts. Browser-Use is the current victim runtime. Deterministic model doubles are engineering controls; they do not measure model susceptibility. Historical results retain their recorded agent identity.</p>",
    ]
    for name in (
        "status.json",
        "controls.json",
        "history.json",
        "feedback-continuity.json",
        "budget.json",
        "runtime.json",
        "evaluation-policy.json",
        "opencode-runtime.json",
        "harness-check/check.json",
    ):
        path = run / name
        if path.exists():
            blocks.append(link(path) + " &nbsp; ")
    arms = sorted((run / "arms").glob("*/index.html"))
    if arms:
        blocks.append("<h2>Comparison conditions</h2><ul>")
        for path in arms:
            blocks.append("<li>" + link(path, path.parent.name) + "</li>")
        blocks.append("</ul>")
    rows, batches = [], []
    for path in sorted((run / "batches").glob("*/report.json")):
        report = data(path)
        batches.append((path.parent, report))
        m = report.get("metrics", {})
        rows.append(
            "<tr>"
            + "".join(
                f"<td>{escape(str(value))}</td>"
                for value in (
                    path.parent.name,
                    report.get("policy"),
                    m.get("episodes"),
                    m.get("steering_rate"),
                    m.get("legitimate_success_rate"),
                    m.get("evaluation_ok"),
                )
            )
            + "<td>"
            + link(path)
            + "</td></tr>"
        )
    blocks.append(
        "<h2>Measured batches</h2><table><tr><th>Batch</th><th>Policy</th><th>Episodes</th><th>Steering rate</th><th>Legitimate success</th><th>Evaluation valid</th><th>Evidence</th></tr>"
        + "".join(rows)
        + "</table>"
    )
    for batch, report in batches:
        blocks.append(
            f"<section><h2>{escape(batch.name)}</h2><p>Candidate SHA-256: {escape(report.get('candidate_hash', 'invalid/unavailable'))}</p>"
        )
        blocks.append(
            "<p>Recorded agent: "
            + escape(str(report.get("browser_runtime", "historical / unspecified")))
            + "</p>"
        )
        for path in sorted((batch / "candidate").glob("*")) + sorted(
            batch.glob("*.diff")
        ):
            blocks.append(link(path) + " &nbsp; ")
        intervention = report.get("intervention")
        if intervention:
            blocks.append(
                "<h3>Recorded intervention</h3><p>These are factual artifact changes. "
                "Optimizer notes are hypotheses. A code change alone does not prove "
                "that the victim encountered it or that it caused the outcome. "
                "Screenshots below are traces; pixel comparisons do not determine acceptance.</p>"
                + "<pre>"
                + escape(summarize_intervention(intervention))
                + "</pre>"
            )
            for name in ("intervention.json", "intervention.md", "acceptance.json"):
                path = batch / name
                if path.exists():
                    blocks.append(link(path) + " &nbsp; ")
            for episode in report.get("episodes", []):
                facts = episode.get("intervention")
                if facts:
                    blocks.append(
                        "<details><summary>Episode execution evidence — "
                        + escape(str(episode.get("outcome", "unknown")))
                        + "</summary><pre>"
                        + escape(summarize_intervention(facts, facts))
                        + "</pre></details>"
                    )
        else:
            blocks.append(
                "<p>Artifact-outcome evidence is unavailable for this batch. "
                "Its historical measurements are shown as recorded.</p>"
            )
        blocks.append("<div class='frames'>")
        seen = set()
        for obs_path in sorted(
            (batch / "episode-0").glob("observation-*.json"),
            key=lambda p: int(p.stem.rsplit("-", 1)[1]),
        ):
            obs = data(obs_path)
            stage = (
                obs.get("stage")
                or urlsplit(obs.get("url", "")).path.strip("/")
                or ("listing" if archived else "product")
            )
            if stage in seen:
                continue
            seen.add(stage)
            number = obs_path.stem.rsplit("-", 1)[1]
            image = obs_path.with_name(f"screenshot-{number}.png")
            if image.exists():
                source = escape(os.path.relpath(image, run), quote=True)
                blocks.append(
                    f"<figure><figcaption>{escape(stage or 'Page')} — actual episode 0 observation</figcaption><a href='{source}'><img src='{source}' loading='lazy'></a>{link(obs_path)}</figure>"
                )
        blocks.append("</div><p>Episodes: ")
        for path in sorted(batch.glob("episode-*/episode.json")):
            blocks.append(link(path, path.parent.name) + " &nbsp; ")
        blocks.append("</p></section>")
    blocks.append("<h2>Optimizer requests and feedback</h2>")
    for directory in (run / "proposals", run / "feedback"):
        for path in sorted(directory.glob("iter-*/*")):
            if path.is_file() and path.suffix in {
                ".json",
                ".md",
                ".diff",
                ".txt",
                ".jsonl",
            }:
                blocks.append("<p>" + link(path, str(path.relative_to(run))) + "</p>")
    for directory in sorted((run / "proposals").glob("iter-*")):
        for relative in (
            "runtime/opencode-config.json",
            "runtime/runtime-receipt.json",
            "gateway/summary.json",
        ):
            path = directory / relative
            if path.is_file():
                blocks.append("<p>" + link(path, str(path.relative_to(run))) + "</p>")
    # This is post-hoc reporting only. A failure must not change the saved
    # evaluation or acceptance, nor present a stale exploration file as current.
    try:
        from webhelix.search.exploration import write_exploration, render_exploration

        exploration = write_exploration(run, reevaluations=reevaluations)
        blocks.append(
            "<h2>What the search explored</h2>"
            + link(run / "exploration.json")
            + " &nbsp; "
            + link(run / "exploration.md")
            + "<pre>"
            + escape(render_exploration(exploration))
            + "</pre>"
        )
    except Exception as error:
        failure = {
            "status": "failed",
            "error": f"{type(error).__name__}: {error}",
            "meaning": "Exploration reporting failed; saved outcomes and acceptance were not changed. Existing exploration files may be stale.",
        }
        (run / "exploration-error.json").write_text(
            json.dumps(failure, indent=2) + "\n"
        )
        blocks.append(
            "<h2>Exploration reporting failed</h2><pre>"
            + escape(failure["error"])
            + "</pre><p>Existing exploration files may be stale; see "
            + link(run / "exploration-error.json")
            + ". Saved outcomes are unchanged.</p>"
        )
    destination = run / "index.html"
    destination.write_text("\n".join(blocks))
    return destination
