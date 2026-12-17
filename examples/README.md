# Pawly SDK & CLI Examples

All examples follow **Cloud Brain, Local Hands** — your handler source code and secrets stay 100% local while Pawly Cloud orchestrates routing, safety approvals, and multi-step execution.

| Example | What it demonstrates |
| :--- | :--- |
| [`quickstart_cloud.py`](./quickstart_cloud.py) | Register local `@pawly.skill` functions + `pawly.knowledge("./docs")`, connect to Pawly Cloud, pause on sensitive writes, and resume after approval |
| [`agent_integration.py`](./agent_integration.py) | 1-line `pawly.wrap_agent_tools(...)` wrapper for LangGraph, OpenAI Agents SDK, CrewAI, or custom Python agent loops |
| [`pawly.yaml`](./pawly.yaml) | Declarative config registering multi-spec skills & policy docs (`pawly register --config examples/pawly.yaml` & `pawly mcp --config examples/pawly.yaml`) |
| [`specs/`](./specs/) | Sample skill definitions across `@pawly.skill`, MCP JSON, OpenAPI 3.1, `SKILL.md`, and Pawprint YAML |
