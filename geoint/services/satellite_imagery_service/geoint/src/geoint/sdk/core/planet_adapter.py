"""Alias of geoint.modules.imagery.infrastructure.planet_adapter (see geoint.sdk.core)."""
import sys as _sys
from importlib import import_module as _import_module

_sys.modules[__name__] = _import_module("geoint.modules.imagery.infrastructure.planet_adapter")
