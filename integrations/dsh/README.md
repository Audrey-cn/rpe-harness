# DSH Second-Host Thin Adapter (`integrations/dsh/`)

Zero-dependency Node.js ESM thin adapter connecting DSH / Cordis to the shared **RPE-Harness C4 HostAPI** (`rpe host ...`), without duplicating execution, verification, or SQLite ledgers.

## Prerequisites
- **Node.js >= 20** (the adapter uses built-in `node:test` and ESM only; it is a source-checkout reference bridge, not published to npm).
- **Python >= 3.11 with RPE-Harness installed in the active virtual environment** (or pass `pythonPath` / set `RPE_HARNESS_PYTHON`). The default interpreter is `python` on Windows and `python3` on POSIX; running outside an activated venv is the most common `ModuleNotFoundError: rpe_harness` cause.
- `executeTask` accepts `timeout` seconds (default 60, max 120 enforced by the CLI). The bridge's outer `execFile` timeout automatically becomes `--timeout + 15s` (or pass an explicit `timeoutMs`).

## G2 Security Boundaries
- **Model-callable tools (`modelTools`)**: `rpe_capabilities`, `rpe_start_task`, `rpe_show_task`, `rpe_reconcile_task` (the same four model-safe tools as MCP). DSH injects trusted `host_id: "dsh"`, `owner`, `session_id`, `turn_id`, and `tool_call_id`; model arguments cannot override host identity.
- **Host-only user actions (`trustedActions`)**: `confirmTask`, `cancelTask`, `reconcileTask`, `handoffTask`. Never registered as model tools; ordinary tool permission never substitutes for `proposal digest` confirmation. `confirmTask` only passes `--trusted-action` when the trusted host reports `userApproved === true`.
- **Cross-host handoff**: Creates a new `operation_id` and `session_id` with explicit source re-authorization and path remapping while invalidating the prior host's `confirmation_id`.

## Distribution (Q2)
- This directory is a **reference implementation** of the DSH / Cordis thin adapter, **not an npm package**: `package.json` keeps `"private": true`, and no npm publication is performed or planned for the 2.6 line (Q2). Consuming hosts should clone this repository (or add it as a submodule) and load the adapter from the checkout, or **vendor** `integrations/dsh/` into their project.
- Vendored copies keep `package.json` `version` in sync with the Python package version (`pyproject.toml` / `rpe_harness.__version__`), guarded by `tests/test_v231_hardening.py`, `tests/test_v232_hardening.py` and `tests/test_adapter_distribution.py`. The adapter has zero runtime dependencies and expects `rpe-harness` installed in the selected Python environment (`pythonPath` / `RPE_HARNESS_PYTHON`). If a published npm package is ever approved, it must first document its version source, release workflow, tension with the single version source and extra supply-chain cost (see `docs/release-boundaries.md`); npm publication is currently unverified and not performed.

## Run End-to-End Tests
```sh
node --test integrations/dsh/test.mjs
```
