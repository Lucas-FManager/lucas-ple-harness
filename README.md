# Contract-Verified 3-Phase Engineering Harness (`lucas-ple-harness`)

Production submission repository for **Google — Agent Harness on Physical-Engineering's Last Exam (PLE)**.

## Architecture Overview

Engineered directly for the PLE scoring metric $s = 0.4\, p + 0.6\, G\, O'$ and full compatibility across all 11 `google-cloud/*` models:

1. **Phase 1 — Workspace, MCP & Deliverable Contract (`0% – 10%` budget):**
   - Executes read-only container reconnaissance (directory tree, CAD/Office/numerical packages, input artifact types `.ifc`, `.xlsx`, `.docx`, `.pdf`, `.py`, `.eml`, `.zip`).
   - Discovers and catalogs all task MCP servers via `taskbridge.MCPClient` over Streamable HTTP (`initialize`, `notifications/initialized`, `tools/list`).
   - On full tasks, executes a read-only Contract & Supersession Lock pass resolving document revisions (`Rev C > Rev B > Rev A`), governing standards, units, and exact deliverable paths.
2. **Phase 2 — Iterative Engineering Solver + Context Compaction (`10% – 85%` budget):**
   - OpenAI-compatible async streaming loop (`AsyncOpenAI`) using `bash_exec`, `read_file`, `write_file`, and `mcp_call`.
   - Model-agnostic parameter sanitization (never sends `temperature`, `top_p`, `top_k`, `budget_tokens`, `tool_choice="required"`, or provider-hosted tools).
   - Explicit Claude ephemeral prompt caching breakpoints (`system` + newest turn) when `"claude" in MODEL_NAME.lower()`.
   - Exponential-backoff retries on `429`/`408`/`409`/`5xx`/dropped streams with strict partial-turn discard.
   - Trajectory compaction preserving system invariants, deliverable contract, verified numeric tables, and valid `tool_call_id` boundaries.
3. **Phase 3 — Hard-Constraint Gate (`G = 1`) & Objective Polishing (`O' -> 1`) (final `~15%` budget):**
   - Runs an in-memory container verification check confirming deliverable existence, non-empty size, format/archive integrity, and zero placeholders (`TBD`, `TODO`, `NaN`).
   - Runs an independent read-only Gate Auditor pass to recompute critical safety/feasibility checks (`G = 1`) and polish design objectives (`O' -> 1`), triggering targeted fix rounds while budget remains.

## Structure

- `submission.yaml` — Competition submission manifest (`google-cloud/claude-opus-5-5`, passes `python3 -m kit validate`).
- `taskbridge.py` — Serve Protocol v1 WebSocket server, 8-slot request multiplexer, chunked file I/O, cancellation handler, and Streamable HTTP `MCPClient`.
- `harness.py` — 3-phase engineering solver, streaming client, Claude prompt caching, parameter sanitization, context compaction, and `G=1` gate verification.
- `serve.py` — WebSocket entrypoint (`taskbridge.run(harness.solve)`).
- `tests/test_harness.py` — Full offline integration test suite with mock WebSocket task container + mock OpenAI SSE streaming server.
- `.github/workflows/ci.yml` — Automated CI running `pytest -v` and `python3 -m kit validate .` against `google-research/ple`.

## Verification

```bash
uv sync
uv run pytest -v
```

Before submitting on the PLE portal, run the official kit checks and dev-set evaluation from the `google-research/ple` checkout to generate `artifacts/` legitimately:

```bash
uv run python -m kit check ../repo
uv run python eval/run.py ../repo --env-file local.env
uv run python -m kit artifacts ../repo
```
