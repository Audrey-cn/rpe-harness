# Changelog

This is an index of release notes and historical records. Release tags and
the `docs/releases/` pages are the short form; detailed acceptance records
remain under `reports/` and are never rewritten in place (see
[reports/EVIDENCE_POLICY.md](reports/EVIDENCE_POLICY.md)).

## Unreleased (2.5 / 2.6 development)

- The main branch is developing the 2.5/2.6 workstreams (trust-boundary
  fail-closed, first-success path, reliability/upgrade operations, CI and
  release supply chain, contract SDK, product-surface convergence, evidence
  and documentation set). No 2.5 release has been cut yet.
- Progress, scope and acceptance evidence: [direction-review TODO ledger](reports/direction-review-2026-12-16/TODO.md).
- Recent unreleased changes include Python `>=3.11` (CI matrix 3.11–3.14),
  hardened CI/release workflows with SHA256SUMS and OIDC trusted publishing
  readiness, and fail-closed Windows evolution/assets.
- Historical reports were archived out of the main tree to the local orphan
  branch `archive/reports-2026-12` (D6b-05); see
  [reports/ARCHIVE_INDEX.md](reports/ARCHIVE_INDEX.md). Active evidence links
  and the append-only 2.4.1 evidence package remain in the main tree.

## Released versions

| Version | Date | Notes |
| :--- | :--- | :--- |
| [2.4.1](docs/releases/2.4.1.md) | 2026-12-12 | [中文](docs/releases/2.4.1.zh-CN.md) · [tag](https://github.com/Audrey-cn/rpe-harness/releases/tag/v2.4.1). Fixes a POSIX read-only check that could release SQLite locks; no new runtime dependencies. Evidence: [reports/release-2.4.1](reports/release-2.4.1/CORRECTION.md). |
| 2.4.0 | 2026-12-12 | [Release check failed](docs/releases/2.4.0.md) (withdrawn; tag kept for traceability, no Release assets). |
| 2.3.2 | 2026-11-27 | [Historical long-horizon benchmark](reports/v2.3.2/long-horizon-benchmark/README.md) · [correction](reports/v2.3.2/long-horizon-benchmark/correction.json) (historical scoring; no bytes rewritten). |
| 2.3.1 | — | Hardening round; historical records archived (see [reports/ARCHIVE_INDEX.md](reports/ARCHIVE_INDEX.md)). |
| 2.1.0 | — | [120/120 fault-injection soak receipt](reports/v2.1.0/soak/README.md). |
| 1.13.0 | — | [Release notes](docs/releases/1.13.0.md) |
| 1.12.0 | — | [Release notes](docs/releases/1.12.0.md) |
| 1.11.0 | — | [Release notes](docs/releases/1.11.0.md) |
| 1.0.0 | — | [Release notes](docs/releases/1.0.0.md) |

Additional history for versions between these entries is preserved by Git
tags (`git tag --sort=v:refname`) and the per-version directories under
`reports/`. Historical Chinese-only release notes are marked `[ZH]`.

## Notes on historical benchmarks

- The C3 small-file comparison (`v1.18.0`–`v1.19.0`, 2026-11-27) is a
  historical record; default reductions reported in README cover the two
  positive tasks only, while the two negative probes are listed separately.
  See [correction.json](reports/v1.18.0/c3-multimodel-comparison/correction.json).
- The `v2.3.2` ten-step benchmark uses historical scoring rules predating
  `independent-seed/v2`; see its
  [correction.json](reports/v2.3.2/long-horizon-benchmark/correction.json).
