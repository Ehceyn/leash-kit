"""Puts the test vectors into the source archive, so the tests in it can run.

The vectors are in ``spec/vectors`` at the top of the repository, beside
``python/``, because the TypeScript library is tested against the same files.
An archive of ``python/`` alone would carry tests that cannot find them.

Built from the repository, the archive takes the vectors from there and keeps
them as ``spec/vectors``. Built from an unpacked archive, they are already in
it, and ``pyproject.toml`` includes ``spec`` as it is.

Only the source archive uses this. The wheel holds the library and nothing else.
"""

from __future__ import annotations

import os
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class VectorsInTheArchive(BuildHookInterface):
    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        if os.path.isdir(os.path.join(self.root, "spec", "vectors")):
            return
        beside = os.path.normpath(os.path.join(self.root, os.pardir, "spec", "vectors"))
        if not os.path.isdir(beside):
            raise FileNotFoundError(
                "The source archive needs the test vectors, and spec/vectors was not found beside "
                f"{self.root}. Build it from a checkout of the whole repository."
            )
        build_data["force_include"][beside] = "spec/vectors"
