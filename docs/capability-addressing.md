# Unified Capability Catalog and Minimal State Handoff

<p><strong>English</strong> | <a href="capability-addressing.zh-CN.md"><strong>简体中文</strong></a></p>

> **Research Preview:** The capability addressing and minimal state handoff described on this page are a research preview, not the current external positioning of RPE-Harness. The external positioning is a local verifiable execution and approval kernel; the default capability surface is deterministic data cleaning and transformation (CSV/JSON/env/SQLite) over fixed contracts. Addressing and learning benefits have not been validated by pre-registered experiments; whether they remain in 3.0 depends on experiments.

Version 1.8 provides a limited fast addressing path: Hermes understands the current request, the parent process validates the capability and business parameters and stores only the necessary state; the execution stage submits only a state ID, and the existing executors and independent verifier still handle execution.

Currently strict execution covers tabular deduplication, JSON whitespace normalization and read-only inspection bound to a native XLSX helper. Ordinary skill descriptions are only for discovery and never register executors. Legacy `/route` and `/skills` remain compatible; new entry points use the same CapabilityCatalog.

## Inspect capabilities

```sh
./scripts/rpe capabilities list
./scripts/rpe capabilities resolve --capability json.normalize --input-format json --constraint preserve_original
```

Without a trusted XLSX skill binding, `xlsx.inspect` reports non-executable. When using an existing skill snapshot, explicitly pass the same `--db`, `--catalog-root` and optional `--skill-snapshot-id`. A trust or current-snapshot change invalidates the old catalog; rebuild it or reload explicitly. A stale catalog cannot continue to authorize.

## Structured task preparation

Callers that already provide explicit parameters need no model. Save the JSON below as `intent.json` and prepare `input.json` in a dedicated working directory; the output must not exist yet:

```json
{
  "goal": "Minify JSON outer whitespace, preserving original file, values and object order",
  "capability": "json.normalize",
  "constraints": ["preserve_original", "preserve_order"],
  "execution": {
    "input_path": "input.json",
    "output_path": "output.json",
    "style": "minify"
  }
}
```

```sh
./scripts/rpe intent prepare --db /ABSOLUTE/OWNED/state.sqlite --workspace /ABSOLUTE/WORKSPACE --session-id task-a --source-ref request-a --extracted /ABSOLUTE/intent.json
```

Success returns only five fields: `state_id`, `capability`, `constraints`, `catalog_sha256`, `status`. It means the parameters are ready, not executed. `intent show STATE_ID --db ... --session-id task-a` only inspects the handoff and does not reinterpret user semantics.

Missing fields return `needs_context`; explicit source conflicts return `conflict`; unregistered capabilities or adapters return `unsupported`; invalid parameters and over-budget requests are rejected. Source facts can only constrain extraction and cannot silently fill in a standard answer. The new intent entry explicitly supports alias normalization from `TAB` and literal `\\t` to a single tab character and keeps the conversion record; legacy exact execution contracts are unchanged. Tab content still uses `.csv` paths; this version does not add a `.tsv` suffix.

## Natural requests via Hermes

```sh
./scripts/rpe hermes run --entry-mode address --db /ABSOLUTE/OWNED/state.sqlite --workspace /ABSOLUTE/WORKSPACE --prompt-file /ABSOLUTE/task.txt --catalog-root /ABSOLUTE/OWNED/catalog
```

With no skill snapshot and only CSV/JSON, `--catalog-root` may be omitted. Real XLSX inspection first manages the original helper source with existing `skills sync` and `skills trust`.

The native tool chain is `rpe_understand → rpe_task(state_id) → terminal`. The understanding stage keeps the current original request; the task stage's actual model messages contain only fixed instructions and the minimal handoff, without repeating the original task or understanding tool history. Official execution middleware records message digests and byte counts; the final gate re-checks this evidence and the actual artifact. RPC payload size and actual API message size are reported separately.

Understanding errors may be corrected at most three times; business execution at most once. The second stage cannot rewrite parameters saved by the parent process. Input changes, cross-session state, tampering, catalog invalidation or trust changes are rejected. The legacy `context_sources` multi-turn source protocol is only for skills mode; passing a non-empty list in address mode is explicitly rejected and cannot be treated as supported automatic multi-turn fact recovery.

## Host learning and acceptance scope

The plugin does not add an experience-training loop, skill organizer or scheduler. Tool results provide real verification summaries and failure codes; ordinary experience accumulation is handled by Hermes's existing mechanisms. For the frozen comparison, isolated test profiles disable unregistered automatic changes; this is not a long-running flywheel effect measurement.

The formal comparison in this version covers only four public production tasks and two rejection probes; model and tool policy scope are in the corresponding acceptance report. Capability counts, single-function timing and structured handoff do not prove general benefits for large skill libraries or arbitrary natural tasks.
