"""
core_agent_tracing_example.py — Traceability for the CORE package (single agent).

Shows that a plain core-package agent (no ecosystem, no run_team) produces the same
high-quality Phoenix traces as the ecosystem path:

    agent:<agent_name>        ← the agent run (renamed from "Agent.run")
    ├─ <llm span>             ← the model call (model, tokens, messages)
    └─ tool:<tool_name>       ← each tool execution (args + result)

The only thing the core path needs that run_team() does automatically is a one-time
``init_tracing(...)`` call to register the Phoenix/OTLP provider.

Run it
------
    ollama pull qwenown && ollama serve
    # optional: python -m phoenix.server.main serve   # UI at http://localhost:6006
    python examples/core_agent_tracing_example.py
"""

import logging

from yukta import create_agent, init_tracing
from yukta.config import SystemPrompt, AgentConfig
from yukta.tools import Tool, ToolType, ToolProcessor, ToolParameter
from yukta.core.Clients import OllamaClient

logging.basicConfig(level=logging.INFO)

OLLAMA_MODEL = "qwenown"


# ── A real tool ───────────────────────────────────────────────────────────────

def get_stock_price(symbol: str) -> str:
    """Return the latest price for a ticker symbol (mock data)."""
    prices = {"AAPL": 192.5, "GOOGL": 178.0, "MSFT": 430.1}
    return f"{symbol.upper()} is trading at ${prices.get(symbol.upper(), 100.0)}"


def main():
    # 1. Register tracing ONCE for the core package. run_team() does this for you in
    #    the ecosystem path; standalone you call it yourself. This is what makes the
    #    agent / tool / llm spans show up in Phoenix.
    init_tracing(
        endpoint="http://localhost:6006/v1/traces",
        project_name="yukta-core-demo",
    )

    # 2. Build a single agent with one tool.
    tools = ToolProcessor()
    tools.add_tool(Tool(
        name="get_stock_price",
        description="Get the current price for a stock ticker symbol.",
        parameters=[ToolParameter(
            name="symbol", type="string",
            description="Ticker symbol, e.g. AAPL", required=True,
        )],
        tool_type=ToolType.CUSTOM,
        function=get_stock_price,
    ))

    agent = create_agent(
        name="StockBot",  # → span "agent:StockBot"
        system_prompt=SystemPrompt(
            "StockBot",
            "You are a stock assistant. Use the get_stock_price tool to look up prices, "
            "then answer in one sentence.",
        ),
        tools_processor=tools,
        llm_client=OllamaClient(model_name=OLLAMA_MODEL, think=False),
        config=AgentConfig(max_iter=5, enable_logging=False),
    )

    # 3a. Normal run — the model decides to call the tool. Produces:
    #     agent:StockBot -> llm -> tool:get_stock_price -> llm
    print("\n--- LLM-driven run ---")
    result = agent.run("What is the current price of AAPL?")
    print("response:", result.get("response"))

    # 3b. Direct tool execution (no LLM) — guarantees a tool:get_stock_price span,
    #     handy for verifying tool tracing without depending on the model.
    print("\n--- Direct tool invocation ---")
    direct = agent.invoke(
        input="lookup",
        tool_name="get_stock_price",
        tool_arguments={"symbol": "MSFT"},
        use_llm=False,
    )
    print("direct tool result:", direct)

    print("\nIf Phoenix is running, open http://localhost:6006 (project 'yukta-core-demo'):")
    print("  agent:StockBot -> llm / tool:get_stock_price")


if __name__ == "__main__":
    main()
