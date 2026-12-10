"""
designer.py — Auto Team Designer: generates a TeamData + agent roster from a task description.

Given a plain-English task description, the designer produces a ready-to-run
ecosystem fragment (TeamData + List[AgentData]) without requiring the caller to
hand-craft YAML files.

Design
------
- ``design_team()`` is the main entry point. It accepts a task string and an
  optional LLM client.  When an LLM client is provided the design is produced by
  asking the model to emit a structured JSON blueprint; without one a sensible
  rule-based heuristic is used so callers can test without an LLM.
- The returned ``TeamDesign`` dataclass bundles the generated ``TeamData`` and
  ``List[AgentData]`` together with the original task and a short rationale.
- All generated agent_ids are stable (derived from role names) so the returned
  ecosystem fragment can be passed directly to ``run_team()``.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .models import AgentData, AgentLevel, TeamData, TeamStructure

logger = logging.getLogger("yukta.designer")


# ── Output dataclass ──────────────────────────────────────────────────────────

@dataclass
class TeamDesign:
    """The result produced by the auto team designer."""
    task: str
    team: TeamData
    agents: List[AgentData]
    rationale: str = ""

    def to_ecosystem_fragment(self) -> Dict[str, Any]:
        """
        Return a minimal ecosystem dict usable as the *ecosystem* argument to
        ``run_team()`` or ``LeaderCoordinator``.
        """
        return {
            "agents": self.agents,
            "skills": [],
            "tools": [],
            "config": None,
            "teams": [self.team],
        }


# ── Prompt sent to the LLM ────────────────────────────────────────────────────

_DESIGNER_PROMPT = """\
You are a team architect.  Given the task below, design the MINIMAL effective
multi-agent team to accomplish it.  Output ONLY a valid JSON object — no prose,
no markdown fences — with this exact schema:

{{
  "team_name": "<str>",
  "rationale": "<str, ≤ 2 sentences>",
  "leader": {{
    "agent_id": "<snake_case_id>",
    "role":     "<concise role title>",
    "goal":     "<one sentence>"
  }},
  "members": [
    {{
      "agent_id": "<snake_case_id>",
      "role":     "<concise role title>",
      "goal":     "<one sentence>"
    }}
  ]
}}

Rules:
- Use 1-4 members (not counting the leader).
- agent_id must be snake_case, unique, and ≤ 20 chars.
- The first character of your response must be '{{'.

TASK: {task}
"""


# ── LLM-based design ─────────────────────────────────────────────────────────

def _design_via_llm(task: str, llm_client: Any) -> TeamDesign:
    """Ask the LLM to produce a team blueprint and parse the response."""
    from .models import SystemConfig, AgentConfig
    from .runner import run_agent
    from .transformer import transform_agent

    prompt = _DESIGNER_PROMPT.format(task=task)

    # Build a throwaway designer agent backed by the provided client
    designer_data = AgentData(
        agent_id="__designer__",
        role="Team Architect",
        level=AgentLevel.LEAD,
    )
    from ..core.memory import create_memory
    mem = create_memory(system_prompt="[Designer]", session_id=f"designer_{uuid.uuid4().hex[:6]}")
    agent = transform_agent(
        agent_data=designer_data,
        loaded_skills=[],
        loaded_tools=[],
        system_config=SystemConfig(),
        bootstrap_prompt=None,
        memory=mem,
    )
    agent.set_llm_client(llm_client)
    agent.config.max_iter = 3

    raw = run_agent(agent, prompt)
    if not raw.get("success"):
        logger.warning("Designer LLM call failed: %s — falling back to heuristic", raw.get("error"))
        return _design_heuristic(task)

    return _parse_blueprint(task, raw.get("response", ""))


def _parse_blueprint(task: str, response_text: str) -> TeamDesign:
    """Parse the LLM JSON blueprint into a TeamDesign."""
    text = response_text.strip()
    # Strip markdown fences
    if text.startswith("```"):
        lines = text.splitlines()
        text = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:])

    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        start, end = text.find("{"), text.rfind("}") + 1
        if start != -1 and end > start:
            try:
                data = json.loads(text[start:end])
            except (json.JSONDecodeError, ValueError):
                logger.warning("Designer: could not parse LLM response — using heuristic")
                return _design_heuristic(task)
        else:
            logger.warning("Designer: no JSON in LLM response — using heuristic")
            return _design_heuristic(task)

    return _build_team_design(task, data)


def _build_team_design(task: str, data: Dict[str, Any]) -> TeamDesign:
    """Construct TeamDesign from a parsed blueprint dict."""
    team_id = _slugify(data.get("team_name", "auto_team"))
    rationale = data.get("rationale", "")

    leader_info = data.get("leader", {})
    leader_id = _safe_id(leader_info.get("agent_id", "leader"))
    leader_agent = AgentData(
        agent_id=leader_id,
        role=leader_info.get("role", "Team Leader"),
        level=AgentLevel.LEAD,
        metadata={"goal": leader_info.get("goal", "Coordinate the team to accomplish the task.")},
    )

    member_agents: List[AgentData] = []
    member_ids: List[str] = []
    for m in data.get("members", []):
        mid = _safe_id(m.get("agent_id", f"agent_{len(member_ids)+1}"))
        member_ids.append(mid)
        member_agents.append(AgentData(
            agent_id=mid,
            role=m.get("role", "Agent"),
            level=AgentLevel.JUNIOR,
            metadata={"goal": m.get("goal", "")},
        ))

    team = TeamData(
        team_id=team_id,
        name=data.get("team_name", "Auto Team"),
        leader_id=leader_id,
        structure=TeamStructure.HIERARCHICAL,
        members=member_ids,
    )

    return TeamDesign(
        task=task,
        team=team,
        agents=[leader_agent] + member_agents,
        rationale=rationale,
    )


# ── Rule-based heuristic (no LLM needed) ─────────────────────────────────────

# Keywords → suggested roles (heuristic only)
_ROLE_HINTS: List[tuple] = [
    (r"\bresearch\b|\bfind\b|\bgather\b", "researcher", "Research and gather information."),
    (r"\bwrit\w+\b|\bdraft\b|\bdocument\b", "writer", "Draft written content."),
    (r"\bcode\b|\bimplement\b|\bprogram\b|\bdevelop\b", "developer", "Write and review code."),
    (r"\btest\b|\bqa\b|\bvalidat\b|\bverif\b", "qa_engineer", "Test and validate outputs."),
    (r"\banalys\w+\b|\bdata\b|\bstat\w+\b", "analyst", "Analyse data and produce insights."),
    (r"\bdesign\b|\barchitect\b|\bplan\b", "architect", "Design the solution structure."),
    (r"\breview\b|\baudit\b|\bcheck\b", "reviewer", "Review and audit outputs."),
    (r"\bdeploy\b|\bops\b|\binfra\b", "ops_engineer", "Handle deployment and infrastructure."),
]


def _design_heuristic(task: str) -> TeamDesign:
    """Produce a sensible team design without an LLM."""
    task_lower = task.lower()
    selected: List[tuple] = []
    seen_ids: set = set()

    for pattern, role_id, goal in _ROLE_HINTS:
        if re.search(pattern, task_lower) and role_id not in seen_ids:
            selected.append((role_id, goal))
            seen_ids.add(role_id)
        if len(selected) >= 3:
            break

    # Always have at least one member
    if not selected:
        selected = [("specialist", "Complete the assigned sub-task.")]

    leader_id = "team_leader"
    member_ids = [s[0] for s in selected]
    team_id = f"auto_{uuid.uuid4().hex[:6]}"

    leader_agent = AgentData(
        agent_id=leader_id,
        role="Team Leader",
        level=AgentLevel.LEAD,
        metadata={"goal": "Coordinate the team and synthesise results."},
    )
    member_agents = [
        AgentData(
            agent_id=mid,
            role=mid.replace("_", " ").title(),
            level=AgentLevel.JUNIOR,
            metadata={"goal": goal},
        )
        for mid, goal in selected
    ]

    team = TeamData(
        team_id=team_id,
        name="Auto Team",
        leader_id=leader_id,
        structure=TeamStructure.HIERARCHICAL,
        members=member_ids,
    )

    return TeamDesign(
        task=task,
        team=team,
        agents=[leader_agent] + member_agents,
        rationale="Heuristic design based on task keywords.",
    )


# ── Public entry point ────────────────────────────────────────────────────────

def design_team(task: str, llm_client: Any = None) -> TeamDesign:
    """
    Auto-design a team for *task*.

    Args:
        task:       Plain-English description of what the team should accomplish.
        llm_client: Optional LLM client. When provided, the LLM generates the
                    blueprint; otherwise a keyword heuristic is used.

    Returns:
        A ``TeamDesign`` containing the generated ``TeamData`` and agent roster.
    """
    if not task or not task.strip():
        raise ValueError("task must be a non-empty string")

    if llm_client is not None:
        try:
            return _design_via_llm(task, llm_client)
        except Exception as exc:
            logger.warning("Designer LLM path failed (%s) — using heuristic", exc)

    return _design_heuristic(task)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    return slug[:40] or "auto_team"


def _safe_id(raw: str) -> str:
    sid = re.sub(r"[^a-z0-9_]", "", raw.lower().replace(" ", "_"))
    return sid[:20] or "agent"


__all__ = ["TeamDesign", "design_team"]
