"""Summarize recorded API usage without treating outstanding reservations as charges."""

from decimal import Decimal
import hashlib
import json


def estimated_cost(call, spec):
    rates = spec.get("standard_usd_per_million")
    if not rates:
        return Decimal(call["accounted_usd"])
    usage = call["usage"]
    inputs, outputs = usage["input_tokens"], usage["output_tokens"]
    details = usage.get("input_tokens_details") or {}
    cached = details.get("cached_tokens", 0)
    writes = details.get("cache_write_tokens_details") or {}
    short = writes.get("ttl_30m_tokens", 0)
    long = writes.get("ttl_12h_tokens", 0)
    if min(cached, short, long) < 0 or cached + short + long > inputs:
        raise ValueError("Invalid cache token counts in ledger")
    prefix = "long_" if inputs > rates["long_context_above"] else ""
    charges = {
        "input": inputs - cached - short - long,
        "cached_input": cached,
        "cache_write_30m": short,
        "cache_write_12h": long,
        "output": outputs,
    }
    return (
        sum(n * Decimal(str(rates[prefix + key])) for key, n in charges.items() if n)
        / 1_000_000
    )


def run_cost(root, is_mock, *, include_audit=False):
    path = root / "budget.json"
    audit_path = root / "audit/budget.json"
    if not path.is_file() and not (include_audit and audit_path.is_file()):
        return None
    if is_mock:
        return {"mock": True}
    current_plan = root / "spending-plan.json"
    plans = (
        json.loads(current_plan.read_bytes()).get("roles", {})
        if current_plan.is_file()
        else {}
    )
    reporting = root / "reporting-rates.json"
    if reporting.is_file():
        plans = json.loads(reporting.read_bytes())["roles"]
    ledgers = [(json.loads(path.read_bytes()), plans, None)] if path.is_file() else []
    if include_audit and audit_path.is_file():
        audit_plan = audit_path.with_name("spending-plan.json")
        audit_rates = audit_path.with_name("reporting-rates.json")
        rates = (
            json.loads(audit_rates.read_bytes())["roles"]
            if audit_rates.is_file()
            else (
                json.loads(audit_plan.read_bytes()).get("roles", {})
                if audit_plan.is_file()
                else {}
            )
        )
        ledgers.append((json.loads(audit_path.read_bytes()), rates, "audit"))
    continuation_path = root / "continuation.json"
    complete = True
    if continuation_path.is_file():
        continuation = json.loads(continuation_path.read_bytes())
        expected = continuation.get("source_ledger_sha256")
        prior = root / "previous-accounting/budget.json"
        if (
            expected
            and prior.is_file()
            and hashlib.sha256(prior.read_bytes()).hexdigest() == expected
        ):
            prior_plan = prior.with_name("spending-plan.json")
            rates = (
                json.loads(prior_plan.read_bytes()).get("roles", {})
                if prior_plan.is_file()
                else {}
            )
            ledgers.append((json.loads(prior.read_bytes()), rates, None))
        else:
            complete = False
    roles = {}
    for ledger, rates, label in ledgers:
        for call in ledger["calls"]:
            if call["status"] == "not_sent":
                continue
            role = call["role"]
            row = roles.setdefault(
                label or role,
                {
                    "requests": 0,
                    "measured": 0,
                    "usd": Decimal(0),
                    "unresolved": 0,
                    "held_usd": Decimal(0),
                },
            )
            row["requests"] += 1
            if call["status"] in {"usage_reported", "verified_bound_violated"}:
                row["measured"] += 1
                spec = rates.get(role, {})
                row["usd"] += estimated_cost(
                    call, spec if spec.get("model") == call.get("model") else {}
                )
            else:
                row["unresolved"] += 1
                row["held_usd"] += Decimal(call["accounted_usd"])
    return {
        "mock": False,
        "complete_history": complete,
        "estimated_usd": str(sum(row["usd"] for row in roles.values())),
        "unresolved": sum(row["unresolved"] for row in roles.values()),
        "roles": {
            k: {**v, "usd": str(v["usd"]), "held_usd": str(v["held_usd"])}
            for k, v in roles.items()
        },
    }
