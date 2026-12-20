# Contributing to RPE-Harness

Thank you for considering a contribution. This repository is the **local
verifiable execution and approval kernel** for deterministic data cleaning and
transformation (CSV / JSON / env / SQLite). Contributions are welcome for
code, tests, documentation, ContractPlugins, and host adapters.

## Licensing

Submit new original contributions under [MITNC-1.0](LICENSE) where it applies.
For separately licensed files, keep the existing terms and attribution.
Identify any third-party material and its license in your PR.
See [license scope and third-party notices](THIRD_PARTY_NOTICES.md).

## Ground rules

- Keep changes small and focused; one topic per commit
  (`feat|fix|docs|test|ci|chore(<scope>): ...`).
- Preserve the security model: `confirm` / `execute` / `cancel` / `handoff`
  never enter MCP or model tools; `TrustedHostAction` is constructed only by a
  trusted host; failures fail closed; unknown states are never success.
- Do not rewrite history, force-push shared branches, or edit historical
  evidence bytes (see [Evidence and reports](#evidence-and-reports)).
- Do not commit secrets, credentials, local home paths (`/Users/...`), or
  generated caches. Use temporary directories in tests.
- Never add a new runtime dependency without prior discussion. Runtime
  dependencies are `openpyxl` and `cloudpickle`; test and lint tools live in
  the optional `.[dev]` extra (`pytest`, `pytest-asyncio`,
  `pytest-timeout`, `PyYAML`, `ruff`); build tools live in `.[release]`.

## New machine setup

Requirements:

- **Python >= 3.11** (CI tests 3.11, 3.12, 3.13 and 3.14).
- **Node.js >= 20** only for the DSH reference adapter's end-to-end tests.
- **Linux:** `bubblewrap` (`bwrap`) for sandbox verification tests. CI runs
  `sudo apt-get install -y bubblewrap`; tests that need it skip with a reason
  when unavailable.
- Optional Hermes-native tests skip with a reason when a Hermes checkout is
  not present; this is expected on a plain machine.

From a clean clone:

```sh
python -m venv .venv
# macOS/Linux: source .venv/bin/activate
# Windows:      .venv\Scripts\activate
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

The runtime wheel needs only the two declared dependencies (`openpyxl`,
`cloudpickle`); the `.[dev]` extra adds test and lint tools, and
`.[release]` adds build/twine tools. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)
and [SECURITY.md](SECURITY.md).

## First PR

After [setup](#new-machine-setup), try the CSV preview without a model, API key, Node.js or a running agent. From the repository root:

```sh
python -m pytest -q tests/test_csv_order_preview.py
```

Compare two orders of operations on the same file. With `keep=first`, an earlier receipt that misses the filter can still suppress a later one. Filtering first can change which receipt survives. [The three-row example in #10](https://github.com/Audrey-cn/rpe-harness/issues/10) adds a second wrinkle: commas inside the key fields.

1. Pick an [open starter task](https://github.com/Audrey-cn/rpe-harness/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22good%20first%20issue%22) and check for a PR in progress. English and Chinese are both welcome.
2. Use a synthetic file in a temporary directory. Predict the exact rows **in order** for each branch before checking the output. A matching count alone can hide a different record.
3. In your PR, name the mistake the test would catch, include the command and state what you checked about the input file. Keep customer data, host approvals and historical evidence out of the example.

For a wrong result, [file a bug](https://github.com/Audrey-cn/rpe-harness/issues/new?template=bug_report.yml) with a minimal synthetic input. The focused test above is a starting point. Run the checks relevant to your final diff below.

## Running checks locally

```sh
# Full test suite (same entry point as Linux CI; allow several minutes)
pytest -p no:cacheprovider -q tests

# Fast subset for docs and evidence changes
pytest -p no:cacheprovider -q tests/test_docs_consistency.py tests/test_readme_examples.py tests/test_evidence_append_only.py tests/test_reports_archive.py

# Lint (CI runs this over all source, test and tool directories)
ruff check src tests scripts integrations examples

# DSH adapter end-to-end tests (needs Node.js >= 20 and an installed rpe-harness)
RPE_TEST_PYTHON=python node --test integrations/dsh/test.mjs

# Release build smoke (optional, needs .[release])
python -m build
twine check --strict dist/*.whl dist/*.tar.gz
python scripts/build_smoke.py --dist dist

# Evidence package check (controlled files must pass; local logs are optional)
python reports/release-2.4.1/verify_controlled.py
```

`pytest` is configured with a 120 s timeout and `filterwarnings = error`;
skips must carry a reason. CI runs the full suite on Linux 3.11–3.14, a core
suite on macOS and Windows, the DSH Node.js tests, Ruff, and a build smoke job.
Good first checks for a fresh machine are the fast subset, then the full suite.

## Contribution checklists

### Code and tests

- Add or update a test that fails before the fix and passes after it.
- Keep platform-specific behavior portable; do not hardcode maintainer paths;
  guard OS-only tests with a stable skip reason.
- Use existing helpers and schemas instead of new parallel implementations.
- Keep the public contract (`rpe.host/v1`, `capabilities.contract_readiness`,
  MCP model-safe tool set) stable; compatibility changes need explicit notes.

### ContractPlugin

- Implement `ContractPlugin` through `rpe_harness.contract_sdk` and declare
  `capability`, `executor_id`, `input_formats`, `validate_options`, `execute`
  and `verify`; publish via the `rpe_harness.contracts` entry-point group.
- The verifier must be independent of the executor's claim; reject invalid
  options and inputs instead of silently coercing them.
- Add tests covering success, rejection/fail-closed behavior, and the oracle.

### Host adapter / integration

- Expose only the four model-safe tools (`rpe_capabilities`,
  `rpe_start_task`, `rpe_show_task`, `rpe_reconcile_task`) to models.
- Keep `confirmTask` / `executeTask` / `cancelTask` / `reconcileTask` /
  `handoffTask` host-only and require a real approval callback; never pass
  `--trusted-action` without one.
- Re-authorize after cross-host handoff; keep model arguments from overriding
  host identity.
- Add end-to-end tests (`integrations/dsh/test.mjs` for DSH; Hermes tests
  skip cleanly without a local Hermes environment).

### Documentation and bilingual pairing

- `README.md` is English and `README.zh-CN.md` is Chinese; keep Honest Limits
  terms, badges, links and code blocks consistent in both. Table-of-contents
  anchors must resolve.
- The English minimal doc set is `README.md`, `docs/releases/2.4.1.md`,
  `docs/host-selected-delivery.md`, `docs/capability-addressing.md`,
  `integrations/hermes/README.md` and `integrations/dsh/README.md`. Their
  Chinese counterparts use the `.zh-CN.md` suffix. Other Chinese-only docs are
  marked `[ZH]` and should remain labelled until translated.
- Do not translate historical reports wholesale.

### Evidence and reports

- Follow [reports/EVIDENCE_POLICY.md](reports/EVIDENCE_POLICY.md): historical
  records are append-only. Never edit an old JSON record, old manifest or old
  checksum list to make a check pass.
- To correct a historical claim or field, add a new file with a `correction`
  explanation and keep the original bytes intact.
- New controlled evidence files must be added to the relevant controlled
  manifest (`reports/release-2.4.1/evidence.controlled.sha256` for that
  package). Ignored local-only artifacts belong in the separate local-log
  record (`evidence.local-logs.json`), never in the controlled manifest.
- Do not rerun model benchmarks as part of a docs change. If a benchmark is
  rerun later, record prompts, raw responses, response-model identity and
  scoring version under a new file.
- Historical reports not referenced by active docs, tests or scripts were
  archived on 2026-12-16 to the local orphan branch `archive/reports-2026-12`
  (D6b-05); paths, SHA-256 digests and restore commands are in
  [reports/ARCHIVE_INDEX.md](reports/ARCHIVE_INDEX.md). Keep the main
  `reports/` tree within the budget enforced by
  `tests/test_reports_archive.py`: fewer than 200 tracked files, no `.whl` or
  `.xml`, no file over 500 KB, and no `.log` outside the fixed release
  evidence packages (`reports/release-2.4.1/` and `reports/release-2.4.0/`).
  `.gitignore` blocks wheels, logs, XML and the five known large JSON records
  from returning; archive unreferenced history instead of deleting or
  rewriting it.

## Pull requests

- Use [.github/PULL_REQUEST_TEMPLATE.md](.github/PULL_REQUEST_TEMPLATE.md).
- List the commands you ran and their results; mark anything not verified
  (for example Linux/Windows hardware or real releases) honestly.
- Report security vulnerabilities privately as described in
  [SECURITY.md](SECURITY.md), not in a public issue.
- Release notes and release history live in [CHANGELOG.md](CHANGELOG.md) and
  `docs/releases/`.
