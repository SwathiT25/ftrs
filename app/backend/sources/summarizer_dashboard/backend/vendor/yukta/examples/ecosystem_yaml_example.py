"""
ecosystem_yaml_example.py — YAML-BACKED ecosystem (the file is the backbone).

This is the canonical workflow: the ecosystem lives as a maintained directory of
YAML/Markdown files, is validated, and compiled into a single
``build/ecosystem.yaml`` snapshot. Yukta then RUNS FROM that validated build file.

What it creates (under examples/investment_desk_ecosystem/):

    investment_desk_ecosystem/
    ├── config/main.yaml              # system + paths
    ├── bootstrap/using-yukta.yaml
    ├── agents/{desk_lead,analyst,writer}.yaml
    ├── tools/{fetch_price,growth_calc}.yaml
    ├── skills/analyse-stock/SKILL.md
    ├── skills-box/index.yaml         # generated manifest
    └── build/ecosystem.yaml          # generated, validated snapshot ← run source

You edit/keep the YAML files; ``build/ecosystem.yaml`` is regenerated and is what the
team actually runs from. (Once written, you could delete this script and run the team
purely from the folder via ``load_compiled_ecosystem(<dir>)`` + ``run_team``.)

Run it
------
    ollama pull qwenown && ollama serve
    python examples/ecosystem_yaml_example.py
"""

import logging
import os

from yukta.api import (
    EcosystemBuilder,
    ToolBuilder,
    SkillBuilder,
    AgentSpecBuilder,
    TeamSpecBuilder,
    SystemConfig,
    load_compiled_ecosystem,
    run_team,
)

logging.basicConfig(level=logging.INFO)

OLLAMA_MODEL = "qwenown"

# A maintained ecosystem folder next to this example (not a temp dir).
ECOSYSTEM_DIR = os.path.join(os.path.dirname(__file__), "investment_desk_ecosystem")


# ── Tool implementations ──────────────────────────────────────────────────────
# NOTE: ToolBuilder.from_function records function_path = "<module>:<func>". When the
# YAML is run in this same process that resolves fine. For an ecosystem meant to be
# reused by *other* processes, put tool functions in an importable module (e.g. a
# tools-impl package) so the path resolves there too.

def fetch_stock_price(symbol: str) -> str:
    """Return the latest price for a ticker symbol (mock data)."""
    prices = {"AAPL": 192.5, "GOOGL": 178.0, "MSFT": 430.1}
    return f"{symbol}: ${prices.get(symbol.upper(), 100.0)}"


def compute_growth(start: float, end: float) -> str:
    """Compute percentage growth between two values."""
    if start == 0:
        return "undefined (start is zero)"
    return f"{((end - start) / start) * 100:.2f}%"


# ── Build the ecosystem definition ────────────────────────────────────────────

def build_ecosystem() -> EcosystemBuilder:
    return (
        EcosystemBuilder("investment-desk", version="1.0.0")
        .system(SystemConfig(
            system_name="investment-desk",
            open_telemetry=True,
            phoenix_endpoint="http://localhost:6006/v1/traces",
            # Relative paths inside the ecosystem dir.
            skills_path="skills",
            skills_box="skills-box/index.yaml",
            agents_path="agents",
            tools_path="tools",
            teams_path="teams",
            bootstrap_path="bootstrap/using-yukta.yaml",
        ))
        .add_tool(ToolBuilder("fetch_price").from_function(fetch_stock_price))
        .add_tool(ToolBuilder("growth_calc").from_function(compute_growth))
        .add_skill(
            SkillBuilder("analyse-stock", "How to analyse a stock before advising")
            .overview("A disciplined routine for evaluating a single equity.")
            .when_to_use("When asked to assess or compare stocks.")
            .step("Gather", "Use fetch_price to get the current price.")
            .step("Measure", "Use growth_calc to quantify the trend.")
            .step("Advise", "Summarise risk and give a clear buy/hold/sell view.")
            .checklist(["Price fetched", "Growth computed", "Recommendation stated"])
        )
        .add_agent(
            AgentSpecBuilder("desk_lead", "Investment Desk Lead", level="lead")
            .behaviors("decisive").leads("research-team")
        )
        .add_agent(
            AgentSpecBuilder("analyst", "Equity Analyst", level="senior",
                             tools=["fetch_price", "growth_calc"], skills=["analyse-stock"])
            .member_of("research-team")
        )
        .add_agent(
            AgentSpecBuilder("writer", "Report Writer", level="junior").member_of("research-team")
        )
        .add_team(
            TeamSpecBuilder("research-team", "Research Team", leader_id="desk_lead",
                            members=["analyst", "writer"])
            .purpose("Analyse a stock and produce a short investment note.")
            .max_concurrent(2)
            .depends_on("writer", ["analyst"])
        )
    )


def get_llm_client():
    from yukta.core.Clients import OllamaClient
    # NOTE: do NOT set format="json" on the client here. That would force *every*
    # agent's output to JSON and prevent the member agents from emitting tool calls.
    # Instead we pass format=json only for the leader via run_team(leader_llm_kwargs=...)
    # below, so the leader still produces a strict brief while members can call tools.
    return OllamaClient(model_name=OLLAMA_MODEL, think=False, temperature=0.2)


def main():
    # 1. Write + validate + compile the ecosystem to a maintained folder.
    #    save() validates in-memory, writes the YAML tree, generates the index, and
    #    compiles build/ecosystem.yaml (the validated snapshot).
    builder = build_ecosystem()
    builder.save(ECOSYSTEM_DIR)  # validate=True, compile=True by default
    print(f"\nEcosystem written to: {ECOSYSTEM_DIR}")
    for root, _dirs, files in sorted(os.walk(ECOSYSTEM_DIR)):
        for f in sorted(files):
            print("  ", os.path.relpath(os.path.join(root, f), ECOSYSTEM_DIR))

    # 2. Run the team FROM the validated build/ecosystem.yaml — the YAML is the
    #    single source of truth for execution.
    ecosystem = load_compiled_ecosystem(ECOSYSTEM_DIR)
    print(f"\nLoaded compiled ecosystem from {ECOSYSTEM_DIR}/build/ecosystem.yaml")

    result = run_team(
        team_id="research-team",
        ecosystem=ecosystem,
        llm_client=get_llm_client(),
        task=("Analyse AAPL and give a one-line investment recommendation. The analyst "
              "MUST call the fetch_price tool to get the live price before advising."),
        max_iterations=3,
        strict=True,
        # JSON only for the leader's briefs; members stay free to call tools.
        leader_llm_kwargs={"format": "json"},
    )

    print("\n=== Run result (from build/ecosystem.yaml) ===")
    print("success:     ", result.get("success"))
    print("run_id:      ", result.get("run_id"))
    print("rounds:      ", result.get("rounds"))
    print("final_answer:", result.get("final_answer"))
    print("\nThe ecosystem folder is persisted — re-run any time with:")
    print("  load_compiled_ecosystem('investment_desk_ecosystem') -> run_team(...)")
    print("\nIf Phoenix is running, open http://localhost:6006 — the trace tree shows:")
    print("  team.run:research-team")
    print("   └─ team.round:N")
    print("       ├─ agent.build:<id>  ├─ resolve_tools:<id>  └─ retrieve_skills:<id>")
    print("       └─ agent:<id> -> llm / tool:<name>")


if __name__ == "__main__":
    main()
