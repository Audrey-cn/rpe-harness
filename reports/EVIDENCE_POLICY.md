# Evidence policy (append-only)

Historical benchmark records, release evidence, manifests and checksum lists
under `reports/` are **immutable records**. Never edit, rewrite or delete them
in place, and never change a historical number or its recorded hash to make a
new check pass.

## Rules

1. **Old bytes stay old.**
   - Historical JSON records (`reports/v1.18.0/`, `reports/v2.3.2/`,
     `reports/release-*`), old manifests and old checksum lists keep their
     exact bytes.
   - Provenance is checked against the baseline commit (`a468b7c49` for the
     2.4.1 release evidence): every pre-existing file has the same git blob
     hash as the baseline, except a tooling-only correction that is recorded
     explicitly in a new correction note (see
     `reports/release-2.4.1/CORRECTION.md`).
2. **Corrections are new files.**
   - Do not modify a historical record to fix a misleading field or claim.
     Add a new file next to it with a `correction` object explaining the
     target, its SHA-256, the field/claim being corrected, and the corrected
     values. Examples:
     `reports/v1.18.0/c3-multimodel-comparison/correction.json` and
     `reports/v2.3.2/long-horizon-benchmark/correction.json`.
   - A new manifest (`evidence.controlled.sha256`) supersedes an old manifest
     for clean-checkout checks; the old manifest is kept byte-identical.
3. **Controlled vs local-only artifacts.**
   - A controlled manifest lists only files tracked by Git under that evidence
     directory. It must verify in a clean checkout or `git archive`.
   - Ignored local artifacts (for example full regression logs under
     `reports/release-2.4.1/full*.log`) are listed separately in
     `evidence.local-logs.json` with size, expected SHA-256 and a local
     retention note. Their absence in a clean checkout is reported as
     optional and is never a required-check failure; if present they must
     match the recorded size and hash.
4. **Minimal replay inputs are versioned.**
   - Inputs needed to import and run a replay driver (`--help`, protocol
     checks, offline replay) are committed alongside the evidence, not left in
     ignored working directories. Frozen inputs are byte-identical to the
     hashes recorded in the replay results.
5. **Rebuild responsibility belongs to the release owner.**
   - Rebuilding the candidate wheel/sdist from the recorded commit, fetching
     the published GitHub Release assets and re-running
     `reports/release-2.4.1/published/verify_public.py` is a release-owner
     responsibility. It needs network assets, a rebuilt candidate tree and
     release metadata that are not present in a clean checkout, so it is not
     part of the clean-checkout gate. Its outputs (`published/SHA256SUMS`,
     `published/verified.json`) are recorded as new evidence.
6. **What a clean checkout must pass.**
   - The controlled manifest verifies (`shasum -a 256 -c
     evidence.controlled.sha256` or `verify_controlled.py`).
   - The replay driver `--help` runs from the archived evidence directory.
   - Optional local logs may be missing and are reported, not failed.
   - `verify_public.py` is a release-owner check, not a clean-checkout
     requirement; it is documented in `reports/release-2.4.1/CORRECTION.md`.
7. **Archived historical evidence (D6b-05, 2026-12-16).**
   - Historical reports not referenced by active docs, tests or scripts were
     moved out of the main tree to the local orphan branch
     `archive/reports-2026-12`. Its `reports/` tree is byte-identical to the
     pre-migration snapshot; no Git history was rewritten. Paths and SHA-256
     digests are indexed in [ARCHIVE_INDEX.md](ARCHIVE_INDEX.md).
   - Files kept in the main tree keep their exact bytes and active links from
     README, docs, tests and scripts resolve locally. Relative links inside
     kept historical report bodies to migrated evidence resolve on the archive
     branch; historical plans under `docs/superpowers/` are preserved as-is
     and may name archived paths.
   - New evidence added to `reports/` must respect the repository budget:
     fewer than 200 tracked files under `reports/`, no tracked `.whl` or
     `.xml`, no tracked `.log` outside the fixed release evidence packages,
     and no tracked file over 500 KB. `tests/test_reports_archive.py` enforces
     these limits and checks that the archive index still matches the archive
     branch when it is available locally.

## Existing correction records

| Record | Contents |
| :--- | :--- |
| [reports/v1.18.0/c3-multimodel-comparison/correction.json](v1.18.0/c3-multimodel-comparison/correction.json) | Splits the C3 comparison into 2 positive tasks and 2 negative probes; positive-task reductions are the default metric; documents 0-token/0-model-call RPE probes, Codex CLI/Gemini metering, historical-v1.18.0 limitations. |
| [reports/v2.3.2/long-horizon-benchmark/correction.json](v2.3.2/long-horizon-benchmark/correction.json) | Marks the records as historical scoring (pre `independent-seed/v2`), explains the misleading `wall_time_speedup_x` ratio and missing response-model/scoring metadata. |
| [reports/release-2.4.1/CORRECTION.md](release-2.4.1/CORRECTION.md) | 2.4.1 evidence package: controlled manifest, optional local logs, replay inputs, prospective 0/20 status, replay tooling path correction. |
| [reports/uaek-joint-acceptance/prospective-engineering-20/status.json](uaek-joint-acceptance/prospective-engineering-20/status.json) | Tracks the 20 natural-work-order prospective registry at 0/20. |
