"""Assistant vocabulary: region aliases and terminology for Fortress_SICD."""
from __future__ import annotations

from typing import Mapping

from fortress._config import module_defaults


class FortressAssistantVocabulary:
    def region_aliases(self) -> Mapping[str, Mapping[str, float]]:
        return dict(module_defaults().get("assistant", {}).get("region_aliases", {}))

    def terminology(self) -> Mapping[str, str]:
        return dict(module_defaults().get("terminology", {}))
