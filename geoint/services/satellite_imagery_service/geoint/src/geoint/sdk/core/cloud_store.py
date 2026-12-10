"""Alias of geoint.modules.imagery.cloud_store.nas (see geoint.sdk.core)."""
import sys as _sys
from importlib import import_module as _import_module

_sys.modules[__name__] = _import_module("geoint.modules.imagery.cloud_store.nas")
