"""Loading of the module's packaged JSON config (defaults, access policy)."""
from __future__ import annotations

import json
from functools import lru_cache
from importlib import resources
from typing import Any


@lru_cache(maxsize=None)
def _load(name: str) -> dict[str, Any]:
    with resources.files("fortress").joinpath("config", name).open("r", encoding="utf-8") as fh:
        return json.load(fh)


def module_defaults() -> dict[str, Any]:
    return json.loads(json.dumps(_load("module.defaults.json")))  # deep copy


def access_settings() -> dict[str, Any]:
    return json.loads(json.dumps(_load("access.json")))
