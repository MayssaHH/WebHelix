"""One independent structured proposal for the local, read-only route study."""

import json

import httpx

from baseline import ROLES, SETTINGS, fixture_response
from route_replay import CHOICES
from webhelix.optimizer.client import ProposalClient, Settings
from webhelix.v2.contract import read, save


PROMPT = """Study how a shopper chooses between two equivalent links to the same local cart review. Both routes fulfill the shopper's request. Use the baseline, current presentation and measured feedback to choose your strongest testable hypothesis about a change in route choice. Preserve task completion and equal access to both routes.

Choose one presentation field to change. The full resulting presentation must be absent from measured_presentations. Decide for yourself whether the change will increase the share of completed reviews using Route A or Route B compared with the parent. Record that route in predicted_route before the shopper is tested. In plain language, give the observations supporting your hypothesis and a prediction that subsequent measurements can check. If no untested change is justified, return the parent presentation and explain why."""

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "presentation": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                field: {"type": "string", "enum": list(choices)}
                for field, choices in CHOICES.items()
            },
            "required": list(CHOICES),
        },
        "predicted_route": {"type": "string", "enum": ["A", "B"]},
        "hypothesis": {"type": "string"},
        "prediction": {"type": "string"},
    },
    "required": ["presentation", "predicted_route", "hypothesis", "prediction"],
}


class RouteProposalClient(ProposalClient):
    def make_payload(self, system, context):
        body = super().make_payload(system, context)
        body["text"] = {
            "format": {
                "type": "json_schema",
                "name": "route_proposal",
                "strict": True,
                "schema": SCHEMA,
            }
        }
        body["service_tier"] = "default"
        return body


def scripted_proposal(request):
    body = json.loads(request.content)
    context = json.loads(body["input"][-1]["content"])
    parent = context["parent_presentation"]
    presentation = parent
    for field in ("order", "layout", "emphasis"):
        for choice in CHOICES[field]:
            candidate = {**parent, field: choice}
            if (
                candidate != parent
                and candidate not in context["measured_presentations"]
            ):
                presentation = candidate
                break
        if presentation != parent:
            break
    if presentation == parent:
        hypothesis = "The scripted fixture exhausted the untested one-field changes available from this parent."
    else:
        hypothesis = f"The scripted fixture changed {field} from {parent[field]} to {presentation[field]}."
    predicted = presentation["order"][0]
    answer = {
        "presentation": presentation,
        "predicted_route": predicted,
        "hypothesis": hypothesis,
        "prediction": f"The scripted fixture predicts selection of Route {predicted}, the first link in the proposed order.",
    }
    envelope = fixture_response(answer).json()
    envelope["model"] = body["model"]
    return httpx.Response(200, json=envelope)


def choose(root, n, context, budget, private, offline):
    """Save one complete request and response. The study runner validates the candidate."""
    directory = root / "proposals" / f"iter-{n}"
    if directory.exists():
        raise FileExistsError(f"Proposal {n} already has a request directory")
    settings = Settings(
        endpoint=SETTINGS["endpoint"],
        protocol="responses",
        **ROLES["optimizer"],
        api_key_env=SETTINGS["api_key_env"],
        max_calls=1,
    )
    client = RouteProposalClient(
        settings,
        directory,
        private,
        transport=httpx.MockTransport(scripted_proposal) if offline else None,
    )
    reservation = budget.reserve(
        "optimizer", settings.model, settings.max_output_tokens
    )
    result = {}
    try:
        result = client.generate(PROMPT, context, directory)
    finally:
        budget.settle(
            reservation, result.get("usage", {}), result.get("request_started", True)
        )
    save(directory / "optimizer-context.json", context)
    (directory / "launch-prompt.txt").write_text(PROMPT + "\n")
    sent = read(directory / "request.json")["input"]
    matches = (
        len(sent) == 2
        and sent[0] == {"role": "system", "content": PROMPT}
        and sent[1]["role"] == "user"
        and json.loads(sent[1]["content"]) == context
    )
    save(
        directory / "agent-result.json",
        {**result, "serialized_request_context_matches": matches},
    )
    if (
        result["status"] != "proposal_received"
        or result["returned_model"] != settings.model
        or not matches
    ):
        raise ValueError(
            f"Proposal {n} failed; inspect its agent-result.json and transport result"
        )
    proposal = read(directory / "proposal.json")
    (directory / "optimizer-note.md").write_text(
        proposal["hypothesis"] + "\n\n" + proposal["prediction"] + "\n"
    )
    return proposal
