"""Process-wide handle to the active customer module (or none).

GeoInt-only deployments run with the *null runtime*: ``active`` is False and
every optional port is absent. Engines must treat a missing port as "feature
unavailable", never as an error at import time.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Optional

from .ports import AccessPolicy, AssistantVocabulary, CustomerHooks, ModuleManifest, MosaicBackend, SDK_VERSION
from .types import PublicInfo


class NoCustomerModule(RuntimeError):
    """Raised when an engine needs a customer port but no module is loaded."""


@dataclass
class CustomerRuntime:
    manifest: Optional[ModuleManifest] = None
    module_json: dict[str, Any] = field(default_factory=dict)
    defaults: dict[str, Any] = field(default_factory=dict)      # module.defaults.json
    access_settings: dict[str, Any] = field(default_factory=dict)  # effective access.json (+ env overrides)
    data_dir: str = ""
    access_engine: Any = None                                      # set by the access layer when active

    @property
    def active(self) -> bool:
        return self.manifest is not None

    @property
    def id(self) -> str:
        return self.manifest.id if self.manifest else ""

    @property
    def mosaic_backend(self) -> Optional[MosaicBackend]:
        return self.manifest.mosaic_backend if self.manifest else None

    @property
    def access_policy(self) -> Optional[AccessPolicy]:
        return self.manifest.access_policy if self.manifest else None

    @property
    def assistant_vocabulary(self) -> Optional[AssistantVocabulary]:
        return self.manifest.assistant_vocabulary if self.manifest else None

    @property
    def hooks(self) -> Optional[CustomerHooks]:
        return self.manifest.hooks if self.manifest else None

    @property
    def access_mode(self) -> str:
        return str(self.access_settings.get("mode", "off")) if self.active else "off"

    def public_info(self) -> Optional[PublicInfo]:
        if not self.manifest:
            return None
        if self.manifest.public_info is not None:
            info = self.manifest.public_info()
        else:
            info = PublicInfo(id=self.manifest.id, display_name=self.manifest.display_name, version=self.manifest.version)
        info.access_mode = self.access_mode
        info.sdk = SDK_VERSION
        info.api_prefix = self.manifest.api_prefix
        return info


_lock = threading.Lock()
_current: CustomerRuntime = CustomerRuntime()


def current() -> CustomerRuntime:
    return _current


def set_current(runtime: CustomerRuntime) -> None:
    global _current
    with _lock:
        _current = runtime


def reset() -> None:
    set_current(CustomerRuntime())


def require_mosaic_backend() -> MosaicBackend:
    backend = _current.mosaic_backend
    if backend is None:
        raise NoCustomerModule("No customer module providing a MosaicBackend is loaded")
    return backend
