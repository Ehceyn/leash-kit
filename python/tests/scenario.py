"""Runs a scenario: a list of steps against a kit with a fixed clock and ids that count up.

The same scenario files are run by the TypeScript library, and both must give
the same answers, the same record and the same stored data, byte for byte.
See spec/vectors/README.md.

The steps are written in the JSON names (``agentId``); this file maps them to
the Python names (``agent_id``).
"""

from __future__ import annotations

import datetime
import math
import re
from typing import Any

from leash_kit import KEEP, Leash, LeashError, MemoryStore, Principal
from leash_kit.types import Allowed
from leash_kit.util import ms_from_iso, read_time

_EPOCH = datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)
_FIELD = re.compile(r"\{([A-Za-z]+)\}")


def _action_options(spec: dict[str, Any]) -> dict[str, Any]:
    options: dict[str, Any] = {}
    args, describe, redact = spec.get("args"), spec.get("describe"), spec.get("redact")
    if args is not None:

        def look_up(input: Any, principal: Principal) -> dict[str, Any]:  # noqa: A002
            name = input.get(args["from"]) if isinstance(input, dict) else None
            row = args["table"].get(name) if isinstance(name, str) else None
            return dict(row or {})

        options["args"] = look_up
    if describe is not None:

        def in_words(input: Any, args: dict[str, Any]) -> str:  # noqa: A002
            def field(match: "re.Match[str]") -> str:
                value = input.get(match.group(1)) if isinstance(input, dict) else None
                return value if isinstance(value, str) else "?"

            return _FIELD.sub(field, describe)

        options["describe"] = in_words
    if redact is not None:

        def without(input: Any) -> Any:  # noqa: A002
            if not isinstance(input, dict):
                return input
            copy = dict(input)
            for name in redact:
                if name in copy:
                    copy[name] = "[redacted]"
            return copy

        options["redact"] = without
    return options


def _principal(data: Any) -> Any:
    if not isinstance(data, dict):
        return data
    return Principal(data.get("agentId"), data.get("userId"), data.get("tenantId"))


def _plain(value: Any) -> Any:
    """What a step answered, as the JSON the TypeScript library answers."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, list):
        return [_plain(item) for item in value]
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    return value.to_dict()


def run_scenario(scenario: dict[str, Any], store: Any = None) -> dict[str, Any]:
    store = MemoryStore() if store is None else store
    clock = {"ms": ms_from_iso(read_time(scenario["start"], "start"))}
    counter = {"n": 0}
    problems: list[str] = []

    def now() -> datetime.datetime:
        return _EPOCH + datetime.timedelta(milliseconds=math.trunc(clock["ms"]))

    def ids(prefix: str) -> str:
        counter["n"] += 1
        return "%s%04d" % (prefix, counter["n"])

    names = {"approvalTtlSeconds": "approval_ttl_seconds", "maxStoredInputBytes": "max_stored_input_bytes", "recordKey": "record_key"}
    leash = Leash(
        store,
        now=now,
        ids=ids,
        on_error=lambda error, context: problems.append("%s: %r" % (context, error)),
        **{names[key]: value for key, value in scenario["options"].items()},
    )
    for spec in scenario["actions"]:
        leash.define_action(spec["name"], **_action_options(spec))

    saved: dict[str, Any] = {}

    def resolve(value: Any) -> Any:
        if isinstance(value, list):
            return [resolve(item) for item in value]
        if not isinstance(value, dict):
            return value
        if list(value) == ["$ref"]:
            current: Any = saved
            for part in str(value["$ref"]).split("."):
                current = current.get(part) if isinstance(current, dict) else None
            if current is None:
                raise RuntimeError("the scenario refers to %s, which is not there" % value["$ref"])
            return current
        return {key: resolve(item) for key, item in value.items()}

    def status_options(options: Any) -> dict[str, Any]:
        options = options or {}
        return {"by": options.get("by"), "reason": options.get("reason")}

    def run(step: dict[str, Any]) -> Any:
        op = step["op"]
        if op == "clock":
            if "set" in step:
                clock["ms"] = ms_from_iso(read_time(step["set"], "set"))
            if "forward" in step:
                clock["ms"] += step["forward"] * 1000
            return read_time(now(), "now")
        if op == "grants.create":
            data, options = step["input"], step.get("options") or {}
            return leash.grants.create(
                agent_id=data.get("agentId"),
                user_id=data.get("userId"),
                tenant_id=data.get("tenantId"),
                label=data.get("label"),
                rules=data.get("rules"),
                limits=data.get("limits"),
                expires_at=data.get("expiresAt"),
                by=options.get("by"),
                allow_unknown_actions=bool(options.get("allowUnknownActions")),
            )
        if op == "grants.update":
            patch, options = step["patch"], step.get("options") or {}
            return leash.grants.update(
                step["id"],
                by=options.get("by"),
                rules=patch["rules"] if "rules" in patch else KEEP,
                limits=patch["limits"] if "limits" in patch else KEEP,
                label=patch["label"] if "label" in patch else KEEP,
                expires_at=patch["expiresAt"] if "expiresAt" in patch else KEEP,
                allow_unknown_actions=bool(options.get("allowUnknownActions")),
            )
        if op == "grants.suspend":
            return leash.grants.suspend(step["id"], **status_options(step.get("options")))
        if op == "grants.resume":
            return leash.grants.resume(step["id"], **status_options(step.get("options")))
        if op == "grants.revoke":
            return leash.grants.revoke(step["id"], **status_options(step.get("options")))
        if op == "grants.revokeAgent":
            options = step.get("options") or {}
            return leash.grants.revoke_agent(
                step["agentId"], tenant_id=options.get("tenantId"), **status_options(options)
            )
        if op == "grants.get":
            return leash.grants.get(step["id"])
        if op == "grants.find":
            return leash.grants.find(_principal(step["principal"]))
        if op == "grants.list":
            query = step.get("query") or {}
            return leash.grants.list(
                tenant_id=query.get("tenantId"),
                agent_id=query.get("agentId"),
                user_id=query.get("userId"),
                status=query.get("status"),
            )
        if op == "grants.usage":
            return leash.grants.usage(step["id"])
        if op == "authorize":
            request = step["request"]
            decision = leash.authorize(
                _principal(request.get("principal")),
                request.get("action"),
                request.get("input"),
                wait_for_approval_ms=request.get("waitForApprovalMs", 0),
            )
            if isinstance(decision, Allowed):
                then = step.get("then")
                if then == "complete":
                    decision.complete()
                elif then == "release":
                    decision.release()
                elif isinstance(then, dict):
                    decision.fail(then["fail"])
            return decision
        if op in ("approvals.approve", "approvals.reject"):
            options = step.get("options") or {}
            decide = leash.approvals.approve if op == "approvals.approve" else leash.approvals.reject
            return decide(step["id"], by=options.get("by"), note=options.get("note"))
        if op == "approvals.get":
            return leash.approvals.get(step["id"])
        if op == "approvals.list":
            query = step.get("query") or {}
            return leash.approvals.list(
                tenant_id=query.get("tenantId"), grant_id=query.get("grantId"), status=query.get("status")
            )
        if op == "record.verify":
            query = step.get("query") or {}
            return leash.record.verify(tenant_id=query.get("tenantId"), expect=query.get("expect"))
        if op == "record.checkpoint":
            query = step.get("query") or {}
            return leash.record.checkpoint(tenant_id=query.get("tenantId"))
        if op == "record.read":
            query = step.get("query") or {}
            return leash.record.read(
                limit=query.get("limit"),
                tenant_id=query.get("tenantId"),
                from_seq=query.get("fromSeq"),
                agent_id=query.get("agentId"),
                grant_id=query.get("grantId"),
                types=query.get("types"),
                since=query.get("since"),
                until=query.get("until"),
            )
        raise RuntimeError("the scenario has an unknown step: %s" % op)

    results: list[Any] = []
    for raw in scenario["steps"]:
        step = resolve({key: value for key, value in raw.items() if key not in ("as", "expect")})
        try:
            result: dict[str, Any] = {"ok": _plain(run(step))}
        except LeashError as error:
            result = {"error": {"code": error.code, "message": error.message}}
        if "as" in raw:
            saved[raw["as"]] = result.get("ok")
        results.append(result)

    records: dict[str, list[str]] = {}
    for tenant in leash.record.tenants():
        records[tenant] = [line[:-1] for line in leash.record.export(tenant_id=tenant)]
    stored = {item.key: item.value for item in store.list("")}
    return {"results": results, "records": records, "store": stored, "problems": problems}
