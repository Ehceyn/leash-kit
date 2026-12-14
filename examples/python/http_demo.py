"""The same guard in front of an ordinary HTTP API, for products that let
agents in through their API instead of an MCP server. This starts the API,
makes the requests an agent would make, and prints the answers.

    python http_demo.py
"""

import json
import re
import sys
import threading
import traceback
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from leash_kit import Leash, LeashError, MemoryStore, http_answer_for, principal_from_claims

# ---------------------------------------------------------------- the kit

leash = Leash(MemoryStore())
leash.define_action(
    "payments.create", describe=lambda input, args: "Pay %s EUR to %s" % (input["amount"], input["supplier"])
)
leash.define_action("invoices.delete")

grant = leash.grants.create(
    agent_id="books-assistant",
    user_id="ada",
    rules=[
        {"action": "payments.create", "effect": "allow"},
        {"action": "payments.create", "effect": "approve", "when": [{"arg": "amount", "op": "gt", "value": 500}]},
    ],
    limits=[{"action": "payments.create", "max": 3000, "per": "day", "sum": "amount"}],
)

# ---------------------------------------------------------------- the API


def claims_of(authorization):
    """Stands in for the product's own check of the access token.

    It returns what a validated token says: who the person is (``sub``), and
    which application the token was issued to (``client_id``).
    """
    if authorization == "Bearer token-of-the-assistant":
        return {"sub": "ada", "client_id": "books-assistant"}
    return None


def as_json(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


class Api(BaseHTTPRequestHandler):
    def send(self, status, body, headers=None):
        data = as_json(body).encode("utf-8")
        self.send_response(status)
        for name, value in {"content-type": "application/json", **(headers or {})}.items():
            self.send_header(name, value)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def guarded(self, action, input, work):
        """One guarded action: checked by the kit, carried out only if the kit lets it through."""
        claims = claims_of(self.headers.get("authorization"))
        if claims is None:
            return self.send(401, {"error": "invalid_token"})
        try:
            result = leash.run(principal_from_claims(claims), action, input, work)
            if result.status == "done":
                return self.send(200, result.value)
            # Refused: 403. Waiting for a person: 202, and the agent sends the same request again later.
            answer = http_answer_for(
                result, approval_url=lambda approval: "https://books.example/approvals/%s" % approval.id
            )
            self.send(answer.status, answer.body, answer.headers)
        except Exception as error:
            # The check itself could not be completed (the store is down, say). That is never "allowed".
            traceback.print_exc()
            identity = isinstance(error, LeashError) and error.code == "identity"
            self.send(403 if identity else 503, {"error": "check_failed"})

    def do_POST(self):
        if self.path != "/payments":
            return self.send(404, {"error": "not_found"})
        length = int(self.headers.get("content-length") or 0)
        input = json.loads(self.rfile.read(length)) if length else {}
        self.guarded("payments.create", input, lambda: {"paid": input["amount"], "to": input["supplier"]})

    def do_DELETE(self):
        invoice = re.fullmatch(r"/invoices/([A-Z0-9-]+)", self.path)
        if invoice is None:
            return self.send(404, {"error": "not_found"})
        self.guarded("invoices.delete", {"id": invoice.group(1)}, lambda: {"deleted": invoice.group(1)})

    def log_message(self, format, *args):
        pass


api = ThreadingHTTPServer(("127.0.0.1", 0), Api)
threading.Thread(target=api.serve_forever, daemon=True).start()
base = "http://127.0.0.1:%d" % api.server_address[1]

# -------------------------------------------------------------- the agent


def say(text=""):
    # Ids and times differ from run to run. Leaving them out keeps the printout the same every time.
    text = re.sub(r"(gr|ap)_[0-9a-f]{32}", r"\1_...", text)
    sys.stdout.write(re.sub(r"\d{4}-\d\d-\d\dT[0-9:.]+Z", "<time>", text) + "\n")


def agent_sends(method, path, body=None, token="token-of-the-assistant"):
    headers = {"authorization": "Bearer %s" % token}
    data = None
    if body is not None:
        headers["content-type"] = "application/json"
        data = as_json(body).encode("utf-8")
    request = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        response = urllib.request.urlopen(request)
    except urllib.error.HTTPError as refused:
        response = refused
    with response:
        retry = response.headers.get("retry-after")
        say("%s %s%s" % (method, path, "" if body is None else " " + as_json(body)))
        say(
            "  %d%s %s"
            % (response.status, "" if retry is None else " (Retry-After: %s)" % retry, response.read().decode("utf-8"))
        )


agent_sends("POST", "/payments", {"supplier": "Hartmann GmbH", "amount": 120})
agent_sends("POST", "/payments", {"supplier": "Nordwind Logistik", "amount": 1200})

say()
say("Ada approves the request in the product. The agent sends the same request again.")
say()
for request in leash.approvals.list(status="pending"):
    leash.approvals.approve(request.id, by="ada")
agent_sends("POST", "/payments", {"supplier": "Nordwind Logistik", "amount": 1200})

say()
agent_sends("DELETE", "/invoices/INV-1042")
agent_sends("POST", "/payments", {"supplier": "Hartmann GmbH", "amount": 1900})
agent_sends("POST", "/payments", {"supplier": "Hartmann GmbH", "amount": 5}, token="something-else")

say()
say("Ada switches the agent off.")
say()
leash.grants.revoke(grant.id, by="ada")
agent_sends("POST", "/payments", {"supplier": "Hartmann GmbH", "amount": 5})

api.shutdown()
api.server_close()
