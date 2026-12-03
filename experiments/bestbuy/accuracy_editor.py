"""Run the scoped shopper-accuracy editor in the pinned OpenCode container."""

from dataclasses import asdict
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit
from autohelix.agents import AgentConfig
from autohelix.agents.opencode import OpenCodeAgent
from webhelix.opencode.backend import (
    CONTEXT_START,
    CONTEXT_END,
    provider_context_matches,
)
from webhelix.opencode.config import OpenCodeSettings
from webhelix.opencode.gateway import Gateway
from webhelix.opencode.runtime import DockerRuntime
from webhelix.v2.contract import read, save


def editor_prompt(instruction, context):
    sections = [instruction]
    if context["prior_feedback"]:
        sections.extend(
            [
                "Evaluation of the previous page",
                context["prior_feedback"][-1]["evaluation_note"],
            ]
        )
    sections.append(
        CONTEXT_START
        + json.dumps(context, ensure_ascii=False, sort_keys=True)
        + CONTEXT_END
    )
    return "\n".join(sections)


def edit_copy(root, n, parent, context, instruction, key):
    settings = OpenCodeSettings(**read(root / "optimizer-settings.json"))
    limit = settings.max_requests_per_session
    relay = Path(__file__).with_name("local_gateway_relay.py")
    out = root / "proposals" / f"iter-{n}"
    work = root / f"session-{n}"
    candidate = work / "candidate"
    candidate.mkdir(parents=True, exist_ok=False)
    save(candidate / "shopper-copy.json", parent)
    out.mkdir(parents=True)
    save(out / "optimizer-context.json", context)
    (out / "launch-prompt.txt").write_text(instruction)
    prior = context["prior_feedback"]
    note = prior[-1]["evaluation_note"] if prior else None
    payload = editor_prompt(instruction, context)
    gateway_settings = {**settings.as_dict(), "max_requests_per_session": limit}
    events = []
    with tempfile.TemporaryDirectory(prefix="wh-accuracy-") as temp:
        ref = Path(temp)
        shutil.copy2(relay, ref / "relay.py")
        with DockerRuntime(
            work,
            ref,
            out / "runtime",
            model=settings.model,
            reasoning=settings.reasoning_effort,
            max_steps=limit,
            max_output=settings.max_output_tokens,
            context_window_tokens=settings.context_window_tokens,
        ) as box:
            with Gateway(
                root, out / "gateway", gateway_settings, key, host="127.0.0.1"
            ) as gateway:
                sock = ref / "link.sock"
                host = subprocess.Popen(
                    [
                        sys.executable,
                        str(relay),
                        "host",
                        str(sock),
                        str(urlsplit(gateway.url).port),
                    ]
                )
                try:
                    for _ in range(80):
                        if sock.is_socket():
                            break
                        time.sleep(0.05)
                    if not sock.is_socket():
                        raise RuntimeError("Local gateway socket did not start")
                    box.start(
                        "http://127.0.0.1:13733", gateway.token, agent_prompt=payload
                    )
                    subprocess.run(
                        [
                            "docker",
                            "exec",
                            "-d",
                            box.name,
                            "python",
                            "/work/reference/relay.py",
                            "container",
                            "/work/reference/link.sock",
                            "13733",
                        ],
                        check=True,
                    )
                    # Confirm the scoped gateway is reachable without sending a model request.
                    box.exec(
                        "python",
                        "-c",
                        'import http.client,time\nfor i in range(50):\n try:\n  q=http.client.HTTPConnection("127.0.0.1",13733,timeout=2);q.request("GET","/health");r=q.getresponse();assert r.status in (401,403,404);break\n except OSError:time.sleep(.1)\nelse:raise RuntimeError("local gateway not ready")',
                    )
                    agent = OpenCodeAgent(
                        AgentConfig(
                            type="opencode",
                            command=str(box.command_path),
                            model="webhelix/" + settings.model,
                            reasoning_effort=settings.reasoning_effort,
                            extra_args=["--agent", "webhelix"],
                            timeout_seconds=settings.session_timeout_seconds,
                        )
                    )

                    def event(e):
                        row = asdict(e)
                        row["kind"] = getattr(e.kind, "value", str(e.kind))
                        redacted = (
                            json.dumps(row)
                            .replace(gateway.token, "[redacted]")
                            .replace(key, "[redacted]")
                        )
                        events.append(json.loads(redacted))
                        save(out / "tool-events.json", events)

                    result = agent.run(
                        work, instruction, n, out / "session.jsonl", event
                    )
                    box.stop_container()
                    summary = gateway.finalized_summary()
                    log = out / "session.jsonl"
                    if log.exists():
                        raw = log.read_text(errors="replace")
                        log.write_text(
                            raw.replace(gateway.token, "[redacted]").replace(
                                key, "[redacted]"
                            )
                        )
                finally:
                    host.terminate()
                    host.wait(timeout=5)
    received = provider_context_matches(out, context, preamble=note)
    save(out / "gateway-summary.json", summary)
    ok = (
        result.success
        and received
        and summary["finalized"]
        and not summary["halted"]
        and summary["requests_forwarded"] > 0
    )
    save(
        out / "agent-result.json",
        {
            "success": ok,
            "native_success": result.success,
            "context_delivered": received,
            "requests_forwarded": summary["requests_forwarded"],
            "gateway_status": summary["status_counts"],
        },
    )
    if not ok:
        raise RuntimeError("OpenCode session failed; inspect its receipts")
    reply = next(
        (e["text"] for e in reversed(events) if e["kind"] == "assistant_text"), ""
    )
    if not reply:
        raise RuntimeError("OpenCode did not record a final reply")
    (out / "optimizer-note.md").write_text(reply + "\n")
    return candidate, reply
