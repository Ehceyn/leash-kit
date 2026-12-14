"""The four things the kit does, start to finish, in one file: a grant with
limits, a risky action that waits for a person, the record, and the off
switch.

There is no agent and no network here. The calls an agent would make are
written out by hand, so that what the kit answers is easy to follow.

    python walkthrough.py
    python walkthrough.py record.jsonl    also writes the record to a file, to try "leash-kit verify" on
"""

import json
import sys

from leash_kit import Leash, MemoryStore, Principal, canonicalize, to_json, verify_entries

# ------------------------------------------------------------ the product

# A pretend bookkeeping product. Its real work is two lines long.
open_invoices = ["INV-1042", "INV-1043", "INV-1044"]
payments = []

leash = Leash(MemoryStore())

# Telling the kit which actions exist lets it refuse a grant with a misspelt action name.
leash.define_action("invoices.read")
leash.define_action("invoices.delete")
leash.define_action("transactions.categorise")
leash.define_action(
    "payments.create",
    # The call in words, for the person who is asked to approve it.
    describe=lambda input, args: "Pay %s EUR to %s" % (input["amount"], input["supplier"]),
)

# ------------------------------------------------------------- the grant


def say(text=""):
    print(text)


def short(id):
    return id[:11]


# The agent, and the person it works for. In a real product both come from the agent's access token.
assistant = Principal(agent_id="books-assistant", user_id="ada")

say("Ada lets her bookkeeping assistant work in her books, with limits.")
say()

grant = leash.grants.create(
    agent_id=assistant.agent_id,
    user_id=assistant.user_id,
    label="Bookkeeping assistant",
    rules=[
        {"action": ["invoices.read", "transactions.categorise"], "effect": "allow"},
        {"action": "payments.create", "effect": "allow"},
        {"action": "payments.create", "effect": "approve", "when": [{"arg": "amount", "op": "gt", "value": 500}]},
        {"action": "invoices.delete", "effect": "deny", "note": "Agents never delete invoices."},
    ],
    limits=[
        {"max": 50, "per": "day"},
        {"action": "payments.create", "max": 3000, "per": "day", "sum": "amount"},
    ],
)

say('  Grant %s for agent "%s", acting for "%s":' % (short(grant.id), grant.agent_id, grant.user_id))
for index, rule in enumerate(grant.rules):
    when = "".join(" when %s %s %s" % (c["arg"], c["op"], c["value"]) for c in rule.get("when", []))
    say("    rule %d: %s%s%s" % (index + 1, rule["effect"].ljust(8), ", ".join(rule["action"]), when))
for usage in leash.grants.usage(grant.id):
    say("    limit %d: %s" % (usage.limit, usage.description))

# ------------------------------------------------------------- the agent


def agent_calls(action, input, work):
    """One call by the agent: checked by the kit, carried out only if the kit lets it through."""
    say("  %s %s" % (action, canonicalize(to_json(input))))
    result = leash.run(assistant, action, input, work)
    if result.status == "done":
        say("    -> done: %s" % result.value)
    elif result.status == "pending":
        say("    -> waiting for a person (request %s)" % short(result.approval.id))
    else:
        say("    -> refused (%s): %s" % (result.code, result.message))


def pay(supplier, amount):
    def work():
        payments.append({"supplier": supplier, "amount": amount})
        return "paid %s to %s" % (amount, supplier)

    agent_calls("payments.create", {"supplier": supplier, "amount": amount}, work)


say()
say("The agent goes to work.")
say()
agent_calls("invoices.read", {}, lambda: "%d open invoices" % len(open_invoices))
agent_calls("invoices.delete", {"id": "INV-1042"}, lambda: "deleted")
pay("Hartmann GmbH", 120)
pay("Nordwind Logistik", 1200)

# ------------------------------------------------------------ the person

say()
say("Ada is asked, and says yes.")
say()
for request in leash.approvals.list(status="pending"):
    say('  Request %s from "%s": %s' % (short(request.id), request.agent_id, request.summary))
    leash.approvals.approve(request.id, by="ada", note="Agreed with Nordwind on the phone.")
    say("  approved by ada")

say()
say("The agent sends the same call again. The approval is good for one payment.")
say()
pay("Nordwind Logistik", 1200)
pay("Nordwind Logistik", 1200)

say()
say("One more payment would take the day over its cap of 3000. Nobody is asked to approve it.")
say()
pay("Hartmann GmbH", 1900)
say()
for usage in leash.grants.usage(grant.id):
    say("  limit %d: used %s of %s" % (usage.limit, usage.used, usage.max))
say("  Payments made: %s" % " + ".join(str(p["amount"]) for p in payments))

# --------------------------------------------------------- the off switch

say()
say("Ada switches the agent off. Her own account is untouched.")
say()
revoked = leash.grants.revoke(grant.id, by="ada", reason="Reviewing what it did.")
say("  Grant %s is %s." % (short(revoked.id), revoked.status))
agent_calls("invoices.read", {}, lambda: "%d open invoices" % len(open_invoices))

# -------------------------------------------------------------- the record

say()
say("Everything that happened is on record.")
say()
for entry in leash.record.read():
    what = entry.get("action", "")
    who = "by %s" % entry["by"] if "by" in entry else ""
    why = entry["reason"]["code"] if "reason" in entry else ""
    parts = [part for part in (what, who, why) if part != ""]
    say("  %s  %s %s" % (str(entry["seq"]).rjust(2), entry["type"].ljust(19), "  ".join(parts)))


def report(result):
    if result.ok:
        return "intact, %d entries" % result.checked
    problems = [p.problem if p.seq == 0 else "entry %d: %s" % (p.seq, p.problem) for p in result.problems]
    return "NOT intact: %s" % "; ".join(problems)


say()
say("  Checked: %s" % report(leash.record.verify()))
checkpoint = leash.record.checkpoint()
say("  Checkpoint: position %d, hash %s..." % (checkpoint.seq, checkpoint.hash[:16]))

# The record as an auditor would receive it: one entry per line.
lines = list(leash.record.export())
if len(sys.argv) > 1:
    # Exactly these characters: no translation of line ends.
    with open(sys.argv[1], "w", encoding="utf-8", newline="") as file:
        file.write("".join(lines))


def read(text):
    return [json.loads(line) for line in text]


say()
say("Someone edits the exported file: the payment of 1200 becomes 12.")
say()
at = next(i for i, line in enumerate(lines) if '"type":"action.allowed"' in line and '"amount":1200' in line)
edited = [line.replace('"amount":1200', '"amount":12') if i == at else line for i, line in enumerate(lines)]
say("  Checked: %s" % report(verify_entries(read(edited))))

say()
say("Someone cuts the last three entries off instead.")
say()
cut = lines[:-3]
say("  Checked without the checkpoint: %s" % report(verify_entries(read(cut))))
say("  Checked with the checkpoint:    %s" % report(verify_entries(read(cut), expect=checkpoint)))
