# Compatibility policy and product surface (2.6)

This document is the compatibility contract for RPE-Harness 2.6. It records the
frozen product surface (Q8), the stability level of every CLI command, and the
rules for changing versioned interfaces. Release asset provenance is covered
separately in [release-process.md](release-process.md).

## 1. Compatibility levels

| Level | Meaning | Change rules |
| :--- | :--- | :--- |
| `stable` | Documented, supported product surface. | Backward-compatible additions within a major release. Breaking changes require a major release, release notes, and a snapshot/rollback drill where state is involved. |
| `experimental` | Available for evaluation and reference integrations. | May change or be removed in any minor release without deprecation. Not a compatibility promise. |
| `legacy` | Kept for existing callers (the loopback JSON HTTP service and legacy JSON runtime routes). | Bug and security fixes only; no new features or routes. Not part of first-level navigation. |
| `frozen` | No expansion until the 3.0 gate (`Q8`). | Defect and security fixes only. New additions require a recorded decision in the TODO/decision ledger. |

### Compatibility levels for release notes

Every release notes entry that changes an observable interface states one of the
following compatibility levels:

| Compatibility level | Example | Allowed in |
| :--- | :--- | :--- |
| `compatible` | Bug fix, no interface change. | patch, minor, major |
| `additive` | New optional field, new capability or contract, new documented status value. | minor, major |
| `incompatible-database` | Schema watermark bump or column change after which an older binary cannot read or write in place. Requires the `docs/state-upgrade.md` snapshot/rollback drill. | major; a minor release only with an explicit level in the release notes and a recorded drill |
| `incompatible-approval-digest` | Proposal/confirmation digest shape change that an older release cannot verify. | major; a minor release only with an explicit level in the release notes, pre-upgrade snapshot guidance, and a recorded drill |
| `incompatible-interface` | `rpe.host/v2`, MCP tool removal/rename, removal or flag break of a `stable` CLI command. | major |
| `experimental-change` | Any change to an `experimental` or `legacy` surface. | any release |

**2.4.0 precedent.** The 2.4.0 execution-selection change altered the approval
digest so that 2.3.2 cannot verify new approvals. That is an
`incompatible-approval-digest` change. It was shipped as a minor release under
the older practice and documented in the release notes ("回退到原发行版 v2.3.2
时使用升级前快照"); from 2.6 onward, a change of this class requires a major
version bump or the explicit compatibility level above.

## 2. Frozen expansion (2.5–2.6, Q8)

The following are frozen for 2.5–2.6; only defect and security fixes land:

- **New host adapters.** DSH and Hermes remain reference adapters. New hosts
  embed through the stable `rpe.host/v1` API, MCP, or the `rpe-harness host` CLI;
  no new in-tree adapters are added.
- **New MCP tools.** The MCP stdio server exposes exactly four model-safe tools
  and no privileged action ever enters MCP. The 2.5.0rc1 exception is a
  host-selected, single-turn restricted subset or named read-only JSON preview.
  The unscoped four-tool surface and host approval rules remain frozen.
- **New signing or release mechanisms.** Official assets come from the existing
  tag-triggered Actions workflow with `SHA256SUMS` and OIDC Trusted Publishing
  (see [release-process.md](release-process.md)). No new signing scheme or
  distribution channel is added by this line.
- **New UI surfaces.** The approval inbox CLI/web UI is unchanged; no new web
  UI or front-end is added.
- **xlsx intent regex expansion.** No new xlsx intent patterns are added to the
  catalog. New executable capabilities go only through the adapter boundary:
  the ContractPlugin SDK (`rpe.contract/v1`, entry point group
  `rpe_harness.contracts`) or an explicitly trusted local skill adapter
  (`skills trust`). They are not hard-coded into core, evolution, assets, or
  xlsx regexes.
- **evolution / assets are in maintenance mode.** As of 2.6 (D4 branch A),
  `evolution` and `assets` verbs also run on Windows using handle-level
  no-follow/reparse-point path validation; Windows filesystem and network
  isolation remains `host_acl_only` and same-UID processes are not isolated.
  They receive defect and security fixes only: no new evolution kinds, asset
  formats, or signed-registry features. The capability surface is frozen to the
  deterministic data cleaning/transformation contracts; the capability-
  addressing and MCSI layers remain a research preview.

## 3. Versioned interfaces

### 3.1 Package version (single source of truth)

`pyproject.toml` `[project].version` is the single version source. Every other
literal is a mirror that must equal it:

- `src/rpe_harness/__init__.py` `__version__`
- `integrations/dsh/package.json` `version`
- `integrations/hermes/rpe-harness/plugin.yaml` `version` and description
  (matching the template regenerated by `hermes_session.py`, which writes
  `version: {__version__}`)
- `README.md` and `README.zh-CN.md` release literals: tag `v<version>`, wheel
  filename `rpe_harness-<version>-py3-none-any.whl`, `"version": "<version>"`,
  and the `docs/releases/<version>.md` link
- `docs/releases/<version>.md` exists

`tests/test_surface_compat.py` checks all mirrors (together with the existing
gates in `tests/test_v231_hardening.py` and `tests/test_build_smoke.py`), and
`.github/workflows/release.yml` rejects a tag that does not equal the package,
Python, and DSH versions of the same commit. Semver: **major** = incompatible
change to a stable interface, state/approval digest, or MCP tool set; **minor**
= additive change; **patch** = fix only.

### 3.2 `rpe.host/v1`

`HostAPI.capabilities()` and `rpe-harness host capabilities` return
`schema_version: "rpe.host/v1"` and seven methods: `start`, `show`, `confirm`,
`execute`, `cancel`, `reconcile`, `handoff`. Within v1, fields may be added and
new status values documented, but existing field names, types, and the seven
method semantics are not removed or changed. Trust flags
(`automatic_confirmation: false`, `automatic_execution: false`,
`trusted_confirmation_required: true`) are part of the contract.
`contract_readiness` entries are `ready`, `unavailable`, `unsupported`, or
`schema_pending`; `schema_pending` never counts as ready. Confirmation and
execution stay out of MCP and model output. Host CLI exit codes are fixed at
`0` success, `1` failed/unverified, `2` policy/state/error, `3` `needs_context`
(see [troubleshooting.md](troubleshooting.md)).

### 3.3 MCP tool set

The stdio MCP server (`rpe-harness mcp`, protocol version `2024-11-05`)
exposes exactly these four tools:

- `rpe_capabilities`
- `rpe_start_task`
- `rpe_show_task`
- `rpe_reconcile_task`

Adding, removing, or renaming a tool, or changing a required input field, is an
`incompatible-interface` change (major) and is frozen in 2.6. `confirm`,
`execute`, `cancel`, and `handoff` never appear in MCP. The `isError` convention
in [troubleshooting.md](troubleshooting.md) is part of the contract.

### 3.4 Database state (`user_version`) and approval envelopes

- **State schema watermark.** `PRAGMA user_version` carries
  `STATE_SCHEMA_VERSION` (currently `1`). A database with a higher watermark is
  refused with structured `state_schema_too_new` before any write. Legacy
  databases (`user_version = 0`, created before 2.5) open normally, receive
  additive migrations, and are then stamped. A new schema that blocks older
  binaries is `incompatible-database`.
- **Downgrade / rollback.** Releases older than 2.5 never read `user_version`;
  the watermark cannot retroactively block them. Measured behavior: 2.5 reads a
  2.4.1 database; 2.4.1 can read a 2.5 database's tables, but its positional
  `INSERT INTO rpe_proposal_executions` fails once the table has six columns.
  In-place downgrade is therefore unsupported. Rollback restores the
  pre-upgrade snapshot. Procedure, `doctor`, `snapshot`, and the upgrade/rollback
  drill are in [state-upgrade.md](state-upgrade.md) and covered by
  `tests/test_d4_maintenance.py` and the D7b drill in
  `tests/test_surface_compat.py`.
- **Approval / proposal envelopes.** Proposal documents carry
  `schema_version: "rpe.proposal/v1"`; confirmation receipts carry
  `"rpe.confirmation/v1"`. Plugin contract requests require exact
  `schema_version = 2`. Digest bytes follow the canonical JSON rules locked by
  `tests/test_canonical_vectors.py`; changing them in a way older releases
  cannot verify is `incompatible-approval-digest` (major, or explicit
  compatibility level with snapshot guidance, as in section 1).

### 3.5 Contract versions

- The ContractPlugin SDK is `rpe.contract/v1`; third-party plugins register via
  the `rpe_harness.contracts` entry point group.
- Each contract carries an integer `contract_version` (currently `1` for all
  built-in and plugin contracts, exposed in `contract_metadata`). Changing
  execution fields, option semantics, or the oracle of an existing contract
  requires bumping `contract_version` (or adding a new capability name); a
  request naming a different `contract_version` is rejected. Changing the SDK
  itself incompatibly bumps `rpe.contract/v2`.
- Built-in capabilities and readiness are reported by `capabilities`,
  `host capabilities`, and `rpe_capabilities`; capability names, input formats,
  and option keys are stable within `rpe.host/v1`.

## 4. CLI command surface

The top-level `rpe-harness` commands keep their names in 2.6; none is removed.
The `--help` output groups them explicitly (snapshot:
`tests/fixtures/cli_help_snapshot.txt`). The 20 commands at the 2.6 review
baseline are all still present; `doctor` and `snapshot` were added by D4.

**Stable commands** (`rpe-harness` stable surface; documented JSON and exit
codes are backward compatible within a major release):

| Command | Role |
| :--- | :--- |
| `capabilities` | Unified executable capability directory (`list`/`resolve`/`assess`). |
| `doctor` | Read-only database integrity, watermark, and residual-state check. |
| `host` | Host-neutral task facade CLI (seven methods; see section 3.2). |
| `inbox` | Trusted-human approval CLI / loopback web approval UI. |
| `mcp` | Stdio MCP server (four model-safe tools). |
| `snapshot` | Consistent database snapshot under the write lock. |

**Experimental commands** (may change in a minor release; `-` items marked
legacy are frozen compatibility surface):

| Command | Role |
| :--- | :--- |
| `assets` | Inert capability packages and local registry (maintenance mode). |
| `benchmark` | Internal basic validation benchmark. |
| `context` | Durable source facts and bounded recovery. |
| `events` | Legacy JSON event submission for Hermes runtime runs. |
| `evolution` | Durable feedback and validated upgrade proposals (maintenance mode). |
| `hermes` | Reference Hermes host integration session runner. |
| `intent` | Prepare and inspect immutable task handoffs (research preview). |
| `preview` | Compare contract results in a private temporary directory. |
| `recover` | Legacy interrupted-run recovery entry. |
| `review` | Natural-language task review and confirmed execution session. |
| `route` | Legacy JSON routing preview (use `host`/`capabilities`). |
| `run` | Legacy JSON task run entry (use `host start/confirm/execute`). |
| `runs` | Legacy JSON run inspection and cancellation. |
| `serve` | Legacy loopback JSON HTTP service (see section 5). |
| `skills` | Local snapshots and explicitly trusted adapters (research preview). |
| `source` | Strict source requirements and handoffs. |

Moving a command from `experimental` to `stable` is an `additive` change noted
in the release notes; moving a command out of `stable` is a major change.

## 5. Legacy loopback JSON HTTP service (`serve`)

The `rpe-harness serve` loopback HTTP service and its JSON routes
(`/run`, `/events`, `/route`, `/usage`, `/reload`, `/skills/state`,
`/runs/<id>/cancel`, `/intent/prepare`, `/intent/show`, `/capabilities/resolve`,
`/causal/discover`, `/causal/chain`, and the read-only inspection routes) are
**legacy**:

- Every response carries the header `X-RPE-Surface: legacy`; the startup JSON
  line reports `"surface": "legacy"`; `serve` is in the experimental help group
  and its help text is marked legacy. The service is removed from first-level
  navigation; new integrations use `HostAPI`, MCP, or `rpe-harness host`.
- The service is read-only by default. Write endpoints are disabled and return
  `403` unless the server is explicitly started with `--enable-write`,
  `--workspace <dir>`, and a bearer token (TTY prompt or `0600`
  `--write-token-file`). This is checked by `tests/test_d2_serve_write.py`
  and `tests/test_surface_compat.py`.
- No new routes are added. The legacy `/route` and `/skills` endpoints stay for
  compatibility; the current catalog entry points are `capabilities` /
  `rpe_capabilities`.

## 6. Change checklist

1. Classify the change in the release notes by compatibility level.
2. Update the single version source and every mirror (section 3.1); keep the
   help snapshot updated if the command surface changes.
3. For `incompatible-database` or state changes: run `doctor` and `snapshot`,
   write the upgrade/rollback drill record, and follow
   [state-upgrade.md](state-upgrade.md).
4. Run the full test suite, the D7a import-direction gate
   (`scripts/check_import_direction.py`), and the release traceability checks
   in [release-process.md](release-process.md).
