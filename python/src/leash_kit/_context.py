"""What the parts of the kit share, and how stored grants and requests are read. Internal."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Optional

from .canonical import json_numbers
from .errors import LeashError
from .policy import check_limits, check_rules
from .record import RecordLog
from .store import Store, StoredItem
from .util import is_iso_time, keys

#: How often an operation is tried again when the store changed under it.
RETRIES = 20

_GRANT_STATUSES = ("active", "suspended", "revoked")
_APPROVAL_STATUSES = ("pending", "approved", "rejected", "cancelled", "expired", "used")


@dataclass
class Context:
    store: Store
    log: RecordLog
    #: The current time, as text.
    now: Callable[[], str]
    #: Makes a new id that starts with the prefix.
    new_id: Callable[[str], str]
    on_error: Callable[[BaseException, str], None]
    #: The actions the product has defined, or ``None`` when it has defined none.
    known_actions: Callable[[], Optional[set[str]]]
    approval_ttl_seconds: float
    approval_poll_ms: float
    notify: Optional[Callable[[Any], None]]


def discard(store: Store, key: str) -> None:
    """Removes an item whatever its version. Used for clearing up; failure is not an error."""
    for _ in range(3):
        item = store.get(key)
        if item is None:
            return
        if store.delete(key, item.version):
            return


def _is_one(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == 1


def read_grant(value: Any) -> dict[str, Any]:
    """Reads a stored grant. Raises if the store returned something that is not one."""
    if (
        not isinstance(value, dict)
        or not _is_one(value.get("v"))
        or not isinstance(value.get("id"), str)
        or not isinstance(value.get("agentId"), str)
        or not isinstance(value.get("userId"), str)
        or not isinstance(value.get("rules"), list)
        or not isinstance(value.get("limits"), list)
        or not (isinstance(value.get("status"), str) and value["status"] in _GRANT_STATUSES)
        or not ("expiresAt" not in value or is_iso_time(value["expiresAt"]))
    ):
        raise LeashError("store", "a stored grant is not in the expected form")
    # The rules and limits decide what an agent may do. They are checked again as they are
    # read, so that a stored rule the kit would never have written is refused and never half
    # understood. Their numbers are read as JSON holds them, which is how every other reader
    # of the store reads them.
    try:
        rules = check_rules(json_numbers(value["rules"]))
        limits = check_limits(json_numbers(value["limits"]))
    except LeashError:
        raise LeashError("store", "a stored grant is not in the expected form") from None
    return dict(value, rules=rules, limits=limits)


def read_approval(value: Any) -> dict[str, Any]:
    """Reads a stored approval request. Raises if the store returned something that is not one."""
    if (
        not isinstance(value, dict)
        or not _is_one(value.get("v"))
        or not isinstance(value.get("id"), str)
        or not isinstance(value.get("grantId"), str)
        or not isinstance(value.get("agentId"), str)
        or not isinstance(value.get("inputDigest"), str)
        or not (isinstance(value.get("status"), str) and value["status"] in _APPROVAL_STATUSES)
        or not is_iso_time(value.get("expiresAt"))
    ):
        raise LeashError("store", "a stored approval request is not in the expected form")
    return value


def _follow(store: Store, pointer_key: str) -> Optional[StoredItem]:
    pointer = store.get(pointer_key)
    if pointer is None:
        return None
    target = pointer.value.get("key") if isinstance(pointer.value, dict) else None
    if not isinstance(target, str):
        raise LeashError("store", "a stored pointer is not in the expected form")
    return store.get(target)


def load_grant(store: Store, grant_id: str) -> Optional[tuple[StoredItem, dict[str, Any]]]:
    """Finds a grant by its id.

    ``None`` when there is none, or when it has since been replaced by a newer grant.
    """
    item = _follow(store, keys.grant_id(grant_id))
    if item is None:
        return None
    grant = read_grant(item.value)
    return (item, grant) if grant["id"] == grant_id else None


def load_approval(store: Store, approval_id: str) -> Optional[tuple[StoredItem, dict[str, Any]]]:
    """Finds an approval request by its id.

    ``None`` when there is none, or when a newer request for the same call replaced it.
    """
    item = _follow(store, keys.approval_id(approval_id))
    if item is None:
        return None
    approval = read_approval(item.value)
    return (item, approval) if approval["id"] == approval_id else None
