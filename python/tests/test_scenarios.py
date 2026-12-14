"""Whole scenarios, which must come out the same here as in the TypeScript library: every answer, every record
line and everything that is stored."""

from __future__ import annotations

import pytest

from conftest import load, same
from leash_kit import SqliteStore
from leash_kit.canonical import canonicalize
from scenario import run_scenario

SCENARIOS = ["scenario-bookkeeping.json", "scenario-signed.json"]


def check(scenario, outcome):
    assert outcome["problems"] == []
    assert len(outcome["results"]) == len(scenario["steps"])
    for index, (step, result) in enumerate(zip(scenario["steps"], outcome["results"])):
        try:
            same(result, step["expect"])
        except AssertionError as error:
            raise AssertionError("step %d (%s) of %s: %s" % (index + 1, step["op"], scenario["name"], error)) from error
    assert sorted(outcome["records"]) == sorted(scenario["records"])
    for chain, lines in scenario["records"].items():
        ours = outcome["records"][chain]
        for position, (mine, theirs) in enumerate(zip(ours, lines)):
            assert mine == theirs, "entry %d of the record of %r" % (position + 1, chain)
        assert len(ours) == len(lines)
    assert sorted(outcome["store"]) == sorted(scenario["store"])
    for key, value in scenario["store"].items():
        assert canonicalize(outcome["store"][key]) == canonicalize(value), key


@pytest.mark.parametrize("name", SCENARIOS)
def test_scenario_in_memory(name):
    scenario = load(name)
    assert len(scenario["steps"]) >= 20
    check(scenario, run_scenario(scenario))


@pytest.mark.parametrize("name", SCENARIOS)
def test_scenario_on_sqlite(name):
    scenario = load(name)
    with SqliteStore(":memory:") as store:
        check(scenario, run_scenario(scenario, store))


def test_scenario_on_a_sqlite_file(tmp_path):
    scenario = load("scenario-bookkeeping.json")
    with SqliteStore(str(tmp_path / "leash.db")) as store:
        check(scenario, run_scenario(scenario, store))
