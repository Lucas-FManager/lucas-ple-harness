# Contract-Verified 3-Phase Engineering Harness (`lucas-ple-harness`)

Production submission repository for **Google — Agent Harness on Physical-Engineering's Last Exam (PLE)**.

## Architecture Overview

Engineered directly for the PLE scoring metric $s = 0.4\, p + 0.6\, G\, O'$ and full compatibility across all 11 `google-cloud/*` models:

1. **Phase 1 — Workspace, MCP & Deliverable Contract (`0% – 10%` budget):**
   - Executes read-only container reconnaissance (directory tree, CAD/Office/numerical packages, input artifact types `.ifc`, `.xlsx`, `.docx`, `.pdf`, `.py`, `.eml`, `.zip`).
   - Discovers and catalogs all task MCP servers via `taskbridge.MCPClient` over Streamable HTTP (`initialize`, `notifications/initialized`, `tools/list`).
   - On full tasks, executes a read-only Contract & Supersession Lock pass resolving document revisions (`Rev C > Rev B > Rev A`), governing standards, units, and exact deliverable paths.
2. **Phase 2 — Iterative Neuro-Symbolic Engineering Solver + Context Compaction (`10% – 85%` budget):**
   - OpenAI-compatible async streaming loop (`AsyncOpenAI`) using `bash_exec`, `read_file`, `write_file`, `verify_physics`, and `mcp_call`.
   - **Deterministic Neuro-Symbolic Engineering Verifier (`symbolic_physics_engine.py` / `verify_physics`):**
     - Buckingham-$\Pi$ `[L, M, T, Theta, I]` symbolic dimensional algebra over 70+ SI & US-Customary units with automatic `2.54x` (`cm <-> in`), `25.4x` (`mm <-> in`), `12x` (`ft <-> in`), `1000x`, and $\sqrt{3}$ 3-phase scale-slip diagnostics.
     - Closed-form 4-discipline code gates: Structural (`AISC 360-16 LRFD`), Electrical (`NEC 2023` + `Neher-McGrath` thermal derating + `75°C` terminal lug cap), Mechanical (`ASHRAE 90.1` / `Darcy-Weisbach` Swamee-Jain & laminar friction + erosion/stagnation velocity bounds), and 3D Spatial BIM/MEP (`mep_3d_clash` all-pairs AABB clashes + `2,500 mm` entry-portal alignment).
     - Multi-pass Pareto consensus selector (`select_pareto_consensus_candidate`) filtering strictly to $G=1$ feasible designs before minimizing cost ($O' \to 1$).
   - Model-agnostic parameter sanitization (never sends `temperature`, `top_p`, `top_k`, `budget_tokens`, `tool_choice="required"`, or provider-hosted tools).
   - Explicit Claude ephemeral prompt caching breakpoints (`system` + newest turn) when `"claude" in MODEL_NAME.lower()`.
   - Exponential-backoff retries on `429`/`408`/`409`/`5xx`/dropped streams with strict partial-turn discard.
   - Trajectory compaction preserving system invariants, deliverable contract, verified numeric tables, and valid `tool_call_id` boundaries.
3. **Phase 3 — Hard-Constraint Gate (`G = 1`) & Objective Polishing (`O' -> 1`) (final `~15%` budget):**
   - **Phase 3a Zero-Footprint Container Deliverable Audit (`run_deterministic_gate`):** Recursively inspects standalone deliverables and nested `.zip` archives (`submission.zip`) for `.xlsx`/`.xlsm` formula errors (`#REF!`, `#DIV/0!`, `#VALUE!`, `None`) and uncached formulas (`openpyxl(..., data_only=True)` `None` trap), `.ifc` structural completeness (`ISO-10303-21`/`END-ISO-10303-21`/`IFCPROJECT`) + in-memory `ifcopenshell` 3D AABB clashes (`>2 mm` / `>0.2 mm`) & `MILLI`/metre unit-scale slips, `.docx` body completeness, `.json` non-finite `NaN`/`Infinity` rejection, `.py` pass-stub rejection, and zero placeholders (`TBD`, `TODO`, `FIXME`, `XXX`).
   - **Phase 3b Cold-Read Gate Auditor:** Runs an independent read-only verifier pass with `verify_physics` to recompute critical safety/feasibility checks (`G = 1`) and polish design objectives (`O' -> 1`), triggering targeted fix rounds while budget remains.

## Structure

- `submission.yaml` — Competition submission manifest (`google-cloud/claude-opus-5-5`, passes `python3 -m kit validate`).
- `taskbridge.py` — Serve Protocol v1 WebSocket server, 8-slot request multiplexer, chunked file I/O, cancellation handler, and Streamable HTTP `MCPClient`.
- `harness.py` — 3-phase engineering solver, streaming client, Claude prompt caching, parameter sanitization, context compaction, `verify_physics` dispatch, and recursive OOXML/IFC/Archive `G=1` gate verification.
- `symbolic_physics_engine.py` — Pure-Python Buckingham-$\Pi$ dimensional algebra, unit scale-slip detector, closed-form AISC 360-16 / NEC 2023 / Darcy-Weisbach / 3D AABB MEP clash verifiers, multi-pass Pareto consensus selector, and byte-level deliverable auditor.
- `serve.py` — WebSocket entrypoint (`taskbridge.run(harness.solve)`).
- `tests/` — 53/53 offline integration, formal invariant, Hypothesis property, and neuro-symbolic physics tests (`test_harness.py`, `test_invariants.py`, `test_bug_properties.py`, `test_neurosym_physics.py`, `test_scaffold.py`).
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
