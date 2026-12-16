# Hermes 1.6 integration

<p><strong>English</strong> | <a href="README.zh-CN.md"><strong>简体中文</strong></a></p>

A single-user host can also enable `/rpe-csv` through the [local CSV delivery command](../../docs/hermes-delivery.md) [ZH]. That mode only creates a deduplication proposal from a host-selected CSV and the current session; the trusted host starts approval and execution separately.

The recommended path is `rpe-harness hermes run` from the repository or an installed wheel. It loads the native plugin per run and cleans up the temporary host home afterwards; it does not require a long-term installation into the daily Hermes configuration.

Version 1.6 adds `--entry-mode skills --catalog-root ...`: discovering real snapshots, native `skill_view` loading, source-context recovery, `rpe_task` execution and an independent gate. The authenticated parent entry handles the catalog and recovery, and the host reads an isolated snapshot. The native control arm can load the same snapshot; see [real skills](../../docs/real-skills.md) [ZH] for configuration and boundaries.

Version 1.5 real JSON tasks still use the same `rpe_task`, fixed contract anchors, out-of-host CLI and final independent gate; new candidates are selected and accepted on the Harness side, and the model does not choose unverified executors. Task artifacts record the actual JSON candidate/recipe version and content hash; candidate failures keep the structured steps and built-in fallback result. See [JSON upgrades](../../docs/json-upgrades.md) [ZH] for maintenance and upgrade entry points; it does not install a long-running maintenance process into daily Hermes.

The native plugin template lives under `rpe-harness/`: `plugin.yaml`, `__init__.py`, `register(ctx)`. The tool is `rpe_task` with toolset `rpe_harness`; observers also run in the native control arm, with only this tool disabled. `pre/post_tool_call`, `pre/post_api_request`, LLM and session events persist metadata together. A receipt is persisted before tool execution; execution uses an independent compatible Python and does not require openpyxl in Hermes's own environment.

The integration arm of the isolated launcher creates a per-run authenticated loopback execution endpoint in the trusted parent process before starting Hermes inside its file sandbox. The plugin submits business JSON through that endpoint; the external parent verifies the fixed workspace, real session/task/turn/API/tool-call IDs, SQLite receipt, contract and fresh input hash, then starts the fixed Harness CLI. Strict requests must also match the stable event ID and the actually specified tool policy; a turn that already has a persistent terminal state cannot start another task. The client connects only to the fixed `/task` route on `127.0.0.1`, without proxies or redirects; the endpoint limits JSON size and authenticates with a random per-session credential.

The Hermes sandbox stays enabled; candidates run in a Harness subprocess outside the host sandbox using their own single-layer sandbox, avoiding the macOS nested `sandbox_apply` limitation. The endpoint accepts no arbitrary command or code parameters; the model still cannot change registered capabilities, the frozen plan or the independent oracle. The fixed CLI execution budget is at most 120 seconds; on session exit, timeout or cancellation the endpoint is closed, the execution process group and registered descendants are reclaimed, and cleanup results are merged into `process_cleanup`. The launcher installs no long-running service or scheduled task; the native control arm does not create this execution endpoint.

Version 1.3 opens source files and output directories without following symlinks, passes descriptors to the fixed CLI, binds the source file on read, stages under the trusted database parent directory and publishes exclusively through the output directory descriptor. It covers path replacement after verification, during preparation and near the final publish check; it never creates artifacts outward through a replaced symlink. Staging/output must be on the same filesystem; binding is refused when the system does not support it. The trust boundary still includes the parent process, SQLite / its parent directory and the candidate owned-root; it cannot be described as complete file isolation from arbitrary same-UID processes. If the final check fails after publication, the original bound directory may retain verified files and the run stays failed; manual inspection is required, with no automatic retry. The 1.2 [original evidence](../../reports/v1.2.0/evidence/review/external-executor/README.md) is a preserved historical gap snapshot.

The 1.2 isolated command defaults to strict entry: disabling lazy search, exposing the flat business-parameter schema directly, using the official `llm_request` middleware to specify `rpe_task`, and specifying `none` after a matching persistent result is obtained. The official `tool_execution` middleware keeps real call/turn/API IDs. Execution admission checks the actual API policy; `none` or an incomplete policy cannot start a task, and no new call is accepted after a persistent terminal state in the same turn. A valid replay of the original call returns only the persistent result; a new turn can enter a new task. The final gate independently checks the actual policy, call chain and files; when the provider does not support or ignores the specified policy, it explicitly reports failed/unverified. `--request request.json` can anchor user parameters and source hash.

## 1.4 JSON entry

`rpe_task` uses explicit capability parameters; the flat JSON call is below, with paths relative to this workspace:

```json
{
  "capability": "json.normalize",
  "input_path": "source.json",
  "output_path": "result.json",
  "style": "pretty",
  "goal": "Adjust whitespace while preserving original string and number lexemes"
}
```

`style` is required and may only be `pretty` or `minify`; JSON does not accept key_columns, sheet, keep, encoding or delimiter. Without a capability it still behaves as tabular.deduplicate and requires key_columns. goal, input path and new output path are required for both capabilities. Optional JSON constraints support only preserve_original/preserve_order; the enforced preservation behavior does not depend on whether those options are written out. Versioned JSON requests support only schema_version=2 and contract_version=1; a fixed request can be derived from the [example](../../examples/json-normalize-v2.json).

JSON changes whitespace only outside strings, preserving member/array order, string escapes and number tokens. pretty uses two-space indentation with empty containers on one line; both styles end with exactly one LF. Fixed budgets are input 1 MiB, output 16 MiB, container depth 64, 100000 tokens and number-token length 256. Strict UTF-8 without BOM; top-level scalars are allowed; duplicate decoded keys, NaN/Infinity, lone surrogate code points, invalid syntax/UTF-8, trailing content and over-budget inputs are rejected. Input/output must be `.json`, output must not exist, and parameters cannot raise budgets. Byte budgets apply to receipt probing, bound descriptor reads, final verification, publication, recovery and feedback.

Receipts, stable entry IDs and the final gate all preserve style; pretty and minify are different contract identities. Unknown fields or missing required fields return a correctable invalid_task_arguments and persist metadata; such no-run rejections do not remove the requirement for real call and result verification. Only after a matching persistent terminal state is obtained later can strict entry allow summarization. Final `harness_verified=true` still requires re-verifying the real artifact; business rejections keep verified=false.

The isolated launcher's calling side may pass `--request /absolute/path/request.json` to anchor the user contract, or pass only the task prompt. JSON returns byte metrics and root_type, preserving original plan recovery, idempotency and state records. The 1.5 JSON code/recipe candidates can auto-activate after dedicated verification and CAS; actual version and hash enter the artifact; existing CSV uses the original suite and certificates are not borrowed across them. Legacy JSON genes remain discovery-only and are not imported for execution.

When loading the plugin manually, set `RPE_HERMES_DB`, `RPE_HERMES_WORKSPACE`, `RPE_HARNESS_PYTHON`, `RPE_HERMES_TOOL_ENABLED=1`, and make the `rpe_harness` package importable by the host Python. Plugin enablement is `plugins.enabled: [rpe-harness]`. The execution Python must have Harness and its openpyxl dependency installed; the default manual path directly starts that Python's Harness subprocess, does not manage the loopback endpoint, and does not create the launcher's strict session configuration automatically.

`rpe-harness hermes run` automatically manages package paths, strict configuration and the external endpoint lifecycle. `RPE_HERMES_BROKER_URL`/`RPE_HERMES_BROKER_TOKEN` are temporary configuration passed from the trusted launcher to the plugin; do not treat them as service settings that need manual long-term installation. If a manually loaded plugin is already inside an existing macOS sandbox, the direct path cannot impose a new sandbox on the candidate and should use the isolated launcher to manage external execution. Daily plugin configuration does not need to be modified for one test; test history stays in the specified temporary home.

Candidate RSS is read by the external trusted execution parent through standard-library ctypes/libproc, with a 128 MiB soft threshold and 20 ms polling supervision; it no longer starts `/bin/ps`. Read failures fail closed, and only a missing process returns an empty value. This supervision does not guarantee instantaneous allocation peaks; the candidate's network, file, fork, CPU and output limits, and each production independent verification, still apply separately. Existing CSV contract recipes/code can auto-activate based on evidence; core, host, new capabilities and verifiers can still form proposals and wait for a trusted verification set matching the change; candidates cannot lower the standard to self-approve.

To reproduce the experiment in an installed project's Python environment:

```python
from pathlib import Path
from tempfile import TemporaryDirectory
from rpe_harness.experiments.hermes_repeated import run_repeated_comparison
from rpe_harness.integrations.hermes_session import run_hermes_session
from rpe_harness.integrations.hermes_gate import evaluate_session

def session(prompt, workspace, db_path, *, tool_enabled, owner_root):
    host = run_hermes_session(prompt, workspace, db_path,
        tool_enabled=tool_enabled, owner_root=owner_root,
        entry_mode='strict' if tool_enabled else 'optional')
    if tool_enabled:
        host['entry_validation'] = evaluate_session(host, db_path, workspace)
    return host

with TemporaryDirectory(prefix="rpe-hermes-validation-") as owned:
    report = run_repeated_comparison(Path(owned)/"pairs", Path("comparison.json").resolve(),
                                     session, repetitions=3)
print(report["summary"])
```

Six handcrafted tasks, two arms and three repetitions make 36 independent new sessions with the same input bytes and the same original task prompt in alternating order; this is not a continuous multi-turn conversation-memory experiment. The native arm uses only Hermes file/terminal tools and writes its own processing code; the sandbox forbids reading Harness executors and verification answers. The integration arm uses the dedicated tool and its enforced entry policy. Tool schema/request-selection policy is a product difference; it does not claim the two arms' API requests are identical. External verification re-reads actual artifacts, compares them with handcrafted truth, and rejects tasks that require the original file to remain unchanged, produce no output and give the correct reason. The report keeps all failures and timeouts.

Usage is read from the presence of fields in real API events: missing values are null. Original total takes precedence; otherwise it is derived only when both input and output are reported; reasoning is already included in output and is not added again. Cache fields are reported separately. Host-synthesized `stream-*` response IDs only represent host response identity. Billing amounts are not recorded; token counts cannot directly imply subscription billing changes.

Test processes are reclaimed through independent process groups, direct spawn registration, ancestor tracking and identity re-checks. Registration covers processes the host directly creates; it is not described as a complete security boundary against arbitrary malicious detached processes. Formal tests use a dedicated workspace for this run and re-check live processes after cleanup. The Hermes host file sandbox allows writes only to the specified workspace, temporary session directory and database plus its known sidecars; it cannot clear shared caches, the global home or the daily gateway. This does not mean the external CLI obtains equivalent file isolation.

## Plugin template version and distribution

- The repository template `integrations/hermes/rpe-harness/plugin.yaml` tracks the Python package version (`pyproject.toml` / `rpe_harness.__version__`) and is guarded by `tests/test_adapter_distribution.py`. `rpe-harness hermes run` regenerates the session home's `plugin.yaml` from the installed package `__version__` (`prepare_home` in `hermes_session.py`) on every session, so the launcher path does not drift; drift only affects users who manually copy the repository template into a Hermes home.
- When copying `integrations/hermes/rpe-harness/` manually, use a template matching the installed `rpe-harness` version and let the template import the same installed Python package through `rpe_harness.integrations.hermes` (the same applies after installing the core from source with `pip install --no-deps`). The template has no independent version track and is not published as a separate PyPI package: the only version source is each distribution's `pyproject.toml`. Wheel users obtain the version-generated template through `rpe-harness hermes run`, keeping a single distribution artifact.
- Compatibility scope: the template targets the Hermes 1.6 native plugin API (`register(ctx)`, `plugin.yaml` with `kind: standalone`, `provides_tools: rpe_task`, and hook listeners); the isolated launcher generates session configuration in this shape. Re-check the plugin API when upgrading the Hermes host. If the adapter is ever split into a separate package, first document the version source, release process, tension with the single version source, and extra cost (see [docs/release-boundaries.md](../../docs/release-boundaries.md)).
