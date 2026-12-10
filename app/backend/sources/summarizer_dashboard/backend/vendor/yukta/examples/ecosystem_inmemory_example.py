"""
ecosystem_inmemory_example.py — IN-MEMORY ecosystem (no YAML files).

Build a complete ecosystem programmatically and run it directly from the in-memory
object graph — nothing is written to disk. Use this style for quick experiments,
tests, or when the ecosystem is generated on the fly.

For the file-based workflow (maintained YAML tree + validated build/ecosystem.yaml as
the backbone), see ``ecosystem_yaml_example.py``.

Run it
------
    ollama pull qwenown && ollama serve
    python examples/ecosystem_inmemory_example.py
"""

import logging

from yukta.api import (
    EcosystemBuilder,
    ToolBuilder,
    SkillBuilder,
    AgentSpecBuilder,
    TeamSpecBuilder,
    SystemConfig,
    run_team,
)

logging.basicConfig(level=logging.INFO)

OLLAMA_MODEL = "qwenown"


# ── Tool implementations ──────────────────────────────────────────────────────

def fetch_stock_price(symbol: str) -> str:
    """Return the latest price for a ticker symbol (mock data)."""
    prices = {"AAPL": 192.5, "GOOGL": 178.0, "MSFT": 430.1}
    return f"{symbol}: ${prices.get(symbol.upper(), 100.0)}"


def compute_growth(start: float, end: float) -> str:
    """Compute percentage growth between two values."""
    if start == 0:
        return "undefined (start is zero)"
    return f"{((end - start) / start) * 100:.2f}%"


# ── Build the ecosystem ───────────────────────────────────────────────────────

def build_ecosystem() -> EcosystemBuilder:
    return (
        EcosystemBuilder("investment-desk", version="1.0.0")
        .system(SystemConfig(
            system_name="investment-desk",
            open_telemetry=True,
            phoenix_endpoint="http://localhost:6006/v1/traces",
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
    # No global format="json" — that would block member agents from calling tools.
    # The leader gets format=json via run_team(leader_llm_kwargs=...) instead.
    return OllamaClient(model_name=OLLAMA_MODEL, think=False, temperature=0.2)


def main():
    builder = build_ecosystem()

    # IN-MEMORY: get the runtime ecosystem dict directly — no files written.
    ecosystem = builder.validate().to_ecosystem_dict()
    print("Built in-memory ecosystem:",
          f"{len(ecosystem['agents'])} agents, {len(ecosystem['tools'])} tools, "
          f"{len(ecosystem['teams'])} teams, {len(ecosystem['skills'])} skills")

    result = run_team(
        team_id="research-team",
        ecosystem=ecosystem,
        llm_client=get_llm_client(),
        task=("Analyse AAPL and give a one-line investment recommendation. The analyst "
              "MUST call the fetch_price tool to get the live price before advising."),
        max_iterations=3,
        strict=True,
        leader_llm_kwargs={"format": "json"},  # JSON briefs for the leader only
    )

    print("\n=== Run result (in-memory) ===")
    print("success:     ", result.get("success"))
    print("run_id:      ", result.get("run_id"))
    print("rounds:      ", result.get("rounds"))
    print("final_answer:", result.get("final_answer"))
    print("\nIf Phoenix is running, open http://localhost:6006 — the trace tree shows:")
    print("  team.run:research-team")
    print("   └─ team.round:N")
    print("       ├─ agent.build:<id>  ├─ resolve_tools:<id>  └─ retrieve_skills:<id>")
    print("       └─ agent:<id> -> llm / tool:<name>")


if __name__ == "__main__":
    main()
