<div align="center">

<img src="docs/banner.svg" alt="RPE-Harness — Local-First Verifiable Execution Kernel for Coding Agents" width="100%">

<br />

[![CI](https://github.com/Audrey-cn/rpe-harness/actions/workflows/ci.yml/badge.svg)](https://github.com/Audrey-cn/rpe-harness/actions/workflows/ci.yml) [![Release](https://img.shields.io/github/v/release/Audrey-cn/rpe-harness)](https://github.com/Audrey-cn/rpe-harness/releases/latest)

[`v2.4.1`](https://github.com/Audrey-cn/rpe-harness/releases/tag/v2.4.1) · `Linux (bwrap) / macOS (seatbelt) / Windows (Job Object)` · `Stdio MCP + Local Approval Inbox` · `7 Built-in Contracts + SDK` · `MIT License`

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

**RPE-Harness** runs file operations proposed by a coding agent on your machine. It uses one SQLite ledger and two direct dependencies (`openpyxl` and `cloudpickle`) and requires no background service.

- **💰 Let the model specify the rule and process the data locally.** For CSV deduplication, the model supplies the key columns and the executor handles the rows. Token usage varies by task and interface. See [five recorded runs](reports/v2.3.2/long-horizon-benchmark/README.md).
- **⚡ Check the file before delivery.** Contract checks can catch missing leading zeros in a CSV ID like `0041` or a changed JSON number spelling like `1.0`. Review the business rule separately.
- **🎯 Review before execution.** The host uses `HostAPI` to bind approval to the proposal version and digest. Changes to the parameters require fresh approval.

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
| **Zero-Dep Stdio MCP + Local Approval Inbox** | [`mcp_server.py`](src/rpe_harness/mcp_server.py) · [`inbox.py`](src/rpe_harness/inbox.py) | `rpe-harness mcp` speaks pure stdlib JSON-RPC 2.0 MCP for **Claude Code, Codex CLI, Cursor, and Hermes** (exposing only model-safe tools). Pair it with `rpe-harness inbox` (interactive CLI) or `rpe-harness inbox --web` (loopback-only CSRF-guarded Web Approval UI) for one-click trusted human confirmation & execution. |
| **Contract Plugin SDK (`rpe.contract/v1`)** | [`contract_sdk.py`](src/rpe_harness/contract_sdk.py) · [`dev_contracts.py`](src/rpe_harness/dev_contracts.py) · [`proposal_worker.py`](src/rpe_harness/proposal_worker.py) | The catalog lists seven contracts. CSV deduplication and filtering, JSON formatting and patching, environment edits and SQLite exports are ready by default. `xlsx.inspect` requires an adapter. Register plugins through `entry_points`. |
| **C2 · Narrow Source Resolver** | [`source_resolver.py`](src/rpe_harness/source_resolver.py) | Reads selected fields from authorized sources. Reports missing, conflicting, stale or forbidden inputs locally without calling a model. |
| **C4 · Host-Neutral Task Facade** | [`host_api.py`](src/rpe_harness/host_api.py) · [`operations.py`](src/rpe_harness/operations.py) · [`host_cli.py`](src/rpe_harness/host_cli.py) | 7 host-neutral methods (`start`, `show`, `confirm`, `execute`, `cancel`, `reconcile`, `handoff`) + thin JSON CLI (`rpe-harness host ...`). Imports **no** agent loop; reuses existing SQLite ledgers. |
| **C4 · Atomic Cancel-vs-Publish** | [`storage.py`](src/rpe_harness/storage.py) · [`server.py`](src/rpe_harness/server.py) · [`file_lock.py`](src/rpe_harness/file_lock.py) | Idempotent CLI (`runs cancel`) & guarded loopback HTTP (`POST /runs/<id>/cancel`). Immediately fences publication; returns honest `too_late` if publication already started; portable `fcntl` (POSIX) + `msvcrt` (Windows) locking. |
| **Universal Host Adapters** | [`integrations/dsh/`](integrations/dsh/) · [`integrations/hermes/`](integrations/hermes/) | Zero-dependency Node.js ESM &amp; Python thin bridges (`execFile` over `rpe-harness host`) ready for **Claude Code, Codex CLI, Hermes, or any custom agent host**. Injects non-spoofable `host_id` / `owner` / `session_id`; invalidates prior confirmations on cross-host handoff. |
| **3-OS Containment & Signed Assets** | [`evolution/sandbox.py`](src/rpe_harness/evolution/sandbox.py) · [`assets/`](src/rpe_harness/assets/) | Native OS containment across all 3 platforms: macOS `sandbox-exec`, Linux `bwrap` (`bubblewrap` with `--unshare-pid` + read-only input mount), and Windows Win32 **Job Object** (`ctypes`: suspended assignment + hard process memory cap + `ActiveProcessLimit=1` + `KILL_ON_JOB_CLOSE`), paired with honest `sandbox_capabilities()` reporting and SHA-256 / RSA-SHA256 asset provenance. |
| **2-Round Red-Team Hardening (`v2.3.1–v2.3.2`)** | [`tests/test_v231_hardening.py`](tests/test_v231_hardening.py) · [`tests/test_v232_hardening.py`](tests/test_v232_hardening.py) | Audited across 2 independent read-only red-team rounds (**264 dedicated hardening tests**): loopback `Host`/port & same-origin `Origin` DNS-rebinding guards on both `server.py` and `inbox.py`, `frame-ancestors 'none'` clickjacking headers, bounded `read_regular_file` anti-FIFO/symlink sandbox reads, frozen SQLite snapshots with `set_progress_handler` step limits, and malformed UTF-8/nesting resilience on MCP stdio. |

---

## ⚖ How RPE Compares

| Dimension | **LangGraph** | **Temporal / Trigger.dev** | **PydanticAI / TrueForge** | **RPE-Harness** |
| :--- | :--- | :--- | :--- | :--- |
| **Primary Role** | Multi-agent state graph orchestration | Cloud-native durable workflow cluster | Typed agent SDK / cloud runtime | **Local-first verifiable execution & approval kernel** |
| **Infrastructure** | Heavy framework + checkpointer | Temporal server / cloud workers | SDK + external sandbox/telemetry | **Zero daemon · 1 SQLite file · 2 pip deps (`openpyxl`, `cloudpickle`)** |
| **HITL Boundary** | Graph `interrupt()` node | Workflow waitpoint | Tool-call approval | **Host-only `TrustedHostAction` + `proposal digest` + cross-host invalidation** |
| **Result Proof** | User-written node logic | Workflow code | Schema + LLM-as-a-judge | **Independent deterministic Oracle + atomic no-overwrite publish** |
| **Cross-Platform** | Python / JS | Cloud / Docker | Python / TS | **Linux · macOS · Windows (Python + Node.js Universal Adapters)** |

---

## 📊 Historical Benchmarks

The [small-file benchmark](reports/v1.18.0/c3-multimodel-comparison/README.md) on 2026-11-27 covered two file operations and two boundary checks. Both paths passed 20/20 checks across five runs. The table shows usage for each run.

| Model | Harness Mode | RPE Pass | Native Pass | RPE Usage | Native Usage | Reduction |
| :--- | :--- | :---: | :---: | ---: | ---: | ---: |
| **`mimo-v2.6-pro`** (Xiaomi) | Raw Chat API | **4/4** | 4/4 | **309 tok** | 869 tok | **−64.4%** |
| **`deepseek-chat`** (DeepSeek) | Raw Chat API | **4/4** | 4/4 | **219 tok** | 541 tok | **−59.5%** |
| **`qwen4-max`** (Alibaba Qwen) | Raw Chat API | **4/4** | 4/4 | **362 tok** | 885 tok | **−59.1%** |
| **`gpt-6.1-sol`** (OpenAI) | `codex-cli` Agent CLI | **4/4** | 4/4 | **28,156 tok** | 88,086 tok | **−68.0%** |
| **`Gemini`** (Google) | Antigravity Subagent | **4/4** | 4/4 | **159 chars** *(2 calls)* | 203 chars *(4 calls)* | **−21.7% chars** *(tokens unexposed)* |

### Historical `v2.3.2` benchmark · Seven shared steps and three extra checks

On 2026-11-27, five runs covered SQLite export, CSV deduplication and filtering, JSON patching and minification, an environment file edit and a source conflict. Across the seven shared steps, direct output passed **24/35** checks and RPE passed **35/35** under their respective rules. Model names link to raw results.

| Model and interface | Direct pass | RPE pass | Failed direct steps | Direct → RPE usage | Reduction |
| :--- | ---: | ---: | :--- | ---: | ---: |
| [Qwen4 Max · API](reports/v2.3.2/long-horizon-benchmark/results.json) | 5/7 | 7/7 | CSV deduplication, filtering | 35,209 → 709 tokens | 98.0% |
| [MiMo v2.6 Pro · API](reports/v2.3.2/long-horizon-benchmark/results-mimo-v2.6-pro.json) | 4/7 | 7/7 | CSV deduplication, filtering, environment file edit | 33,819 → 727 tokens | 97.9% |
| [DeepSeek Chat · API](reports/v2.3.2/long-horizon-benchmark/results-deepseek-chat.json) | 5/7 | 7/7 | CSV deduplication, filtering | 23,119 → 494 tokens | 97.9% |
| [gpt-6.1-sol · Codex CLI](reports/v2.3.2/long-horizon-benchmark/results-gpt-6.1-sol.json) | 5/7 | 7/7 | CSV deduplication, environment file edit | 112,981 → 75,232 tokens | 33.4% |
| [Gemini · Antigravity](reports/v2.3.2/long-horizon-benchmark/results-gemini.json) | 5/7 | 7/7 | CSV deduplication, filtering | 22,482 → 632 output chars | 97.2% |

**Reading the table.** The [original script](https://github.com/Audrey-cn/rpe-harness/blob/b8719731151d5d581fc8d846cdf1f2ae015be516/scripts/long_horizon_benchmark.py) checked some direct answers against files produced by RPE. The two paths used different prompts and scoring rules. RPE handled JSON minification and conflict detection without a model call. Codex CLI usage includes startup instructions and tool definitions. Gemini exposed output characters only. These runs cannot predict session costs or establish independently scored accuracy.

**Three additional checks.** Only RPE ran the destructive SQL guard, stale approval and cancellation check, and MCP inbox workflow, passing **15/15**. Historical timing totals include these steps. The [full report and correction](reports/v2.3.2/long-horizon-benchmark/README.md) preserves the recorded timings and explains how the [newer scoring script](https://github.com/Audrey-cn/rpe-harness/blob/db60cffb6fbe48f69d8e85e884440083eb441914/scripts/long_horizon_benchmark.py#L597-L620) differs.

---

## 🚀 Quickstart

### 1. Install (Linux / macOS / Windows)

Install the published [`v2.4.1` wheel](https://github.com/Audrey-cn/rpe-harness/releases/tag/v2.4.1) in a virtual environment with Python 3.11 or newer. Review the [upgrade notes](docs/releases/2.4.1.md) before upgrading. Rolling back to the original `v2.3.2` requires a pre-upgrade snapshot.

The `v2.4.0` tag remains for traceability after its [Linux release check failed](https://github.com/Audrey-cn/rpe-harness/actions/runs/48959090451). Version `2.4.1` [fixed a read-only check that could release SQLite locks](https://github.com/Audrey-cn/rpe-harness/pull/4) and added a [two-process regression test](tests/test_review_execution_selection.py#L20-L53).

```bash
python -m pip install https://github.com/Audrey-cn/rpe-harness/releases/download/v2.4.1/rpe_harness-2.4.1-py3-none-any.whl
rpe-harness host capabilities
```

Look for `"version": "2.4.1"` and inspect `contract_readiness`. The [local JSON walkthrough](docs/host-selected-delivery.md#试用-cli) uses temporary files and requires no model key. After approval and execution, check that the output keeps both `"0041"` and `1.00e+2`.

To work from source, use a separate environment and run the following commands.

```bash
git clone https://github.com/Audrey-cn/rpe-harness.git
cd rpe-harness
python -m venv .venv
# macOS/Linux: source .venv/bin/activate  |  Windows: .venv\Scripts\activate
pip install -e ".[dev]"
rpe-harness host capabilities
```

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

> Only model-safe read/proposal tools (`rpe_capabilities`, `rpe_start_task`, `rpe_show_task`, `rpe_reconcile_task`) are exposed over MCP. Approve & execute pending tasks out-of-band in one click via:
> ```bash
> rpe-harness inbox          # interactive terminal approval queue
> rpe-harness inbox --web    # loopback-only Web Approval UI (http://127.0.0.1:18401/)
> ```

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

RPE can prepare a CSV deduplication or JSON formatting proposal from an exact request and a host-selected file. See the [CLI and Python examples](docs/host-selected-delivery.md). Approval and execution remain separate.

```python
from rpe_harness.host_api import HostAPI, TrustedHostAction

api = HostAPI("/path/to/runs.sqlite")

# 1. Model drafts an unprivileged operation (never auto-confirms)
op = api.start_task(request_payload, {
    "host_id": "my-app", "owner": "alice",
    "session_id": "sess-1", "workspace": "/path/to/workspace",
})

# 2. Only your trusted host UI callback constructs TrustedHostAction
receipt = api.confirm_task(
    op["operation_id"], op["digest"],
    TrustedHostAction(owner="alice", operation_id=op["operation_id"],
                      generation=op["generation"], digest=op["digest"], actor="alice"),
)

# 3. Deterministic execution + independent oracle verification
result = api.execute_task(op["operation_id"], "alice", confirmation_id=receipt["confirmation_id"])
```

### 5. Embed from Node.js / Any JS Host (Claude Code · Codex CLI · Custom Agents)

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

1. **Available operations.** Check [`contract_readiness`](src/rpe_harness/host_api.py#L24-L56) before proposing a task. A default install reports `unsupported` and `no_adapter` for `xlsx.inspect`. Check again after configuring an adapter and use only operations marked `ready`.
2. **OS containment scope across platforms**: `sandbox_capabilities()` reports exact guarantees per OS. macOS `sandbox-exec` denies forks and restricts filesystem/network access. Linux `bwrap` isolates filesystem/network access and mounts the copied input read-only; `pid_namespace_mode` explicitly reports `unshare_pid` when PID-namespace teardown contains descendants, or `fallback_no_pid_namespace` when the host denies that namespace. Linux candidate execution requires kernel/AppArmor support for `bwrap --unshare-pid` and fails closed when unavailable (`candidate_execution_available=false`, with a reason). The fallback command remains available for diagnostics with filesystem/network limits, but its process-group cleanup cannot contain descendants that change process groups and is never used to run untrusted candidates. Postflight input/output reads reject symlinks and non-regular files and enforce byte limits. Windows `windows-job-object` enforces hard process memory, `ActiveProcessLimit=1`, and process-tree `KILL_ON_JOB_CLOSE` containment (filesystem/network remain host ACL).
3. **Soak vs multi-day chaos**: `v2.1.0` ships a reproducible **120-iteration fault-injection soak harness** ([`scripts/soak_test.py`](scripts/soak_test.py), [`receipt`](reports/v2.1.0/soak/README.md): **120/120 pass**, 0 leaked staging files, SQLite `PRAGMA integrity_check == ok`); multi-day distributed chaos benchmarks remain out of scope for a single-node local kernel.

---

## 📚 Documentation & Verification

| Topic | Link |
| :--- | :--- |
| Full Chinese documentation & CLI/HTTP reference | [README.zh-CN.md](README.zh-CN.md) |
| Progenitor / Akasha asset fusion design | [docs/fusion.md](docs/fusion.md) |
| Node.js universal host bridge reference & E2E tests | [integrations/dsh/README.md](integrations/dsh/README.md) |
| 5-family live C3 comparison report | [reports/v1.18.0/c3-multimodel-comparison/README.md](reports/v1.18.0/c3-multimodel-comparison/README.md) |
| Real-Hermes XLSX paired verification (`v1.15.3`) | [reports/v1.15.3/1.15.3兼容与复验.md](reports/v1.15.3/1.15.3兼容与复验.md) |
| License | [MIT](LICENSE) · [Third-Party Notices](THIRD_PARTY_NOTICES.md) |

---

## 🤝 Open Collaboration — Fork, Issues & PRs Welcome

This project is openly developed and actively welcomes **Forks, Issues, and Pull Requests**! Whether you want to plug in a new `ContractPlugin`, adapt it to another coding agent host, report an edge case, or submit a fix, feel free to jump in:

- **Fork & build on it** — customize, extend, or embed freely under the MIT License.
- **Open an [Issue](https://github.com/Audrey-cn/rpe-harness/issues)** — bug reports, contract ideas, benchmark feedback, and questions are all appreciated.
- **Submit a [Pull Request](https://github.com/Audrey-cn/rpe-harness/pulls)** — small fixes, docs improvements, and new verified contracts are all welcome.
