"""Small, framework-neutral contracts used by ADS-B agentic lanes."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Mapping, Sequence


ToolFunction = Callable[..., Awaitable[Any]]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: Sequence[Mapping[str, Any]]
    function: ToolFunction

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "parameters": [dict(param) for param in self.parameters],
            "function": self.function,
        }


def normalize_tool_spec(spec: ToolSpec | Mapping[str, Any]) -> ToolSpec:
    """Validate the public registered-tool shape before Yukta sees it."""
    if isinstance(spec, ToolSpec):
        tool = spec
    elif isinstance(spec, Mapping):
        tool = ToolSpec(
            name=str(spec.get("name", "")),
            description=str(spec.get("description", "")),
            parameters=spec.get("parameters", ()),
            function=spec.get("function"),  # type: ignore[arg-type]
        )
    else:
        raise TypeError("tools must be ToolSpec instances or mappings")
    if not tool.name or not callable(tool.function):
        raise ValueError("each tool requires a name and callable function")
    if not isinstance(tool.parameters, Sequence) or isinstance(tool.parameters, (str, bytes)):
        raise ValueError(f"tool {tool.name!r} parameters must be a sequence")
    if not all(isinstance(param, Mapping) and param.get("name") for param in tool.parameters):
        raise ValueError(f"tool {tool.name!r} has an invalid parameter definition")
    return tool
