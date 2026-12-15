"""Every call that docs/guide.md and the READMEs show, run once, so that the
documentation cannot name an option that does not exist. It prints nothing
but "ok".

    python guide_check.py
"""

import asyncio
import datetime
import json
import os
import secrets
import threading
import time

from mcp.server.auth.provider import AccessToken

from leash_kit import (
    KEEP,
    Leash,
    LeashError,
    MemoryStore,
    PostgresStore,
    Principal,
    SqliteStore,
    http_answer_for,
    principal_from_claims,
    to_json,
    verify_entries,
)
from leash_kit.mcp import guard, principal_from_access_token, tool_result_for
from leash_kit.testing import check_store

# ----------------------------------------------------------- setting up

asked = []
seen = []
problems = []
invoices_in_db = {"INV-1043": {"amount": 1200, "supplier": "Nordwind Logistik"}}

leash = Leash(
    MemoryStore(),
    record_key="a secret of at least sixteen bytes",
    approval_ttl_seconds=4 * 3600,
    notify=asked.append,
    on_record=seen.append,
    on_error=lambda error, context: problems.append("%s: %s" % (context, error)),
)

leash.define_action("invoices.read", title="Read invoices")
leash.define_action(
    "invoices.pay",
    title="Pay an invoice",
    # What the rules may look at: the input, plus facts the input does not carry.
    args=lambda input, principal: {**input, "amount": invoices_in_db[input["invoice_id"]]["amount"]},
    describe=lambda input, args: "Pay invoice %s (%s EUR)" % (input["invoice_id"], args["amount"]),
)
leash.define_action(
    "employees.update",
    # What the kit keeps of the input, in the record and in approval requests.
    redact=lambda input: {**input, "iban": "(left out)"},
)

# ---------------------------------------------------------------- grants

who = Principal(agent_id="books-assistant", user_id="ada", tenant_id="acme")
grant = leash.grants.create(
    agent_id="books-assistant",
    user_id="ada",
    tenant_id="acme",
    label="Bookkeeping assistant",
    rules=[
        {"action": "invoices.read", "effect": "allow"},
        {"action": "invoices.pay", "effect": "allow"},
        {"action": "invoices.pay", "effect": "approve", "when": [{"arg": "amount", "op": "gt", "value": 500}]},
        {"action": "employees.*", "effect": "allow"},
    ],
    limits=[
        {"max": 100, "per": "day"},
        {"action": "invoices.pay", "max": 3000, "per": "day", "sum": "amount"},
    ],
    expires_at=datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=30),
    by="ada",
)
assert leash.grants.get(grant.id).id == grant.id
assert leash.grants.find(who).id == grant.id
assert len(leash.grants.list(tenant_id="acme", status="active")) == 1
try:
    leash.grants.create(agent_id="x", user_id="ada", rules=[{"action": "invoices.raed", "effect": "allow"}])
    raise AssertionError("a misspelt action was accepted")
except LeashError as error:
    assert error.code == "invalid_grant"

# ------------------------------------------------------------- the guard

paid = []


def pay():
    paid.append("INV-1043")
    return "paid"


first = leash.run(who, "invoices.pay", {"invoice_id": "INV-1043"}, pay)
assert first.status == "pending"
assert len(asked) == 1 and asked[0].summary == "Pay invoice INV-1043 (1200 EUR)"

# --------------------------------------------------------------- approvals

waiting = leash.approvals.list(tenant_id="acme", status="pending")
assert len(waiting) == 1
assert leash.approvals.get(waiting[0].id).status == "pending"
leash.approvals.approve(waiting[0].id, by="ada", note="Agreed on the phone.")
second = leash.run(who, "invoices.pay", {"invoice_id": "INV-1043"}, pay)
assert second.status == "done" and second.value == "paid"
assert paid == ["INV-1043"]

# Waiting for the person inside the call. The wait holds the calling thread.
answers = []
third = threading.Thread(
    target=lambda: answers.append(
        leash.run(who, "invoices.pay", {"invoice_id": "INV-1043"}, lambda: "paid again", wait_for_approval_ms=5000)
    )
)
third.start()
while not leash.approvals.list(status="pending"):
    time.sleep(0.01)
leash.approvals.reject(leash.approvals.list(status="pending")[0].id, by="ada", note="Already paid.")
third.join()
assert answers[0].status == "denied" and answers[0].code == "approval_rejected"

# ------------------------------------------- authorize, for work that is not one function

decision = leash.authorize(who, "invoices.read", {})
assert decision.status == "allowed"
decision.complete()
other = leash.authorize(who, "invoices.read", {"page": 2})
other.release()
failing = leash.authorize(who, "invoices.read", {"page": 3})
failing.fail(RuntimeError("the database timed out"))

# Reading the handler's result: not every return value means "done".
outcome = leash.run(
    who,
    "invoices.read",
    {"page": 4},
    lambda: {"ok": False, "why": "nothing there"},
    outcome=lambda value: "completed" if value["ok"] else {"failed": value["why"]},
)
assert outcome.status == "done"

# Redaction: the record keeps what `redact` returned.
leash.run(who, "employees.update", {"id": 7, "iban": "DE02120300000000202051"}, lambda: "updated")
kept = leash.record.read(tenant_id="acme", types=["action.allowed"])[-1]
assert kept["input"] == {"id": 7, "iban": "(left out)"}

# ------------------------------------------------------------ async code


async def from_async_code():
    async def read():
        await asyncio.sleep(0)
        return "page 5"

    done = await leash.run_async(who, "invoices.read", {"page": 5}, read)
    assert done.status == "done" and done.value == "page 5"
    allowed = await leash.authorize_async(who, "invoices.read", {"page": 6})
    await allowed.complete_async()


asyncio.run(from_async_code())

# --------------------------------------------------------- HTTP and MCP

denied = leash.authorize(who, "invoices.delete", {})
assert denied.status == "denied"
assert http_answer_for(denied).status == 403
assert tool_result_for(denied).is_error is True
assert principal_from_claims({"sub": "ada", "client_id": "books-assistant", "org_id": "acme"}, tenant_claim="org_id") == who
assert principal_from_claims({"uid": "ada", "cid": "books-assistant"}, user_claim="uid", agent_claim="cid") == Principal(
    "books-assistant", "ada"
)
assert principal_from_claims({"sub": "ada", "azp": "gateway", "act": {"sub": "books-assistant"}}) == Principal(
    "books-assistant", "ada"
)
token = AccessToken(token="t", client_id="books-assistant", scopes=[], subject="ada", claims={"org_id": "acme"})
assert principal_from_access_token(token, tenant_claim="org_id") == who


@guard(
    leash,
    "invoices.read",
    # Your own way of knowing who is calling, when there is no access token to read.
    identify=lambda call: who,
    wait_for_approval_ms=0,
    approval_url=lambda approval: "https://books.example/approvals/%s" % approval.id,
)
def list_invoices(page: int) -> str:
    return "page %d" % page


assert list_invoices(page=7) == "page 7"

# ----------------------------------------------------------- the grant, later

usage = leash.grants.usage(grant.id)
assert usage[1].used == 1200
leash.grants.update(grant.id, by="ada", limits=[{"max": 200, "per": "day"}], label=None, expires_at=None)
leash.grants.update(grant.id, by="ada", rules=KEEP, label="Bookkeeping assistant")
leash.grants.suspend(grant.id, by="ada", reason="On holiday.")
assert leash.authorize(who, "invoices.read").status == "denied"
leash.grants.resume(grant.id, by="ada")
assert len(leash.grants.revoke_agent("books-assistant", by="security@books.example", reason="Incident 42.", tenant_id="acme")) == 1
try:
    leash.grants.revoke("gr_unknown", by="ada")
    raise AssertionError("revoking an unknown grant did not fail")
except LeashError as error:
    assert error.code == "not_found"

# ------------------------------------------------------------ the record

assert leash.record.tenants() == ["acme"]
since = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1)
entries = leash.record.read(tenant_id="acme", agent_id="books-assistant", since=since, limit=500)
assert len(entries) > 10
assert len(seen) == len(leash.record.read(tenant_id="acme"))
checkpoint = leash.record.checkpoint(tenant_id="acme")
assert leash.record.verify(tenant_id="acme", expect=checkpoint).ok
parsed = [json.loads(line) for line in leash.record.export(tenant_id="acme")]
assert verify_entries(parsed, key="a secret of at least sixteen bytes", expect=checkpoint).ok
assert not verify_entries(parsed).ok  # signed entries cannot be checked without the key
assert sum(1 for _ in leash.record.entries(tenant_id="acme", types=["action.denied"])) >= 2
assert len(list(leash.record.entries(tenant_id="acme", limit=3))) == 3

# ------------------------------------------------- the README, in its own order

# A tool is guarded, and then a grant is given that names other actions too.
fresh = Leash(MemoryStore())


@guard(fresh, "payments.create")
def pay_supplier(supplier: str, amount: float) -> str:
    return "paid"


fresh.grants.create(
    agent_id="books-assistant",
    user_id="ada",
    rules=[
        {"action": "invoices.read", "effect": "allow"},
        {"action": "payments.create", "effect": "allow"},
        {"action": "invoices.delete", "effect": "deny", "note": "Agents never delete invoices."},
    ],
)

# A whole number that JSON does not hold exactly is refused, not rounded.
assert to_json(2**53) == 2**53
try:
    to_json(2**53 + 1)
    raise AssertionError("a number JSON does not hold was taken")
except TypeError:
    pass

# ---------------------------------------------------------------- stores

check_store(MemoryStore)
check_store(lambda: SqliteStore(":memory:", busy_timeout_ms=1000))

# The store on PostgreSQL needs a server. Give its address in LEASH_KIT_POSTGRES_URL. Without it
# this part is left out, unless LEASH_KIT_REQUIRE_POSTGRES is set: then its absence is an error.
database_url = os.environ.get("LEASH_KIT_POSTGRES_URL")
if database_url is None:
    if os.environ.get("LEASH_KIT_REQUIRE_POSTGRES"):
        raise RuntimeError("LEASH_KIT_REQUIRE_POSTGRES is set, and LEASH_KIT_POSTGRES_URL is not")
else:
    import psycopg
    from psycopg_pool import ConnectionPool

    from leash_kit import POSTGRES_SCHEMA

    # It works in a schema of its own, which is dropped afterwards.
    schema = "leash_guide_" + secrets.token_hex(6)
    with psycopg.connect(database_url, autocommit=True) as owner:
        owner.execute("CREATE SCHEMA " + schema)
        pool = ConnectionPool(database_url, kwargs={"autocommit": True, "options": "-c search_path=" + schema}, open=True)
        try:
            store = PostgresStore(pool)
            store.setup()  # creates the tables if they are not there yet
            store.setup()
            # In migrations: the same tables, as text. Applying it again changes nothing.
            with pool.connection() as connection:
                connection.execute(POSTGRES_SCHEMA)

            on_postgres = Leash(store)
            reader = Principal("books-assistant", "ada")
            on_postgres.grants.create(
                agent_id="books-assistant",
                user_id="ada",
                rules=[{"action": "invoices.read", "effect": "allow"}],
                limits=[{"max": 1, "per": "grant"}],
            )
            assert on_postgres.run(reader, "invoices.read", {}, lambda: "read").status == "done"
            assert on_postgres.authorize(reader, "invoices.read", {}).status == "denied"
            assert on_postgres.record.verify().ok is True
        finally:
            pool.close()
            owner.execute("DROP SCHEMA %s CASCADE" % schema)

assert problems == [], problems
print("ok")
