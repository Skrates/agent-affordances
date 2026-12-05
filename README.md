# agent-affordances

Agent tooling useful beyond any single project. Each tool lives in its own
directory as an independent uv project.

| Tool | What it does |
| --- | --- |
| [`linear-reads`](linear-reads/) | Token-lean read-only CLI for Linear (issue lookups, board sweeps, label queries) |
| [`spark`](spark/) | `afford spark` semantic coreutils over Codex-Spark; optional `afford-sparkd` warm daemon |
| [`attention`](attention/) | `hive-attention`: forwards verbatim to `hive attention` — seats summon the human through Hive's attention queue |
| [`dry`](dry/) | `afford-dry`: find reusable code and structural duplicates across Python, TypeScript, Go, and Rust repositories |
| [`gemini-dispatch`](gemini-dispatch/) | `gemini-dispatch`: hand one self-contained task to Gemini through the Antigravity CLI and get an exit status that means the work was done |
| [`sunburst`](sunburst/) | Generate or edit a GPT Image PNG with the Prime Studios prompting guide and a JSON receipt |

## House standards

- uv + `pyproject.toml`, Python 3.13
- Typer for CLIs, httpx for HTTP (never requests), pydantic v2 for models
- ruff (lint + format) and ty (types), full type hints
- Output designed for agent consumption: token-lean, pipe-friendly
