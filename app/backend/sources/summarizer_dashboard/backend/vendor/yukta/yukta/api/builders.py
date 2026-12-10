"""
builders.py — Fluent, programmatic builders for Yukta ecosystems.

Hand-authoring an ecosystem means writing many granular YAML/Markdown files with
implicit schemas and manual cross-references. These builders let you define a full
ecosystem in Python with a fluent API, validate it eagerly (fail-fast), and then
**save it to the standard ecosystem directory layout**. The existing
``load_ecosystem()`` + ``run_team()`` path runs it unchanged.

Design
------
- Each builder accumulates the existing api.models dataclasses (AgentData, TeamData,
  ToolData, SkillData, SystemConfig, BootstrapConfig) — no parallel schema.
- ``EcosystemBuilder`` is the orchestrating builder. ``.add_tool/.add_skill/.add_agent
  /.add_team`` register components; ``.validate()`` runs the existing
  ``validate_ecosystem`` over the in-memory objects; ``.save(path)`` writes the
  directory and reuses ``generate_index`` for skills-box/index.yaml.
- ``ToolBuilder.from_function(fn)`` derives ``function_path`` and parameters via
  introspection and verifies the path is importable at build time — closing the
  silent failure where a bad function_path only errors deep in transform_tool.

Example
-------
    from yukta.api import EcosystemBuilder, ToolBuilder, AgentSpecBuilder, TeamSpecBuilder

    def add(a: int, b: int) -> int:
        return a + b

    eco = (
        EcosystemBuilder("calc-eco")
        .add_tool(ToolBuilder("adder", "Add two integers").from_function(add))
        .add_agent(AgentSpecBuilder("lead", "Coordinator", level="lead"))
        .add_agent(AgentSpecBuilder("worker", "Calculator", level="junior", tools=["adder"]))
        .add_team(TeamSpecBuilder("calc-team", "Calc Team", leader_id="lead",
                                  members=["lead", "worker"]))
    )
    eco.save("./calc-eco")            # writes the full YAML tree + index
    ecosystem = eco.save_and_load("./calc-eco")   # save + load runtime dict
"""

from __future__ import annotations

import importlib
import inspect
import logging
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

import yaml

from .models import (
    AgentData,
    AgentLevel,
    BootstrapConfig,
    SkillData,
    SystemConfig,
    TeamData,
    TeamStructure,
    ToolData,
    ToolParameterData,
    ToolType,
)

logger = logging.getLogger("yukta.builders")

# Python type → JSON-schema parameter type used by tool parameters.
_PY_TYPE_TO_PARAM: Dict[Any, str] = {
    str: "string",
    int: "integer",
    float: "number",
    bool: "boolean",
    dict: "object",
    list: "array",
}


# ── Tool ──────────────────────────────────────────────────────────────────────

class ToolBuilder:
    """Fluent builder for a ToolData (emitted as tools/<id>.yaml)."""

    def __init__(self, tool_id: str, description: str = "") -> None:
        self._tool_id = tool_id
        self._description = description
        self._parameters: List[ToolParameterData] = []
        self._returns = "string"
        self._tool_type = ToolType.CUSTOM
        self._function_path: Optional[str] = None

    def description(self, text: str) -> "ToolBuilder":
        self._description = text
        return self

    def param(
        self,
        name: str,
        type: str = "string",
        required: bool = False,
        description: str = "",
        default: Any = None,
        enum: Optional[List[Any]] = None,
    ) -> "ToolBuilder":
        self._parameters.append(ToolParameterData(
            name=name, type=type, description=description,
            required=required, default=default, enum=enum,
        ))
        return self

    def returns(self, description: str) -> "ToolBuilder":
        self._returns = description
        return self

    def tool_type(self, tool_type: Union[str, ToolType]) -> "ToolBuilder":
        self._tool_type = (
            tool_type if isinstance(tool_type, ToolType) else ToolType.from_str(tool_type)
        )
        return self

    def function_path(self, path: str) -> "ToolBuilder":
        self._function_path = path
        return self

    def from_function(self, fn: Any, *, infer_params: bool = True) -> "ToolBuilder":
        """Derive function_path + parameters from a live callable.

        Sets ``function_path`` to ``"<module>:<qualname>"`` and, unless params were
        already supplied, infers parameters from the signature + type hints.
        """
        if not callable(fn):
            raise ValueError("from_function() requires a callable")
        module = getattr(fn, "__module__", None)
        qualname = getattr(fn, "__qualname__", getattr(fn, "__name__", None))
        if not module or not qualname:
            raise ValueError("Cannot derive function_path: callable lacks __module__/__qualname__")
        self._function_path = f"{module}:{qualname}"
        if not self._description:
            self._description = (inspect.getdoc(fn) or "").strip().split("\n", 1)[0] or self._tool_id

        if infer_params and not self._parameters:
            try:
                sig = inspect.signature(fn)
            except (TypeError, ValueError):
                sig = None
            if sig is not None:
                for pname, p in sig.parameters.items():
                    if pname in ("self", "cls") or p.kind in (
                        inspect.Parameter.VAR_POSITIONAL,
                        inspect.Parameter.VAR_KEYWORD,
                    ):
                        continue
                    ptype = _PY_TYPE_TO_PARAM.get(
                        p.annotation if p.annotation is not inspect.Parameter.empty else str,
                        "string",
                    )
                    required = p.default is inspect.Parameter.empty
                    default = None if required else p.default
                    self._parameters.append(ToolParameterData(
                        name=pname, type=ptype, description="",
                        required=required, default=default, enum=None,
                    ))
        return self

    def build(self) -> ToolData:
        if not self._tool_id or not self._tool_id.strip():
            raise ValueError("ToolBuilder: tool_id is required")
        if not self._description or not self._description.strip():
            raise ValueError(f"Tool '{self._tool_id}': description is required")
        # Fail-fast: a custom tool's function_path must be importable.
        if self._tool_type == ToolType.CUSTOM and self._function_path:
            _assert_importable(self._function_path, self._tool_id)
        return ToolData(
            tool_id=self._tool_id,
            description=self._description.strip(),
            parameters=list(self._parameters),
            returns=self._returns,
            tool_type=self._tool_type,
            function_path=self._function_path,
        )


# ── Skill ─────────────────────────────────────────────────────────────────────

class SkillBuilder:
    """Fluent builder for a SkillData (emitted as skills/<id>/SKILL.md)."""

    def __init__(self, skill_id: str, description: str = "", category: str = "process") -> None:
        self._skill_id = skill_id
        self._name = skill_id
        self._description = description
        self._category = category
        self._version = "1.0.0"
        self._overview = ""
        self._when = ""
        self._steps: List[tuple] = []
        self._checklist: List[str] = []
        self._raw_body: Optional[str] = None

    def name(self, name: str) -> "SkillBuilder":
        self._name = name
        return self

    def description(self, text: str) -> "SkillBuilder":
        if len(text) > 150:
            raise ValueError(
                f"Skill '{self._skill_id}': description exceeds 150 chars ({len(text)})."
            )
        self._description = text
        return self

    def category(self, category: str) -> "SkillBuilder":
        self._category = category
        return self

    def overview(self, text: str) -> "SkillBuilder":
        self._overview = text
        return self

    def when_to_use(self, text: str) -> "SkillBuilder":
        self._when = text
        return self

    def step(self, title: str, body: str) -> "SkillBuilder":
        self._steps.append((title, body))
        return self

    def checklist(self, items: List[str]) -> "SkillBuilder":
        self._checklist = list(items)
        return self

    def body(self, markdown: str) -> "SkillBuilder":
        """Set the full markdown body directly, bypassing the structured sections."""
        self._raw_body = markdown
        return self

    def _render_body(self) -> str:
        if self._raw_body is not None:
            return self._raw_body.strip()
        parts: List[str] = [f"# {self._name}", ""]
        if self._overview:
            parts += ["## Overview", self._overview, ""]
        if self._when:
            parts += ["## When to Use", self._when, ""]
        if self._steps:
            parts += ["## The Process", ""]
            for i, (title, sbody) in enumerate(self._steps, 1):
                parts += [f"### Step {i}: {title}", sbody, ""]
        if self._checklist:
            parts += ["## Checklist"]
            parts += [f"- [ ] {item}" for item in self._checklist]
            parts += [""]
        return "\n".join(parts).strip()

    def build(self) -> SkillData:
        if not self._skill_id or not self._skill_id.strip():
            raise ValueError("SkillBuilder: skill_id is required")
        if not self._description or not self._description.strip():
            raise ValueError(f"Skill '{self._skill_id}': description is required")
        return SkillData(
            skill_id=self._skill_id,
            name=self._name,
            description=self._description,
            version=self._version,
            category=self._category,
            content=self._render_body(),
        )

    def render_markdown(self) -> str:
        """Render the full SKILL.md text (frontmatter + body)."""
        skill = self.build()
        frontmatter = {
            "name": skill.name,
            "description": skill.description,
            "version": skill.version,
            "category": skill.category,
        }
        fm = yaml.safe_dump(frontmatter, sort_keys=False, default_flow_style=False).strip()
        return f"---\n{fm}\n---\n\n{skill.content}\n"


# ── Agent ─────────────────────────────────────────────────────────────────────

class AgentSpecBuilder:
    """Fluent builder for an AgentData (emitted as agents/<id>.yaml).

    Named *AgentSpecBuilder* to avoid colliding with the runtime
    core.Agent.agent_builder.AgentBuilder which builds a live Agent.
    """

    def __init__(
        self,
        agent_id: str,
        role: str = "",
        *,
        level: Union[str, AgentLevel] = AgentLevel.JUNIOR,
        skills: Optional[List[str]] = None,
        tools: Optional[List[str]] = None,
    ) -> None:
        self._agent_id = agent_id
        self._role = role
        self._level = level if isinstance(level, AgentLevel) else AgentLevel.from_str(level)
        self._skills = list(skills or [])
        self._tools = list(tools or [])
        self._permissions: List[str] = []
        self._behaviors: List[str] = []
        self._context = ""
        self._team_memberships: List[str] = []
        self._team_leads: List[str] = []

    def role(self, role: str) -> "AgentSpecBuilder":  # type: ignore[no-redef]
        self._role = role
        return self

    def level(self, level: Union[str, AgentLevel]) -> "AgentSpecBuilder":
        self._level = level if isinstance(level, AgentLevel) else AgentLevel.from_str(level)
        return self

    def skills(self, *skill_ids: str) -> "AgentSpecBuilder":
        self._skills.extend(skill_ids)
        return self

    def tools(self, *tool_ids: str) -> "AgentSpecBuilder":
        self._tools.extend(tool_ids)
        return self

    def permissions(self, *perms: str) -> "AgentSpecBuilder":
        self._permissions.extend(perms)
        return self

    def behaviors(self, *behaviors: str) -> "AgentSpecBuilder":
        self._behaviors.extend(behaviors)
        return self

    def context(self, text: str) -> "AgentSpecBuilder":
        self._context = text
        return self

    def member_of(self, *team_ids: str) -> "AgentSpecBuilder":
        self._team_memberships.extend(team_ids)
        return self

    def leads(self, *team_ids: str) -> "AgentSpecBuilder":
        self._team_leads.extend(team_ids)
        return self

    def build(self) -> AgentData:
        if not self._agent_id or not self._agent_id.strip():
            raise ValueError("AgentSpecBuilder: agent_id is required")
        if not self._role or not self._role.strip():
            raise ValueError(f"Agent '{self._agent_id}': role is required")
        return AgentData(
            agent_id=self._agent_id,
            role=self._role,
            level=self._level,
            skills=list(self._skills),
            tools=list(self._tools),
            permissions=list(self._permissions),
            behaviors=list(self._behaviors),
            context=self._context,
            team_memberships=list(self._team_memberships),
            team_leads=list(self._team_leads),
        )


# ── Team ──────────────────────────────────────────────────────────────────────

class TeamSpecBuilder:
    """Fluent builder for a TeamData (emitted as teams/<id>.yaml)."""

    def __init__(
        self,
        team_id: str,
        name: str = "",
        *,
        leader_id: str = "",
        members: Optional[List[str]] = None,
        structure: Union[str, TeamStructure] = TeamStructure.HIERARCHICAL,
    ) -> None:
        self._team_id = team_id
        self._name = name or team_id
        self._leader_id = leader_id
        self._members = list(members or [])
        self._structure = (
            structure if isinstance(structure, TeamStructure) else TeamStructure.from_str(structure)
        )
        self._purpose = ""
        self._capabilities: List[str] = []
        self._max_concurrent_agents = 0
        self._cascade_cancel_on_failure = False
        self._agent_dependencies: Dict[str, List[str]] = {}

    def leader(self, agent_id: str) -> "TeamSpecBuilder":
        self._leader_id = agent_id
        return self

    def members(self, *agent_ids: str) -> "TeamSpecBuilder":
        self._members.extend(agent_ids)
        return self

    def structure(self, structure: Union[str, TeamStructure]) -> "TeamSpecBuilder":
        self._structure = (
            structure if isinstance(structure, TeamStructure) else TeamStructure.from_str(structure)
        )
        return self

    def purpose(self, text: str) -> "TeamSpecBuilder":
        self._purpose = text
        return self

    def capabilities(self, *caps: str) -> "TeamSpecBuilder":
        self._capabilities.extend(caps)
        return self

    def max_concurrent(self, n: int) -> "TeamSpecBuilder":
        self._max_concurrent_agents = n
        return self

    def cascade_cancel(self, enabled: bool = True) -> "TeamSpecBuilder":
        self._cascade_cancel_on_failure = enabled
        return self

    def depends_on(self, agent_id: str, depends_on: List[str]) -> "TeamSpecBuilder":
        self._agent_dependencies[agent_id] = list(depends_on)
        return self

    def build(self) -> TeamData:
        if not self._team_id or not self._team_id.strip():
            raise ValueError("TeamSpecBuilder: team_id is required")
        if not self._leader_id:
            raise ValueError(f"Team '{self._team_id}': leader_id is required")
        members = list(self._members)
        if self._leader_id not in members:
            members.insert(0, self._leader_id)
        return TeamData(
            team_id=self._team_id,
            name=self._name,
            leader_id=self._leader_id,
            structure=self._structure,
            members=members,
            purpose=self._purpose,
            capabilities=list(self._capabilities),
            max_concurrent_agents=self._max_concurrent_agents,
            cascade_cancel_on_failure=self._cascade_cancel_on_failure,
            agent_dependencies=dict(self._agent_dependencies),
        )


# ── Ecosystem ───────────────────────────────────────────────────────────────

_SpecOrData = Any  # a *Builder, its *Data, or kwargs handled by add_* methods


class EcosystemBuilder:
    """Orchestrating builder that assembles components and saves an ecosystem tree."""

    def __init__(self, name: str = "yukta-ecosystem", version: str = "1.0.0") -> None:
        self._name = name
        self._version = version
        self._config: Optional[SystemConfig] = None
        self._bootstrap: Optional[BootstrapConfig] = None
        self._tools: List[ToolData] = []
        self._skills: List[SkillData] = []
        self._agents: List[AgentData] = []
        self._teams: List[TeamData] = []

    # -- configuration -------------------------------------------------------
    def system(self, config: SystemConfig) -> "EcosystemBuilder":
        self._config = config
        return self

    def bootstrap(self, config: BootstrapConfig) -> "EcosystemBuilder":
        self._bootstrap = config
        return self

    # -- component registration ---------------------------------------------
    def add_tool(self, tool: Union[ToolBuilder, ToolData]) -> "EcosystemBuilder":
        self._tools.append(tool.build() if isinstance(tool, ToolBuilder) else tool)
        return self

    def add_skill(self, skill: Union[SkillBuilder, SkillData]) -> "EcosystemBuilder":
        self._skills.append(skill.build() if isinstance(skill, SkillBuilder) else skill)
        return self

    def add_agent(self, agent: Union[AgentSpecBuilder, AgentData]) -> "EcosystemBuilder":
        self._agents.append(agent.build() if isinstance(agent, AgentSpecBuilder) else agent)
        return self

    def add_team(self, team: Union[TeamSpecBuilder, TeamData]) -> "EcosystemBuilder":
        self._teams.append(team.build() if isinstance(team, TeamSpecBuilder) else team)
        return self

    # -- validation ----------------------------------------------------------
    def to_ecosystem_dict(self) -> Dict[str, Any]:
        """Return the in-memory ecosystem dict (same shape as load_ecosystem)."""
        return {
            "config": self._config or self._default_config(),
            "bootstrap": self._bootstrap or BootstrapConfig(),
            "skills": list(self._skills),
            "tools": list(self._tools),
            "agents": list(self._agents),
            "teams": list(self._teams),
        }

    def validate(self) -> "EcosystemBuilder":
        """Run validate_ecosystem over the in-memory objects; raise on any error."""
        from .validator import validate_ecosystem
        is_valid, errors = validate_ecosystem(self.to_ecosystem_dict())
        if not is_valid:
            raise ValueError(
                "EcosystemBuilder.validate() failed:\n  - " + "\n  - ".join(errors)
            )
        return self

    # -- persistence ---------------------------------------------------------
    def save(self, path: Union[str, Path], *, validate: bool = True, compile: bool = True) -> Path:
        """Write the full ecosystem directory tree under *path*.

        Steps:
          1. (optional) validate the in-memory ecosystem and raise on any error.
          2. write config/, bootstrap/, agents/, tools/, teams/, skills/.
          3. generate skills-box/index.yaml (the manifest).
          4. (optional) compile to build/ecosystem.yaml — the single validated
             snapshot that ``load_compiled_ecosystem`` / ``run_team`` can run from.
        """
        if validate:
            self.validate()

        root = Path(path)
        for sub in ("config", "bootstrap", "agents", "tools", "teams", "skills", "skills-box"):
            (root / sub).mkdir(parents=True, exist_ok=True)

        (root / "config" / "main.yaml").write_text(
            _dump(_config_to_yaml_dict(self._config or self._default_config())),
            encoding="utf-8",
        )
        (root / "bootstrap" / "using-yukta.yaml").write_text(
            _dump(_bootstrap_to_yaml_dict(self._bootstrap or BootstrapConfig())),
            encoding="utf-8",
        )
        for tool in self._tools:
            (root / "tools" / f"{tool.tool_id}.yaml").write_text(
                _dump(_tool_to_yaml_dict(tool)), encoding="utf-8")
        for agent in self._agents:
            (root / "agents" / f"{agent.agent_id}.yaml").write_text(
                _dump(_agent_to_yaml_dict(agent)), encoding="utf-8")
        for team in self._teams:
            (root / "teams" / f"{team.team_id}.yaml").write_text(
                _dump(_team_to_yaml_dict(team)), encoding="utf-8")
        for skill in self._skills:
            sdir = root / "skills" / skill.skill_id
            sdir.mkdir(parents=True, exist_ok=True)
            (sdir / "SKILL.md").write_text(_skill_to_markdown(skill), encoding="utf-8")

        # Reuse the existing index scanner / compiler rather than reimplementing them.
        from .compiler import generate_index, compile_ecosystem
        generate_index(root)
        if compile:
            compile_ecosystem(root)
        logger.info("Ecosystem written to %s", root)
        return root

    def save_and_load(self, path: Union[str, Path], *, validate: bool = True) -> Dict[str, Any]:
        """Save the tree, then load+return the runtime ecosystem dict (from the tree)."""
        root = self.save(path, validate=validate)
        from .reader import load_ecosystem
        return load_ecosystem(str(root / "config" / "main.yaml"))

    def save_and_load_compiled(self, path: Union[str, Path], *, validate: bool = True) -> Dict[str, Any]:
        """Save the tree (incl. build/ecosystem.yaml), then load+run from that compiled file."""
        root = self.save(path, validate=validate, compile=True)
        from .reader import load_compiled_ecosystem
        return load_compiled_ecosystem(str(root))

    # -- helpers -------------------------------------------------------------
    def _default_config(self) -> SystemConfig:
        return SystemConfig(
            system_name=self._name,
            system_version=self._version,
            skills_path="skills",
            skills_box="skills-box/index.yaml",
            agents_path="agents",
            tools_path="tools",
            teams_path="teams",
            bootstrap_path="bootstrap/using-yukta.yaml",
        )


# ── Serialization helpers ─────────────────────────────────────────────────────

def _dump(data: Dict[str, Any]) -> str:
    return yaml.safe_dump(data, sort_keys=False, default_flow_style=False)


def _drop_empty(d: Dict[str, Any]) -> Dict[str, Any]:
    """Drop keys whose value is an empty list/dict/string (keeps YAML tidy)."""
    return {k: v for k, v in d.items() if not (isinstance(v, (list, dict, str)) and len(v) == 0)}


def _tool_to_yaml_dict(tool: ToolData) -> Dict[str, Any]:
    params = []
    for p in tool.parameters:
        pd: Dict[str, Any] = {"name": p.name, "type": p.type}
        if p.description:
            pd["description"] = p.description
        pd["required"] = p.required
        if p.default is not None:
            pd["default"] = p.default
        if p.enum:
            pd["enum"] = p.enum
        params.append(pd)
    out: Dict[str, Any] = {
        "tool_id": tool.tool_id,
        "description": tool.description,
        "tool_type": tool.tool_type.value,
        "version": tool.version,
        "returns": tool.returns,
    }
    if tool.function_path:
        out["function_path"] = tool.function_path
    if params:
        out["parameters"] = params
    return out


def _agent_to_yaml_dict(agent: AgentData) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "agent_id": agent.agent_id,
        "role": agent.role,
        "level": agent.level.value,
        "version": agent.version,
        "skills": list(agent.skills),
        "tools": list(agent.tools),
        "permissions": list(agent.permissions),
        "behaviors": list(agent.behaviors),
        "team_memberships": list(agent.team_memberships),
        "team_leads": list(agent.team_leads),
    }
    if agent.context:
        out["context"] = agent.context
    return _drop_empty(out)


def _team_to_yaml_dict(team: TeamData) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "team_id": team.team_id,
        "name": team.name,
        "leader_id": team.leader_id,
        "structure": team.structure.value,
        "version": team.version,
        "members": list(team.members),
        "purpose": team.purpose,
        "capabilities": list(team.capabilities),
    }
    # Governance fields — only emit non-defaults to keep YAML clean.
    if team.max_concurrent_agents:
        out["max_concurrent_agents"] = team.max_concurrent_agents
    if team.cascade_cancel_on_failure:
        out["cascade_cancel_on_failure"] = team.cascade_cancel_on_failure
    if team.agent_dependencies:
        out["agent_dependencies"] = {k: list(v) for k, v in team.agent_dependencies.items()}
    return _drop_empty(out)


def _skill_to_markdown(skill: SkillData) -> str:
    frontmatter = {
        "name": skill.name,
        "description": skill.description,
        "version": skill.version,
        "category": skill.category,
    }
    fm = yaml.safe_dump(frontmatter, sort_keys=False, default_flow_style=False).strip()
    return f"---\n{fm}\n---\n\n{skill.content}\n"


def _config_to_yaml_dict(cfg: SystemConfig) -> Dict[str, Any]:
    return {
        "system": {"name": cfg.system_name, "version": cfg.system_version},
        "permissions": {"default_level": cfg.default_permission, "admin_role": cfg.admin_role},
        "logging": {
            "level": cfg.log_level,
            "output": cfg.log_output,
            "enable_logging": cfg.enable_logging,
            "enable_memory_logging": cfg.enable_memory_logging,
        },
        "agent": {
            "auto_save_chat_history": cfg.auto_save_chat,
            "chat_history_dir": cfg.chat_history_dir,
            "max_iter": cfg.max_iter,
        },
        "storage": {"backend": cfg.storage_backend, "path": cfg.storage_path},
        "monitoring": {
            "open_telemetry": cfg.open_telemetry,
            "phoenix_endpoint": cfg.phoenix_endpoint,
        },
        "ecosystem": {
            "skills_path": cfg.skills_path,
            "skills_box": cfg.skills_box,
            "agents_path": cfg.agents_path,
            "tools_path": cfg.tools_path,
            "teams_path": cfg.teams_path,
            "bootstrap_path": cfg.bootstrap_path,
        },
    }


def _bootstrap_to_yaml_dict(bs: BootstrapConfig) -> Dict[str, Any]:
    out = {
        "bootstrap_skill": bs.bootstrap_skill,
        "skill_path": bs.skill_path,
        "inject_at_start": bs.inject_at_start,
        "version": bs.version,
    }
    if bs.additional_context:
        out["additional_context"] = bs.additional_context
    return out


def _assert_importable(function_path: str, tool_id: str) -> None:
    """Raise ValueError if ``module:function`` cannot be imported/resolved."""
    if ":" not in function_path:
        raise ValueError(
            f"Tool '{tool_id}': function_path '{function_path}' must be 'module:function'"
        )
    module_path, _, func_name = function_path.partition(":")
    try:
        module = importlib.import_module(module_path)
    except ModuleNotFoundError as e:
        raise ValueError(
            f"Tool '{tool_id}': module '{module_path}' is not importable ({e})."
        ) from e
    if not hasattr(module, func_name.split(".")[0]):
        raise ValueError(
            f"Tool '{tool_id}': function '{func_name}' not found in module '{module_path}'."
        )


__all__ = [
    "ToolBuilder",
    "SkillBuilder",
    "AgentSpecBuilder",
    "TeamSpecBuilder",
    "EcosystemBuilder",
]
