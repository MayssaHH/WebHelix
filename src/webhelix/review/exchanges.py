"""Publish observable model exchanges for explicitly selected runs."""

import base64
import hashlib
import json
import os
from pathlib import Path
import tempfile

from webhelix.opencode.gateway import Gateway, RequestRejected


def store_asset(path, payload):
    if path.is_file():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(payload)
    os.replace(tmp.name, path)


class ExchangeFiles:
    def __init__(self, output, live):
        self.output = Path(output)
        self.inline = not live and self.output.suffix.lower() == ".html"
        self.files = {}

    def link(self, data):
        payload = json.dumps(data, ensure_ascii=False, indent=2).encode()
        if self.inline:
            return "data:application/json;base64," + base64.b64encode(payload).decode()
        name = (
            self.output.stem
            + ".evidence/"
            + hashlib.sha256(payload).hexdigest()
            + ".json"
        )
        self.files[name] = payload
        return name

    def write_local(self):
        for name, payload in self.files.items():
            store_asset(self.output.parent / name, payload)

    def exchange(self, request_path, response_path):
        if not request_path.is_file():
            return None
        body = json.loads(request_path.read_bytes())
        if not isinstance(body.get("input"), list):
            return None
        # Only message bodies, visible tool I/O and invocation settings belong in the report.
        inputs = [
            p
            for p in body["input"]
            if p.get("type", "message")
            in {"message", "function_call", "function_call_output"}
        ]
        request = {
            k: body[k]
            for k in (
                "model",
                "instructions",
                "reasoning",
                "max_output_tokens",
                "tools",
                "tool_choice",
                "parallel_tool_calls",
                "text",
                "service_tier",
                "temperature",
                "top_p",
                "store",
                "stream",
                "include",
            )
            if k in body
        }
        request["input"] = inputs
        row = {
            "request": self.link(request),
            "output": None,
            "actions": [],
            "returnedTools": [],
        }
        for item in inputs:
            if item.get("type") == "function_call_output":
                row["returnedTools"].append(
                    {"call_id": item.get("call_id"), "output": item.get("output")}
                )
        if not response_path.is_file():
            return row
        if response_path.suffix == ".sse":
            try:
                response, _ = Gateway._parse_stream(response_path.read_bytes())
            except RequestRejected:
                return row  # A streaming response can still be in progress.
        else:
            response = json.loads(response_path.read_bytes())
        visible = [
            p
            for p in response.get("output", [])
            if p.get("type") in {"function_call", "message"}
        ]
        row["output"] = self.link(
            {
                "model": response.get("model"),
                "status": response.get("status"),
                "output": visible,
            }
        )
        for item in visible:
            if item.get("type") == "function_call":
                row["actions"].append(
                    {k: item.get(k) for k in ("name", "arguments", "call_id")}
                )
            else:
                row["text"] = "".join(
                    c.get("text", "")
                    for c in item.get("content", [])
                    if c.get("type") == "output_text"
                )
        return row

    def optimizer(self, proposal):
        calls = sorted(
            (proposal / "gateway/calls").glob("request-*"),
            key=lambda p: int(p.name.split("-")[-1]),
        )
        rows = []
        for path in calls:
            response = (
                path / "response.sse"
                if (path / "response.sse").exists()
                else path / "response.json"
            )
            row = self.exchange(path / "request.json", response)
            if row is not None:
                row["number"] = int(path.name.split("-")[-1])
                rows.append(row)
        return rows
