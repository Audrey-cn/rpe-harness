<div align="center">

<img src="docs/banner.svg" alt="RPE-Harness — Local Verifiable Execution and Approval Kernel" width="100%">

<br />

[![CI](https://github.com/Audrey-cn/rpe-harness/actions/workflows/ci.yml/badge.svg)](https://github.com/Audrey-cn/rpe-harness/actions/workflows/ci.yml) [![Release](https://img.shields.io/github/v/release/Audrey-cn/rpe-harness)](https://github.com/Audrey-cn/rpe-harness/releases/latest)

[`v2.4.1`](https://github.com/Audrey-cn/rpe-harness/releases/tag/v2.4.1) · `Linux (bwrap) / macOS (seatbelt) / Windows (Job Object; assets/evolution supported)` · `Stdio MCP + Local Approval Inbox` · `6 ready + 1 adapter-gated Contracts + SDK` · [Current source · MITNC-1.0](LICENSE)

<p><strong>English</strong> | <a href="README.zh-CN.md"><strong>简体中文</strong></a></p>

<p>
  <a href="#-what-rpe-harness-does-for-your-coding-agents">Why RPE</a> ·
  <a href="#-architecture">Architecture</a> ·
  <a href="#-how-rpe-compares">vs Alternatives</a> ·
  <a href="#-historical-benchmarks">Benchmarks</a> ·
  <a href="#-quickstart">Quickstart</a> ·
  <a href="#-honest-scope--current-limits">Honest Limits</a>
</p>

</div>

---

## 🎯 What RPE-Harness Does for Your Coding Agents

**RPE-Harness** is a local verifiable execution and approval kernel. It runs deterministic data cleaning and transformation operations (CSV / JSON / env / SQLite) proposed by a coding agent on your machine. It uses one SQLite ledger and two runtime dependencies (`openpyxl` and `cloudpickle`), and requires no background service; test and lint tools are installed only through the optional `.[dev]` extra.

- **💰 Let the model specify the rule and process the data locally.** For CSV deduplication, the model supplies the key columns and the executor handles the rows. Token usage varies by task and interface. See [five recorded runs](reports/v2.3.2/long-horizon-benchmark/README.md).
- **⚡ Check the file before delivery.** Contract checks can catch missing leading zeros in a CSV ID like `0041` or a changed JSON number spelling like `1.0`. Review the business rule separately.
- **🎯 Review before execution.** The host uses `HostAPI` to bind approval to the proposal version and digest. Changes to the parameters require fresh approval.

### Who It Is For and Non-Goals

**Target users:** developers and platform engineers who need auditable, verifiable local data transformations, and integrators embedding RPE's approval and execution kernel in a trusted host of their own.

**Capability surface:** deterministic data cleaning and transformation only — CSV deduplication and filtering, JSON formatting and patching, environment-file edits, and read-only SQLite query export. It is **not a general-purpose programming or file-operation platform**: it does not run arbitrary scripts or generated code, does not edit repositories, and does not replace your coding agent's general file tools.

**Not a fit for:**

- one-off or arbitrary coding tasks (use your host's native tools or a reviewed script);
- multi-agent graph orchestration, long-running durable cloud workflows, or distributed scheduling;
- multi-tenant untrusted use without separate OS-user isolation (the declared threat model is a single trusted host user — see Honest Limits);
- scenarios that need isolation from arbitrary same-UID processes on the machine (RPE is not a stronger sandbox than the host OS and its ACLs);
- work outside the seven catalog contracts (six ready, one adapter-gated): write a `ContractPlugin`, or use a plain script with the host's own approval and sandbox.

---

## 🏗 Architecture

```mermaid
flowchart LR
    U["Natural Language Task + Authorized Sources"] --> C2["C2 SourceResolver\n(0-Token Gate: found / needs_user / conflict / stale / forbidden)"]
    C2 -->|Authorized Facts Only| LLM["Any LLM / Host\n(MiMo · DeepSeek · GPT · Gemini)"]
    LLM -->|Unprivileged Draft| C4S["C4 HostAPI.start_task\n(operation_id + generation=1)"]
    C4S --> C4C["C4 HostAPI.confirm_task\n(Host-Only TrustedHostAction + Digest Lock)"]
    C4C --> EXEC["Deterministic Executor\n(Atomic Cancel Fence · No Overwrite)"]
    EXEC --> ORACLE["Independent Artifact Oracle\n(Hash + Lexical + Row Invariants)"]
    ORACLE -->|Verified| PUB["Atomic Publish + SQLite Audit Receipt"]
```

### Core Capabilities (`v2.4.1`)

| Layer | Module | Guarantee |
| :--- | :--- | :--- |
| **Zero-Dep Stdio MCP + Local Approval Inbox** | [`mcp_server.py`](src/rpe_harness/mcp_server.py) · [`inbox.py`](src/rpe_harness/inbox.py) | `rpe-harness mcp` speaks pure stdlib JSON-RPC 2.0 MCP for **Claude Code, Codex CLI, Cursor, and other MCP stdio clients** (exposing only model-safe tools). Pair it with `rpe-harness inbox` (interactive CLI) or `rpe-harness inbox --web` (loopback-only CSRF-guarded Web Approval UI) for one-click trusted human confirmation & execution. |
| **Contract Plugin SDK (`rpe.contract/v1`)** | [`contract_sdk.py`](src/rpe_harness/contract_sdk.py) · [`dev_contracts.py`](src/rpe_harness/dev_contracts.py) · [`proposal_worker.py`](src/rpe_harness/proposal_worker.py) | The catalog lists seven contracts: six are `ready` by default (`tabular.deduplicate`, `tabular.filter`, `json.normalize`, `json.patch`, `env.patch`, `sqlite.query_export`) and `xlsx.inspect` is adapter-gated (`unsupported` / `no_adapter` until an adapter is configured). Register plugins through `entry_points`. |
| **C2 · Narrow Source Resolver** | [`source_resolver.py`](src/rpe_harness/source_resolver.py) | Reads selected fields from authorized sources. Reports missing, conflicting, stale or forbidden inputs locally without calling a model. |
| **C4 · Host-Neutral Task Facade** | [`host_api.py`](src/rpe_harness/host_api.py) · [`operations.py`](src/rpe_harness/operations.py) · [`host_cli.py`](src/rpe_harness/host_cli.py) | 7 host-neutral methods (`start`, `show`, `confirm`, `execute`, `cancel`, `reconcile`, `handoff`) + thin JSON CLI (`rpe-harness host ...`). Imports **no** agent loop; reuses existing SQLite ledgers. |
| **C4 · Atomic Cancel-vs-Publish** | [`storage.py`](src/rpe_harness/storage.py) · [`server.py`](src/rpe_harness/server.py) · [`file_lock.py`](src/rpe_harness/file_lock.py) | Idempotent CLI (`runs cancel`) & guarded loopback HTTP (`POST /runs/<id>/cancel`). Immediately fences publication; returns honest `too_late` if publication already started; portable `fcntl` (POSIX) + `msvcrt` (Windows) bounded polling locks with jittered backoff (50ms→2s ±20%, default 300s) and structured retryable `lock_timeout` on expiry. |
| **DSH / Cordis Thin Adapter** | [`integrations/dsh/`](integrations/dsh/) | Zero-dependency Node.js ESM reference adapter over the Host CLI: spawns `rpe-harness host` via `execFile`, injects non-spoofable host identity (`host_id`, `owner`, `session_id`, `turn_id`, `tool_call_id`), keeps model tools and host-only actions separate, and supports cross-host handoff with fresh host context and re-authorization. See [DSH adapter README](integrations/dsh/README.md). |
| **Hermes Native Plugin** | [`integrations/hermes/`](integrations/hermes/) | Native Hermes plugin (not a thin `host` bridge): provides the `rpe_task` tool, observation hooks (`on_session_start`, `pre/post_llm_call`, `pre/post_tool_call`, `pre/post_api_request`, session events), event submission through `rpe-harness events submit` and the per-session authenticated loopback broker, and an independent post-session gate that re-reads persisted receipts and artifacts. See [Hermes integration README](integrations/hermes/README.md). |
| **3-OS Containment & Signed Assets** | [`evolution/sandbox.py`](src/rpe_harness/evolution/sandbox.py) · [`assets/`](src/rpe_harness/assets/) | Native OS containment across all 3 platforms: macOS `sandbox-exec`, Linux `bwrap` (`bubblewrap` with `--unshare-pid` + read-only input mount), and Windows Win32 **Job Object** (`ctypes`: suspended assignment + hard process memory cap + `ActiveProcessLimit=1` + `KILL_ON_JOB_CLOSE`), paired with honest `sandbox_capabilities()` reporting and SHA-256 / RSA-SHA256 asset provenance. In 2.6, evolution and assets verbs run on Windows via handle-level no-follow/reparse-point path validation, within the declared Windows containment limits above. |
| **2-Round Red-Team Hardening (`v2.3.1–v2.3.2`)** | [`tests/test_v231_hardening.py`](tests/test_v231_hardening.py) · [`tests/test_v232_hardening.py`](tests/test_v232_hardening.py) | Audited across 2 independent read-only red-team rounds (**264 dedicated hardening tests**): loopback `Host`/port & same-origin `Origin` DNS-rebinding guards on both `server.py` and `inbox.py`, `frame-ancestors 'none'` clickjacking headers, bounded `read_regular_file` anti-FIFO/symlink sandbox reads, frozen SQLite snapshots with `set_progress_handler` step limits, and malformed UTF-8/nesting resilience on MCP stdio. |

### Host Support Status

| Host / client type | Integration | MCP / native-plugin status |
| :--- | :--- | :--- |
| Claude Code · Codex CLI · Cursor · other MCP stdio clients | `rpe-harness mcp` (stdio MCP) | **MCP:** supported; exposes model-safe tools only, approval stays out-of-band (`rpe-harness inbox` or `HostAPI`) |
| DSH / Cordis | [`integrations/dsh/`](integrations/dsh/) Node.js `execFile` reference adapter over `rpe-harness host` | **Adapter (not MCP, not a native plugin):** source-checkout reference bridge; not published to npm |
| Hermes | [`integrations/hermes/`](integrations/hermes/) native plugin + `rpe-harness hermes run` | **Native plugin:** supported via `rpe_task`, hooks, events submit/broker, independent gate; no MCP server configuration or MCP test suite is shipped for Hermes |
| Custom hosts | `HostAPI` / `rpe-harness host ...` JSON CLI | **Embedding API:** supported; construct `TrustedHostAction` only from your host's real approval callback |

---

## ⚖ How RPE Compares

Versions and dates below were checked on 2026-12-16. External projects change quickly — follow the linked release pages for current behavior. RPE is deliberately narrow, so the table also includes the two baselines it is usually compared against: a coding host's native tools and permissions, and a plain script.

| Dimension | **LangGraph 1.3.3** ([PyPI](https://pypi.org/project/langgraph/1.3.3/), 2026-12-12) | **Temporal 1.38.0** ([PyPI](https://pypi.org/project/temporalio/1.38.0/), 2026-12-09) / **Trigger.dev SDK 4.9.8** ([npm](https://www.npmjs.com/package/@trigger.dev/sdk/v/4.9.8), 2026-12-15) | **PydanticAI 2.81.0** ([PyPI](https://pypi.org/project/pydantic-ai/2.81.0/), 2026-12-11) | **Host-native tools & plain scripts** (baseline) | **RPE-Harness 2.4.1** ([release notes](docs/releases/2.4.1.md), 2026-12-12) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Group / primary role** | Agent orchestration framework: multi-agent state graphs | Durable workflow server / managed task runtime | Typed agent SDK | Coding-agent built-in tools plus Python/shell scripts | **Local verifiable execution and approval kernel for deterministic data cleaning/transformation (CSV/JSON/env/SQLite)** |
| **Infrastructure** | Framework + checkpointer | Temporal server and workers; Trigger.dev cloud or self-hosted workers | SDK + your runtime | Whatever the host OS provides | **Zero daemon · 1 SQLite ledger · 2 runtime deps (`openpyxl`, `cloudpickle`); dev tools only via `.[dev]`** |
| **HITL approval boundary** | Graph `interrupt()` node; the application supplies the approval UI | Workflow waitpoints / approval code you write | Tool approval configured by the application | Host permission prompt per command or tool call | **Host-only `TrustedHostAction` bound to proposal generation and digest; confirmation and execution never enter MCP or model tools** |
| **Host-native permissions / sandbox / approval** | No built-in OS sandbox or permission layer; tool nodes run with the application's own privileges and approval UI | Workers run with the credentials and OS permissions you grant; approval is workflow code; isolation depends on deployment | No built-in OS sandbox or approval UI; tools run in your process with your permissions | Host prompts, OS sandbox/ACL and per-command approval apply directly; approval is per action, not bound to an immutable proposal digest | **Approval: host-only digest-bound `TrustedHostAction`. Execution: fixed catalog contracts only (no arbitrary shell/code tool). Candidate isolation: OS backends (macOS `sandbox-exec`, Linux `bwrap`, Windows Job Object) with declared limits; Windows filesystem/network remain host ACL; not a sandbox for arbitrary same-UID code.** |
| **Just use a script** | Tool nodes are usually plain functions/scripts; the framework adds orchestration, not verification | Activities/tasks are code you write; the platform adds durability and retries, not result verification | Tools are functions/scripts; the SDK adds typed calls, not independent result checks | **The simplest baseline for deterministic edits:** full flexibility and no extra process, but you write your own tests, atomic no-overwrite write, and audit trail. Appropriate for one-off or arbitrary tasks | **For supported contracts only**, RPE adds digest-bound approval, an independent oracle, atomic no-overwrite publish and a SQLite audit receipt. Arbitrary or one-off tasks are better served by a reviewed script with host approval/sandbox. Trade-off: fixed contract scope and an extra approval step. |
| **Result proof** | User-written node logic | Workflow code | Schema validation + LLM-as-a-judge or application logic | Depends entirely on the script/host; no shared oracle or ledger | **Independent deterministic Oracle + atomic no-overwrite publish + SQLite receipt** |
| **Cross-platform** | Python / JS | Server and workers (cloud / Docker / self-hosted) | Python / TS | Host OS dependent | **Linux · macOS · Windows (built-in contracts; evolution/assets supported with declared containment limits)** |
| **Not a fit for (不适用场景)** | When you do not need a graph runtime | When you do not need durable distributed workflow execution | When you do not need a typed agent SDK | When you need auditable binding between approval, execution and output verification | **Arbitrary coding/refactoring, shell automation, multi-agent orchestration, long-running cloud workflows, multi-tenant untrusted use, or tasks outside the seven fixed contracts (six ready + one adapter-gated)** |

Sources (accessed 2026-12-16): [LangGraph docs](https://docs.langchain.com/oss/python/langgraph/overview) · [Temporal docs](https://docs.temporal.io/) · [Trigger.dev docs](https://trigger.dev/docs) · [PydanticAI docs](https://pydantic.dev/docs/ai/) · [RPE-Harness 2.4.1 release notes](docs/releases/2.4.1.md). The previous "TrueForge" column entry was removed because no verifiable version or source could be located.

---

## 📊 Historical Benchmarks

> **Historical data.** The tables below preserve the 2026-11-27 records from `v1.18.0` and `v2.3.2`. The models were not rerun for this revision; the C3 records do not include archived prompts, raw responses or response-model identities. Treat these numbers as historical records with the stated limits, not as current performance claims.

### C3 small-file comparison (`v1.18.0`–`v1.19.0`, 2026-11-27)

The [small-file benchmark](reports/v1.18.0/c3-multimodel-comparison/README.md) ran four controlled tasks per model: **two positive deterministic execution tasks** (`dispatch-tabs`, a CSV transform, and `json-lexical-minify`) and **two negative boundary probes** (`pending-account-key` and `conflicting-sources`). Both paths passed 4/4 checks per model across five model runs (20/20 overall), so the pass counts do not distinguish the paths. The [correction record](reports/v1.18.0/c3-multimodel-comparison/correction.json) recomputes the split from the unchanged `results.json`.

**Positive tasks (2 tasks; default reduction).** The default reduction covers only the two positive execution tasks. The older combined percentages mixed in the two zero-token probes (`−64.4%` for MiMo, for example: 309/869 tokens) and remain only in the historical `results.json` and report; they are not the default metric.

| Model | Harness Mode | RPE Pass | Native Pass | RPE Usage | Native Usage | Reduction (positive tasks) |
| :--- | :--- | :---: | :---: | ---: | ---: | ---: |
| **`qwen4-max`** (Alibaba Qwen) | Raw Chat API | **2/2** | 2/2 | **362 tok** | 575 tok | **−37.0%** |
| **`mimo-v2.6-pro`** (Xiaomi) | Raw Chat API | **2/2** | 2/2 | **309 tok** | 589 tok | **−47.5%** |
| **`deepseek-chat`** (DeepSeek) | Raw Chat API | **2/2** | 2/2 | **219 tok** | 364 tok | **−39.8%** |
| **`gpt-6.1-sol`** (OpenAI) | `codex-cli` Agent CLI | **2/2** | 2/2 | **28,156 tok** | 51,001 tok | **−44.8%** |
| **`Gemini`** (Google) | Antigravity Subagent | **2/2** | 2/2 | **159 chars** *(2 calls)* | 157 chars *(2 calls)* | **+1.3% chars** *(tokens unexposed)* |

**Negative probes (2 tasks; RPE local interception).** On both probes RPE's C2 source resolver returned `needs_user` / `conflict` locally with **0 model calls and 0 tokens**; the native path called the model and also passed both probes.

| Model | Harness Mode | RPE Pass | Native Pass | RPE Usage | Native Usage |
| :--- | :--- | :---: | :---: | ---: | ---: |
| **`qwen4-max`** (Alibaba Qwen) | Raw Chat API | **2/2** | 2/2 | **0 calls · 0 tok** | 310 tok |
| **`mimo-v2.6-pro`** (Xiaomi) | Raw Chat API | **2/2** | 2/2 | **0 calls · 0 tok** | 280 tok |
| **`deepseek-chat`** (DeepSeek) | Raw Chat API | **2/2** | 2/2 | **0 calls · 0 tok** | 177 tok |
| **`gpt-6.1-sol`** (OpenAI) | `codex-cli` Agent CLI | **2/2** | 2/2 | **0 calls · 0 tok** | 37,085 tok |
| **`Gemini`** (Google) | Antigravity Subagent | **2/2** | 2/2 | **0 calls · 0 chars** | 46 chars *(2 calls)* |

**Reading the C3 tables.**

- **2 positive + 2 negative probes.** The two negative probes test only local rejection of missing or conflicting sources; because both paths passed 4/4 under their own rules, the published 20/20 all-pass total has no discrimination on those probes. On them RPE made no model calls and consumed no tokens, while the native path emitted tokens or characters.
- **Interface metering.** Codex CLI token counts include the full CLI system/tool prompt and startup overhead on every call; they support only within-interface comparisons and cannot be compared with raw Chat API absolute totals. Gemini via the Antigravity subagent did not expose provider token usage, so only output characters and call counts are recorded; on the positive tasks RPE used 2 more output characters (+1.3%), not a reduction.
- **No extrapolation.** These are historical `v1.18.0`–`v1.19.0` records from 2026-11-27 with small controlled inputs (6-row CSV / 7-row JSON), no archived raw prompts or replies, no response-model identity and no `scoring_version`. Do not extrapolate to session costs, provider billing, or large multi-hour unattended workloads.

### Historical `v2.3.2` benchmark · **historical scoring** · seven shared steps and three extra checks

> **Historical scoring.** These records use the historical scoring rules that predate the `independent-seed/v2` scorer; the newer scorer added independent references after the runs. The original JSON keeps the legacy `wall_time_speedup_x` field, which is a 7-step direct vs 10-step RPE timing ratio and not a seven-step speedup; the [v2.3.2 correction record](reports/v2.3.2/long-horizon-benchmark/correction.json) documents this and the missing response-model/scoring metadata without changing the historical bytes.

On 2026-11-27, five model runs covered SQLite export, CSV deduplication and filtering, JSON patching and minification, an environment file edit and a source conflict. Across the seven shared steps, direct output passed **24/35** checks and RPE passed **35/35** under their respective rules. Model names link to raw results.

| Model and interface | Direct pass | RPE pass | Failed direct steps | Direct → RPE usage | Reduction |
| :--- | ---: | ---: | :--- | ---: | ---: |
| [Qwen4 Max · API](reports/v2.3.2/long-horizon-benchmark/results.json) | 5/7 | 7/7 | CSV deduplication, filtering | 35,209 → 709 tokens | 98.0% |
| [MiMo v2.6 Pro · API](reports/v2.3.2/long-horizon-benchmark/results-mimo-v2.6-pro.json) | 4/7 | 7/7 | CSV deduplication, filtering, environment file edit | 33,819 → 727 tokens | 97.9% |
| [DeepSeek Chat · API](reports/v2.3.2/long-horizon-benchmark/results-deepseek-chat.json) | 5/7 | 7/7 | CSV deduplication, filtering | 23,119 → 494 tokens | 97.9% |
| [gpt-6.1-sol · Codex CLI](reports/v2.3.2/long-horizon-benchmark/results-gpt-6.1-sol.json) | 5/7 | 7/7 | CSV deduplication, environment file edit | 112,981 → 75,232 tokens | 33.4% |
| [Gemini · Antigravity](reports/v2.3.2/long-horizon-benchmark/results-gemini.json) | 5/7 | 7/7 | CSV deduplication, filtering | 22,482 → 632 output chars | 97.2% |

**Reading the table.** The [original script](https://github.com/Audrey-cn/rpe-harness/blob/b8719731151d5d581fc8d846cdf1f2ae015be516/scripts/long_horizon_benchmark.py) checked some direct answers against files produced by RPE. The two paths used different prompts and scoring rules. RPE handled JSON minification and conflict detection without a model call. Codex CLI usage includes startup instructions and tool definitions. Gemini exposed output characters only. These runs cannot predict session costs or establish independently scored accuracy.

**Three additional checks.** Only RPE ran the destructive SQL guard, stale approval and cancellation check, and MCP inbox workflow, passing **15/15**. Historical timing totals include these steps. The [full report and correction](reports/v2.3.2/long-horizon-benchmark/README.md) preserves the recorded timings and explains how the [newer `independent-seed/v2` scoring script](https://github.com/Audrey-cn/rpe-harness/blob/db60cffb6fbe48f69d8e85e884440083eb441914/scripts/long_horizon_benchmark.py#L597-L620) differs.

---

## 🚀 Quickstart

### 1. Install (Linux / macOS / Windows)

Install the published [`v2.4.1` wheel](https://github.com/Audrey-cn/rpe-harness/releases/tag/v2.4.1) in a virtual environment with Python 3.11 or newer. Review the [upgrade notes](docs/releases/2.4.1.md) before upgrading. Rolling back to the original `v2.3.2` requires a pre-upgrade snapshot.

**PyPI status:** `rpe-harness` is **not yet published to PyPI** — do not rely on `pip install rpe-harness` until the first confirmed release. The release workflow is prepared for TestPyPI → PyPI OIDC Trusted Publishing with attestations and no long-lived tokens, but publishing requires repository environments/Trusted Publisher setup and explicit confirmation. Until then use the GitHub Release wheel below. After the 2.5 release, the preferred command will be `python -m pip install rpe-harness==2.5.0` (the exact version is fixed at release time).

The `v2.4.0` tag remains for traceability after its [Linux release check failed](https://github.com/Audrey-cn/rpe-harness/actions/runs/48959090451). Version `2.4.1` [fixed a read-only check that could release SQLite locks](https://github.com/Audrey-cn/rpe-harness/pull/4) and added a [two-process regression test](tests/test_review_execution_selection.py#L20-L53).

```bash
python -m pip install https://github.com/Audrey-cn/rpe-harness/releases/download/v2.4.1/rpe_harness-2.4.1-py3-none-any.whl
rpe-harness host capabilities
```

Look for `"version": "2.4.1"` and inspect `contract_readiness`. The [local JSON walkthrough](docs/host-selected-delivery.md#try-the-cli) uses temporary files and requires no model key. After approval and execution, check that the output keeps both `"0041"` and `1.00e+2`.

To work from source, use a separate environment and run the following commands.

```bash
git clone https://github.com/Audrey-cn/rpe-harness.git
cd rpe-harness
python -m venv .venv
# macOS/Linux: source .venv/bin/activate  |  Windows: .venv\Scripts\activate
pip install -e ".[dev]"
rpe-harness host capabilities
```

Runtime needs only the two declared dependencies (`openpyxl`, `cloudpickle`); the optional `.[dev]` extra adds test and lint tools (`pytest`, `pytest-asyncio`, `PyYAML`, `ruff`).

### 2. Configure a client that accepts `mcpServers`

```json
{
  "mcpServers": {
    "rpe-harness": {
      "command": "rpe-harness",
      "args": ["mcp", "--owner", "alice", "--session-id", "dev-1", "--workspace", "/path/to/workspace"]
    }
  }
}
```

**First end-to-end MCP run.** Create `/path/to/workspace/input.json` containing `{ "name" : [1, 2] }`. Then send this complete `tools/call` from the MCP client (the draft includes requirements, literal quotes and mapped fields):

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "method": "tools/call",
  "params": {
    "name": "rpe_start_task",
    "arguments": {
      "task": "Normalize input.json to out.json, minify and preserve all values.",
      "draft": {
        "capability": "json.normalize",
        "constraints": [],
        "execution": {"input_path": "input.json", "output_path": "out.json", "style": "minify"},
        "requirements": [
          {"text": "Normalize JSON", "quote": "Normalize", "fields": ["/capability"]},
          {"text": "Read input.json", "quote": "input.json", "fields": ["/execution/input_path"]},
          {"text": "Write out.json", "quote": "out.json", "fields": ["/execution/output_path"]},
          {"text": "Minify", "quote": "minify", "fields": ["/execution/style"]},
          {"text": "No extra constraints", "quote": null, "fields": ["/constraints"]}
        ],
        "unresolved": []
      }
    }
  }
}
```

Expect `result.structuredContent.status == "awaiting_confirmation"` with `operation_id`, `digest` and `generation: 1`; `out.json` does not exist yet. Call `rpe_capabilities` first for `contract_readiness` and the per-capability `contract_metadata` / `contract_schemas` (draft `oneOf` branches) — options, enums and defaults are discovered from capabilities, not guessed.

Approve and execute out-of-band from a trusted terminal:

```bash
rpe-harness inbox --db ~/.local/share/rpe-harness/runs.sqlite --owner alice
# or the loopback Web UI:
rpe-harness inbox --web --db ~/.local/share/rpe-harness/runs.sqlite --owner alice
```

The interactive CLI needs a TTY; after approve & execute it prints `status`, `artifact`, `verification` and `error`, and exits nonzero on failure. Add `--locale en` for the English review summary (presentation only; the canonical summary and digest are unchanged). `inbox --web` prints a one-time pairing code in the trusted terminal: open `http://127.0.0.1:18401/`, enter the code to pair this browser, then approve. Web approval requires that pairing exchange (HttpOnly session cookie + per-session CSRF token); loopback alone is not authentication. Without a TTY use `--allow-headless --pairing-file <0600 file with a preset one-time code>` (or the experimental `--experimental-token-file`, which is never counted as trusted human confirmation). After success, inspect the artifact path:

```bash
rpe-harness host show <operation_id> --owner alice --db ~/.local/share/rpe-harness/runs.sqlite
```

Expect `status: "succeeded"`, `artifact.path` = `/path/to/workspace/out.json`, and `verification.passed: true`; the file contains `{"name":[1,2]}`. If a step stops, [docs/troubleshooting.md](docs/troubleshooting.md) lists causes and next steps for `needs_context`, `unsupported`, `stale`, `forbidden`, `too_late`, `rejected` and `interrupted`, plus the exit-code matrix.

Only model-safe read/proposal tools (`rpe_capabilities`, `rpe_start_task`, `rpe_show_task`, `rpe_reconcile_task`) are exposed over MCP; `confirm/execute/cancel/handoff` stay host-side.

**MCP `isError` convention.** Tool input/precheck failures, forbidden owners and database/runtime errors return `result.isError: true` with structured `structuredContent` (`status: "error"` or `"needs_context"`, `error_code`, `error`, `missing`, `errors`). An accepted `rpe_start_task` call returns `isError: false` even when `structuredContent.status` is `needs_context`, `unsupported` or `awaiting_confirmation` — read the business status there. JSON-RPC protocol errors (unknown method or privileged tool, invalid `tools/call` parameters, server initialization failure) use the JSON-RPC `error` object instead. Plugin entry-point import failures are reported in `plugin_load_errors`.

### 3. Register Your Own Verifiable Contract (`ContractPlugin` SDK)

```python
from rpe_harness.contract_sdk import ContractPlugin, DEFAULT_REGISTRY

DEFAULT_REGISTRY.register(ContractPlugin(
    capability="acme.redact",
    executor_id="plugin/acme-redact",
    input_formats=("txt",),
    validate_options=lambda opts, raw: {},
    execute=lambda plan, raw: (raw.replace(b"SECRET", b"[REDACTED]"), {}),
    verify=lambda plan, raw, staged: {
        "passed": b"SECRET" not in staged,
        "checks": {"secret_removed": b"SECRET" not in staged},
    },
))
```

Or publish via `[project.entry-points."rpe_harness.contracts"]` in `pyproject.toml` for automatic discovery.

### 4. Embed from Python (`HostAPI`)

RPE can prepare a CSV deduplication or JSON formatting proposal from an exact request and host-selected file. See the [CLI and Python examples](docs/host-selected-delivery.md). Approval and execution remain separate.

```python
from rpe_harness.host_api import HostAPI, TrustedHostAction

api = HostAPI("/path/to/runs.sqlite")
request_payload = {
    "raw": "Normalize input.json to out.json, minify and preserve all values.",
    "draft": {
        "capability": "json.normalize",
        "constraints": [],
        "execution": {"input_path": "input.json", "output_path": "out.json", "style": "minify"},
        "requirements": [
            {"text": "Normalize JSON", "quote": "Normalize", "fields": ["/capability"]},
            {"text": "Read input.json", "quote": "input.json", "fields": ["/execution/input_path"]},
            {"text": "Write out.json", "quote": "out.json", "fields": ["/execution/output_path"]},
            {"text": "Minify", "quote": "minify", "fields": ["/execution/style"]},
            {"text": "No extra constraints", "quote": None, "fields": ["/constraints"]},
        ],
        "unresolved": [],
    },
}

# 1. Model drafts an unprivileged operation (never auto-confirms)
op = api.start_task(request_payload, {
    "host_id": "my-app", "owner": "alice",
    "session_id": "sess-1", "workspace": "/path/to/workspace",
})
assert op["status"] == "awaiting_confirmation", op

# 2. Only your trusted host UI callback constructs TrustedHostAction
receipt = api.confirm_task(
    op["operation_id"], op["digest"],
    TrustedHostAction(owner="alice", operation_id=op["operation_id"],
                      generation=op["generation"], digest=op["digest"], actor="alice"),
)

# 3. Deterministic execution + independent oracle verification
result = api.execute_task(op["operation_id"], "alice", confirmation_id=receipt["confirmation_id"])
assert result["status"] == "succeeded", result.get("execution_result")
assert result["artifact"]["path"].endswith("out.json")
```

### 5. Embed from Node.js / Any JS Host (Claude Code · Codex CLI · Custom Agents)

Requires **Node.js >= 20** and a Python 3.11+ environment where `rpe-harness` is installed (activate the venv or pass `pythonPath` / set `RPE_HARNESS_PYTHON`; the default is `python` on Windows and `python3` on POSIX). `modelTools` exposes the same four model-safe tools as MCP (`rpe_capabilities`, `rpe_start_task`, `rpe_show_task`, `rpe_reconcile_task`); `trustedActions` stays host-only. The bridge's outer timeout follows `--timeout + 15s` (so `executeTask({..., timeout: 60})` is allowed 75 seconds).

```js
import { createDshRpePlugin } from './integrations/dsh/index.mjs'; // zero-dep Node.js reference bridge

const { modelTools, trustedActions } = createDshRpePlugin({
  dbPath: '/path/to/runs.sqlite',
  repoRoot: '/path/to/rpe-harness',
});

// Expose ONLY `modelTools` to the LLM; keep `trustedActions` strictly host-side
const op = await modelTools.rpe_start_task(modelDraft, {
  owner: 'alice', sessionId: 'host-sess-1', workspace: '/path/to/workspace',
});
const conf = await trustedActions.confirmTask({
  operationId: op.operation_id, digest: op.digest,
  generation: op.generation, owner: 'alice', userApproved: true,
});
const res = await trustedActions.executeTask({
  operationId: op.operation_id, owner: 'alice', confirmationId: conf.confirmation_id,
});
```

---

## ⚠ Honest Scope & Current Limits

We publish boundaries as openly as benchmarks:

1. **Available operations.** Check [`contract_readiness`](src/rpe_harness/host_api.py#L24-L56) before proposing a task. The catalog lists seven contracts: six are `ready` by default, and `xlsx.inspect` is adapter-gated (`unsupported` / `no_adapter` on a default install). Readiness also requires the platform and sandbox prerequisites in `platform_requirements` and an exported execution JSON Schema: non-darwin hosts report `xlsx.inspect` as `unavailable` / `platform_unsupported`, and a capability without an exportable schema is `schema_pending`, never `ready`. Check again after configuring an adapter and use only operations marked `ready`.
2. **OS containment scope across platforms.** `sandbox_capabilities()` reports the exact guarantees per OS. macOS `sandbox-exec` denies forks and restricts filesystem/network access. Linux `bwrap` isolates filesystem/network access, mounts the job directory and copied input read-only, grants writes only to a dedicated staging directory, and masks the Harness package directory when it is mounted under the interpreter prefix; `pid_namespace_mode` explicitly reports `unshare_pid` when PID-namespace teardown contains descendants, or `fallback_no_pid_namespace` when the host denies that namespace. Linux candidate execution requires kernel/AppArmor support for `bwrap --unshare-pid` and fails closed when unavailable (`candidate_execution_available=false`, with a reason). The fallback command remains available for diagnostics with filesystem/network limits, but its process-group cleanup cannot contain descendants that change process groups and is never used to run untrusted candidates. `postflight` input/output reads reject symlinks and non-regular files and enforce byte limits. Windows `windows-job-object` enforces hard process memory, `ActiveProcessLimit=1`, and process-tree `KILL_ON_JOB_CLOSE` containment; filesystem and network remain host ACL (`host_acl_only`), not an OS sandbox. Unsupported platforms report `sandbox_backend()` as `unavailable` and candidate execution fails closed there. In 2.6 the evolution and assets verbs run on Windows using handle-level no-follow/reparse-point path validation; their filesystem and network isolation still relies on host ACL (`host_acl_only`), and same-UID processes are not isolated. The fixed built-in contracts stay available on all platforms.
3. **Soak vs multi-day chaos**: `v2.1.0` ships a reproducible **120-iteration fault-injection soak harness** ([`scripts/soak_test.py`](scripts/soak_test.py), [`receipt`](reports/v2.1.0/soak/README.md): **120/120 pass**, 0 leaked staging files, SQLite `PRAGMA integrity_check == ok`); multi-day distributed chaos benchmarks remain out of scope for a single-node local kernel.

---

## 📚 Documentation & Verification

| Topic | Link |
| :--- | :--- |
| Full Chinese documentation & CLI/HTTP reference | [README.zh-CN.md](README.zh-CN.md) |
| Contributing, local development & PR checklist | [CONTRIBUTING.md](CONTRIBUTING.md) |
| Security policy & disclosure | [SECURITY.md](SECURITY.md) |
| Release notes index | [CHANGELOG.md](CHANGELOG.md) · [docs/releases/2.4.1.md](docs/releases/2.4.1.md) |
| Evidence policy (append-only) | [reports/EVIDENCE_POLICY.md](reports/EVIDENCE_POLICY.md) |
| Archived historical reports (path → archive index) | [reports/ARCHIVE_INDEX.md](reports/ARCHIVE_INDEX.md) |
| Architecture design record (1.6, historical) [ZH] | [docs/architecture.md](docs/architecture.md) |
| Local JSON host-selected delivery walkthrough | [docs/host-selected-delivery.md](docs/host-selected-delivery.md) · [中文](docs/host-selected-delivery.zh-CN.md) |
| Troubleshooting: status codes, exit codes, recovery [ZH] | [docs/troubleshooting.md](docs/troubleshooting.md) |
| Capability catalog & addressing (research preview) | [docs/capability-addressing.md](docs/capability-addressing.md) · [中文](docs/capability-addressing.zh-CN.md) |
| MCSI spec (research preview) [ZH] | [docs/mcsi-spec.md](docs/mcsi-spec.md) |
| Progenitor / Akasha asset fusion design [ZH] | [docs/fusion.md](docs/fusion.md) |
| Historical plans & specs (archived) [ZH] | [docs/superpowers/README.md](docs/superpowers/README.md) |
| Hermes native plugin integration | [integrations/hermes/README.md](integrations/hermes/README.md) · [中文](integrations/hermes/README.zh-CN.md) |
| Node.js universal host bridge reference & E2E tests | [integrations/dsh/README.md](integrations/dsh/README.md) |
| 5-family live C3 comparison report [ZH] | [reports/v1.18.0/c3-multimodel-comparison/README.md](reports/v1.18.0/c3-multimodel-comparison/README.md) |
| Real-Hermes XLSX paired verification (`v1.15.3`) [ZH] | [reports/v1.15.3/1.15.3兼容与复验.md](reports/v1.15.3/1.15.3兼容与复验.md) |
| License | [MITNC-1.0](LICENSE) · [Third-Party Notices](THIRD_PARTY_NOTICES.md) |

I support open research. I oppose [Anthropic’s plan](https://www.anthropic.com/news/expanding-safeguards-ai-research) to block LLM pretraining research on its next public Opus model while exempting its internal research models.

Original work covered by [MITNC-1.0](LICENSE) is source-available. It does not meet the [Open Source Definition](https://opensource.org/osd). Under Section 2(c), independent users may choose their tools for their own non-Anthropic purposes. Section 2 still applies, including its ban on knowingly providing the work to excluded parties. See [scope and exceptions](THIRD_PARTY_NOTICES.md) and the [previous MIT license](https://github.com/Audrey-cn/rpe-harness/blob/ef270c5c0bae4eb6e4b4989678525ac8383dd655/LICENSE).

---

## 🤝 Open Collaboration — Fork, Issues & PRs Welcome

**Try a first PR with three rows of CSV.** Can two warehouse receipts share the same text when joined with commas and still be different records? [Run the offline preview](CONTRIBUTING.md#first-pr) with Python 3.11+ or [browse open starter tasks](https://github.com/Audrey-cn/rpe-harness/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22good%20first%20issue%22). No model or credentials required.

This project is openly developed and actively welcomes **Forks, Issues, and Pull Requests**! Whether you want to plug in a new `ContractPlugin`, adapt it to another coding agent host, report an edge case, or submit a fix, feel free to jump in:

- **Fork & build on it** — follow the terms for each file and preserve its notices.
- **Open an [Issue](https://github.com/Audrey-cn/rpe-harness/issues)** — bug reports, contract ideas, benchmark feedback, and questions are all appreciated.
- **Submit a [Pull Request](https://github.com/Audrey-cn/rpe-harness/pulls)** — small fixes, docs improvements, and new verified contracts are all welcome.

### Optional scoped MCP proposals

A trusted host can launch one `rpe mcp` process per turn with `--proposal-scope`.
Check `scoped_json_v1` in host capabilities first. Compute digests from the
user's selection before adding external context. Never accept a scope from
the model. Each digest is lowercase SHA-256 hex over UTF-8 bytes.

| Scope | Available action |
| --- | --- |
| `preview` | Report built-in capabilities only, without loading the SQLite skill catalog. |
| `read-<digest>` | Hash the exact input basename. Only `rpe_preview_json` can return its UTF-8 JSON text (up to 8192 bytes) as `untrusted_json`. |
| `copy-<digest>` | Hash the compact JSON array `[task,input_path,output_path,style]` with literal Unicode and no separator spaces. Only `rpe_start_task` can propose this copy. |
| `<digest>` | Hash the exact command `[RPE] pretty input.json output.json` or its `minify` form. Allow capabilities and a matching `json.normalize` proposal with empty constraints and unresolved items. |

Use distinct JSON basenames at the workspace root for a copy. Both preview
modes leave the ledger unopened. Treat file content as data. A digest confers
no authority to approve or execute. The host still reviews, confirms and
executes separately. Omitting the flag preserves the conventional tool set.
