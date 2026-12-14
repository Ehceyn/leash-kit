"""A check for stores.

If you write a ``Store`` on your own database, run this against it: it
exercises every rule the kit relies on. ::

    from leash_kit.testing import check_store
    check_store(lambda: MyStore(test_database))

It raises an ``AssertionError`` naming the first rule that does not hold.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from typing import Any

from .store import Store

__all__ = ["check_store"]


def _check(condition: Any, rule: str) -> None:
    if not condition:
        raise AssertionError(rule)


def _same(actual: Any, expected: Any, rule: str) -> None:
    if actual != expected or type(actual) is not type(expected):
        raise AssertionError("%s (got %s, expected %s)" % (rule, _show(actual), _show(expected)))


def _show(value: Any) -> str:
    try:
        return json.dumps(value, sort_keys=True)
    except (TypeError, ValueError):
        return repr(value)


def check_store(create: Callable[[], Store]) -> None:
    """Runs the checks.

    ``create`` must return a fresh, empty store each time it is called.
    Stores that have a ``close`` method are closed afterwards.
    """
    for section in (_items, _versions, _isolation, _listing, _awkward_keys, _record, _races):
        store = create()
        try:
            section(store)
        finally:
            close = getattr(store, "close", None)
            if callable(close):
                close()


def _items(store: Store) -> None:
    _check(store.get("a") is None, "get of a key that was never written must answer None")
    _check(
        store.put("a", {"n": 1}, 5) is False,
        "put must refuse a key that does not exist when a version above 0 is expected",
    )
    _check(store.get("a") is None, "a refused put must not write anything")
    _check(store.put("a", {"n": 1}, 0) is True, "put with expected version 0 must create a key that does not exist")
    first = store.get("a")
    _check(first is not None, "get must return what was put")
    assert first is not None
    _same(first.key, "a", "get must return the key it was asked for")
    _same(first.value, {"n": 1}, "get must return the value that was put")
    _check(
        isinstance(first.version, int) and not isinstance(first.version, bool) and 0 < first.version <= 2**53 - 1,
        "a version must be a whole number above 0",
    )

    _check(store.put("a", {"n": 2}, 0) is False, "put with expected version 0 must refuse a key that exists")
    _check(
        store.put("a", {"n": 2}, first.version + 1000) is False,
        "put must refuse a version that is not the current one",
    )
    again = store.get("a")
    _same(None if again is None else again.value, {"n": 1}, "a refused put must leave the value as it was")
    _check(store.put("a", {"n": 2}, first.version) is True, "put must accept the current version")
    second = store.get("a")
    _check(second is not None, "get must return what was put")
    assert second is not None
    _same(second.value, {"n": 2}, "get must return the value that was put last")
    _check(second.version != first.version, "the version must change on every write")
    _check(store.put("a", {"n": 3}, first.version) is False, "put must refuse a version that has been replaced")

    _check(store.delete("a", first.version) is False, "delete must refuse a version that is not the current one")
    still = store.get("a")
    _same(None if still is None else still.value, {"n": 2}, "a refused delete must leave the value in place")
    _check(store.delete("a", second.version) is True, "delete must accept the current version")
    _check(store.get("a") is None, "a deleted key must be gone")
    _check(store.delete("a", second.version) is False, "delete of a key that is gone must answer False")
    _check(store.delete("never", 1) is False, "delete of a key that never existed must answer False")


def _versions(store: Store) -> None:
    seen: set[int] = set()
    for turn in range(3):
        _check(store.put("k", {"round": turn}, 0) is True, "put with expected version 0 must create a key")
        item = store.get("k")
        assert item is not None
        _check(
            item.version not in seen,
            "a key must never get the same version twice, also not after it was deleted and written again",
        )
        seen.add(item.version)
        _check(store.put("k", {"round": turn, "again": True}, item.version) is True, "put must accept the current version")
        item = store.get("k")
        assert item is not None
        _check(item.version not in seen, "a key must never get the same version twice")
        seen.add(item.version)
        _check(store.delete("k", item.version) is True, "delete must accept the current version")


def _isolation(store: Store) -> None:
    value: dict[str, Any] = {"list": [1, 2], "nested": {"a": "x"}}
    _check(store.put("v", value, 0) is True, "put must accept a value")
    value["list"].append(3)
    value["nested"]["a"] = "changed"
    read = store.get("v")
    assert read is not None
    _same(
        read.value,
        {"list": [1, 2], "nested": {"a": "x"}},
        "changing an object after putting it must not change what is stored",
    )
    read.value["list"].append(4)
    again = store.get("v")
    assert again is not None
    _same(
        again.value,
        {"list": [1, 2], "nested": {"a": "x"}},
        "changing an object that get returned must not change what is stored",
    )

    awkward: dict[str, Any] = {
        "text": 'Zo\xeb \u201cquoted\u201d \\ / \n tab\t \U0001f511 \x00 end',
        "numbers": [0, -1, 1.5, 199.99, 1e21, 1e-7, 9007199254740991, -9007199254740991],
        "flags": [True, False, None],
        "empty": {},
        "emptyList": [],
        "deep": {"a": {"b": {"c": {"d": [{"e": "f"}]}}}},
        "__proto__": "a key named __proto__",
    }
    _check(store.put("w", awkward, 0) is True, "put must accept a value with text and numbers of every kind")
    stored = store.get("w")
    assert stored is not None
    back = stored.value
    _same(sorted(back), sorted(awkward), "every key of a value must come back, including one named __proto__")
    for key in awkward:
        _check(
            back[key] == awkward[key],
            'the value under "%s" must come back exactly as it was written' % key,
        )
    _check(
        all(isinstance(flag, bool) or flag is None for flag in back["flags"]),
        "true, false and null must come back as what they were, not as numbers",
    )


def _listing(store: Store) -> None:
    everything = ["grant/a/1", "grant/a/2", "grant/b/1", "grant-id/x", "Grant/a/1", "grant/a%/1", "grant/a_/1", "usage/1"]
    for key in everything:
        _check(store.put(key, {"key": key}, 0) is True, "put must accept the key %s" % json.dumps(key))

    def keys_of(prefix: str) -> list[str]:
        return sorted(item.key for item in store.list(prefix))

    _same(keys_of("grant/a/"), ["grant/a/1", "grant/a/2"], "list must return exactly the keys that start with the prefix")
    _same(
        keys_of("grant/"),
        sorted(["grant/a%/1", "grant/a/1", "grant/a/2", "grant/a_/1", "grant/b/1"]),
        "list must return exactly the keys that start with the prefix",
    )
    _same(keys_of("grant/a%"), ["grant/a%/1"], "list must treat % as an ordinary character")
    _same(keys_of("grant/a_"), ["grant/a_/1"], "list must treat _ as an ordinary character")
    _same(keys_of("Grant/"), ["Grant/a/1"], "list must tell capital letters from small ones")
    _same(keys_of("nothing/"), [], "list must return nothing for a prefix no key starts with")
    _same(keys_of(""), sorted(everything), "list with an empty prefix must return everything")
    found = store.list("usage/")
    _check(len(found) == 1, "list must return exactly the keys that start with the prefix")
    _same(found[0].value, {"key": "usage/1"}, "list must return the values")
    current = store.get("usage/1")
    assert current is not None
    _check(found[0].version == current.version, "list must return the same version as get")


def _awkward_keys(store: Store) -> None:
    keys = [
        "a b",
        "it's",
        'say "hi"',
        "\xfcn\xef/\u03ba\u03bb\u03b5\u03b9\u03b4\u03af/\U0001f511",
        "a%2Fb",
        "a\\b",
        "tab\there",
        "\xff/x",
        "x/\xff",
        "\U0001f511/x",
    ]
    for index, key in enumerate(keys):
        _check(store.put(key, {"index": index}, 0) is True, "put must accept the key %s" % json.dumps(key))
    for index, key in enumerate(keys):
        item = store.get(key)
        _same(None if item is None else item.value, {"index": index}, "get must find the key %s" % json.dumps(key))
    _same(
        [item.key for item in store.list("\xfcn\xef/")],
        ["\xfcn\xef/\u03ba\u03bb\u03b5\u03b9\u03b4\u03af/\U0001f511"],
        "list must work for keys beyond ASCII",
    )
    _same(
        [item.key for item in store.list("\xff")],
        ["\xff/x"],
        "list must work for a prefix that ends in a character beyond ASCII",
    )
    _same([item.key for item in store.list("\U0001f511")], ["\U0001f511/x"], "list must work for a prefix beyond the basic plane")
    _check(store.get("A B") is None, "keys must be told apart by capital and small letters")


def _record(store: Store) -> None:
    _check(store.head("c") is None, "head of a chain with no entries must answer None")
    _same(store.read("c", 1, 10), [], "read of a chain with no entries must answer an empty list")
    _same(store.chains(), [], "chains must be empty before anything was appended")
    _check(store.append("c", 2, {"seq": 2}) is False, "append must refuse position 2 in a chain with no entries")
    _check(store.append("c", 0, {"seq": 0}) is False, "append must refuse position 0")
    _check(
        store.append("c", 1, {"seq": 1, "text": "one"}) is True,
        "append must accept position 1 in a chain with no entries",
    )
    _check(store.append("c", 1, {"seq": 1, "text": "other"}) is False, "append must refuse a position that is taken")
    _check(store.append("c", 3, {"seq": 3}) is False, "append must refuse a position that leaves a gap")
    _check(store.append("c", 2, {"seq": 2, "text": "two"}) is True, "append must accept the next position")
    _check(store.append("c", 3, {"seq": 3, "text": "three"}) is True, "append must accept the next position")
    _same(store.head("c"), {"seq": 3, "text": "three"}, "head must return the last entry")
    _same(
        store.read("c", 1, 10),
        [{"seq": 1, "text": "one"}, {"seq": 2, "text": "two"}, {"seq": 3, "text": "three"}],
        "read must return the entries in order",
    )
    _same(
        store.read("c", 2, 1),
        [{"seq": 2, "text": "two"}],
        "read must start at the position asked for and respect the limit",
    )
    _same(store.read("c", 4, 10), [], "read past the end must answer an empty list")
    _same(store.read("c", 1, 0), [], "read with limit 0 must answer an empty list")

    # Chains do not share positions. Their names can be anything, including nothing.
    names = ["", "tenant/with/slashes", "\xdcn\xef \U0001f511", "C"]
    for chain in names:
        _check(store.append(chain, 1, {"chain": chain}) is True, "append must accept the chain name %s" % json.dumps(chain))
        _same(store.head(chain), {"chain": chain}, "head must return the last entry of the chain it was asked for")
    head = store.head("c")
    _check(head is not None and head["seq"] == 3, "chains must be told apart by capital and small letters")
    _same(sorted(store.chains()), sorted(names + ["c"]), "chains must name every chain that has entries")

    entry: dict[str, Any] = {
        "seq": 4,
        "input": {"amount": 199.99, "big": 1e21, "text": "Zo\xeb \U0001f511 \n", "list": [None, True]},
    }
    _check(store.append("c", 4, entry) is True, "append must accept the next position")
    entry["input"]["amount"] = 0
    _same(
        store.head("c"),
        {"seq": 4, "input": {"amount": 199.99, "big": 1e21, "text": "Zo\xeb \U0001f511 \n", "list": [None, True]}},
        "an entry must come back exactly as it was written, whatever happens to the object afterwards",
    )


def _together(count: int, work: Callable[[int], bool]) -> list[bool]:
    """Runs the work from many threads at the same moment."""
    results: list[Any] = [None] * count
    start = threading.Barrier(count)

    def one(index: int) -> None:
        try:
            start.wait(timeout=30)
            results[index] = work(index)
        except BaseException as error:  # noqa: BLE001 - reported below, from the thread that asked
            results[index] = error

    threads = [threading.Thread(target=one, args=(index,)) for index in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    for result in results:
        if isinstance(result, BaseException):
            raise AssertionError("a store must be usable from several threads at once: %r" % (result,)) from result
    return results


def _races(store: Store) -> None:
    creates = _together(20, lambda n: store.put("race", {"n": n}, 0))
    _check(creates.count(True) == 1, "of many puts that expect the same version, exactly one must win")

    item = store.get("race")
    assert item is not None
    version = item.version
    updates = _together(20, lambda n: store.put("race", {"n": n, "updated": True}, version))
    _check(updates.count(True) == 1, "of many puts that expect the same version, exactly one must win")

    appends = _together(20, lambda n: store.append("race", 1, {"n": n}))
    _check(appends.count(True) == 1, "of many appends at the same position, exactly one must win")
    _check(len(store.read("race", 1, 10)) == 1, "of many appends at the same position, exactly one must be stored")
