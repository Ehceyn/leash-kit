"""Ada's side of the bookkeeping product, as a command line: give the grant,
decide requests, switch the agent off, read the record.

In a real product these are screens, behind the person's own login. They must
never be reachable with an agent's token: an agent that can approve its own
requests is not limited by them.

    python person.py <command>
"""

import os
import sys

from books import ASSISTANT_GRANT, create_leash
from leash_kit import LeashError, Principal, SqliteStore

USAGE = """Usage: python person.py <command>

  grant                 give the assistant its grant
  requests              what waits for a decision
  approve <request id>  say yes to a request
  reject <request id>   say no to a request
  usage                 how much of the limits is used
  off                   revoke the grant: the off switch
  record                print the record
  export <file>         write the record to a file, to check with "leash-kit verify <file>"
"""

who = Principal(agent_id=ASSISTANT_GRANT["agent_id"], user_id=ASSISTANT_GRANT["user_id"])


def current_grant(leash):
    grant = leash.grants.find(who)
    if grant is None:
        raise LeashError("not_found", "The assistant has no grant yet. Run: python person.py grant")
    return grant


def main(command=None, argument=None):
    with SqliteStore(os.environ.get("BOOKS_DB", "books.db")) as store:
        leash = create_leash(store)
        if command == "grant":
            grant = leash.grants.create(**ASSISTANT_GRANT)
            print('Grant %s given to "%s", acting for "%s".' % (grant.id, grant.agent_id, grant.user_id))
        elif command == "requests":
            requests = leash.approvals.list(status="pending")
            if not requests:
                print("Nothing waits for a decision.")
            for request in requests:
                print("%s  %s  (until %s)" % (request.id, request.summary or request.action, request.expires_at))
        elif command in ("approve", "reject") and argument is not None:
            decide = leash.approvals.approve if command == "approve" else leash.approvals.reject
            decided = decide(argument, by=who.user_id)
            print("Request %s is %s." % (decided.id, decided.status))
        elif command == "usage":
            for usage in leash.grants.usage(current_grant(leash).id):
                print("%s: used %s, %s left" % (usage.description, usage.used, usage.remaining))
        elif command == "off":
            grant = leash.grants.revoke(current_grant(leash).id, by=who.user_id, reason="Switched off from the command line.")
            print("Grant %s is %s. The assistant's next call will be refused." % (grant.id, grant.status))
        elif command == "record":
            for entry in leash.record.read():
                code = entry["reason"]["code"] if "reason" in entry else ""
                line = "%s  %s  %s %s %s" % (str(entry["seq"]).rjust(3), entry["time"], entry["type"].ljust(19), entry.get("action", ""), code)
                print(line.rstrip())
            check = leash.record.verify()
            if check.ok:
                print("Intact: %d entries." % check.checked)
            else:
                print("NOT intact: %s" % "; ".join(problem.problem for problem in check.problems))
        elif command == "export" and argument is not None:
            # newline="" keeps the line ends as the kit wrote them, on every system.
            with open(argument, "w", encoding="utf-8", newline="") as file:
                file.writelines(leash.record.export())
            checkpoint = leash.record.checkpoint()
            print("Wrote %s." % argument)
            if checkpoint is not None:
                print("Checkpoint: %d:%s" % (checkpoint.seq, checkpoint.hash))
        else:
            print(USAGE)
            return 2
    return 0


try:
    sys.exit(main(*sys.argv[1:3]))
except LeashError as error:
    # What the kit refuses on purpose comes with a message meant to be read.
    print(error, file=sys.stderr)
    sys.exit(1)
