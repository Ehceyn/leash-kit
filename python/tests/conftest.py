"""Shared by the tests: where the vectors are, and how to compare with them."""

from __future__ import annotations

import json
import pathlib
from typing import Any

import pytest

from leash_kit.canonical import canonicalize

PYTHON = pathlib.Path(__file__).resolve().parents[1]
ROOT = PYTHON.parent


def _vectors() -> pathlib.Path:
    """In the repository the vectors are in ``spec/``, beside ``python/``. A source archive carries its own copy."""
    own = PYTHON / "spec" / "vectors"
    return own if own.is_dir() else ROOT / "spec" / "vectors"


VECTORS = _vectors()


def load(name: str) -> Any:
    return json.loads((VECTORS / name).read_text(encoding="utf-8"))


def same(actual: Any, expected: Any) -> None:
    """Asserts that two JSON values are the same, comparing them in canonical form.

    Half a surrogate pair cannot be written in canonical form; such values are compared as they are.
    """
    try:
        left, right = canonicalize(actual), canonicalize(expected)
    except TypeError:
        assert actual == expected
        return
    if left != right:
        assert actual == expected  # shows where the two differ
        assert left == right


@pytest.fixture
def vectors():
    return load


@pytest.fixture
def postgres():
    """A PostgreSQL server to test against. See postgres_server.py for what it needs."""
    import postgres_server

    if postgres_server.URL is None:
        pytest.skip("set LEASH_KIT_POSTGRES_URL to run this")
    server = postgres_server.Server(postgres_server.URL)
    try:
        yield server
    finally:
        server.clean_up()
