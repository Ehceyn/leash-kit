"""leash-kit: limits, approvals, a tamper-evident record and an off switch for AI agents that act inside your product.

Start with ``Leash(store)``, give an agent a grant with
``leash.grants.create``, and put every action the agent can take through
``leash.run``. For MCP servers see ``leash_kit.mcp``.
"""

from .approvals import Approvals
from .canonical import call_digest, canonicalize, to_json
from .errors import LeashError
from .grants import KEEP, Grants
from .http import HttpAnswer, http_answer_for
from .identity import principal_from_claims
from .leash import Leash
from .limits import describe_limit
from .policy import Verdict, check_limits, check_rules, evaluate_rules
from .postgres import POSTGRES_SCHEMA, PostgresStore
from .record import GENESIS, Checkpoint, RecordLog, Verifier, VerifyProblem, VerifyResult, verify_entries
from .sqlite import SQLITE_SCHEMA, SqliteStore
from .store import MemoryStore, Store, StoredItem
from .types import Allowed, Approval, Decision, Denied, Done, Grant, LimitUsage, Pending, Principal

__version__ = "0.1.1"

__all__ = [
    "GENESIS",
    "KEEP",
    "POSTGRES_SCHEMA",
    "SQLITE_SCHEMA",
    "Allowed",
    "Approval",
    "Approvals",
    "Checkpoint",
    "Decision",
    "Denied",
    "Done",
    "Grant",
    "Grants",
    "HttpAnswer",
    "Leash",
    "LeashError",
    "LimitUsage",
    "MemoryStore",
    "Pending",
    "PostgresStore",
    "Principal",
    "RecordLog",
    "SqliteStore",
    "Store",
    "StoredItem",
    "Verdict",
    "Verifier",
    "VerifyProblem",
    "VerifyResult",
    "__version__",
    "call_digest",
    "canonicalize",
    "check_limits",
    "check_rules",
    "describe_limit",
    "evaluate_rules",
    "http_answer_for",
    "principal_from_claims",
    "to_json",
    "verify_entries",
]
