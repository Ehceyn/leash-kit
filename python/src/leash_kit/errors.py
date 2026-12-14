"""The one error type the kit raises on purpose."""

from __future__ import annotations

__all__ = ["LeashError"]


class LeashError(Exception):
    """Something the kit refuses, with a ``code`` that says what kind of problem it is.

    Codes: ``invalid_request``, ``invalid_grant``, ``grant_exists``,
    ``not_found``, ``wrong_state``, ``identity``, ``conflict``, ``store``.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
