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

## Run End-to-End Tests
```sh
node --test integrations/dsh/test.mjs
```
