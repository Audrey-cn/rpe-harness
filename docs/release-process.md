# Release process and artifact traceability (2.6)

This document defines how RPE-Harness releases are built, recorded, and
verified. It is paired with [compatibility.md](compatibility.md).

## 1. Single version source and release tag

- The single version source is `pyproject.toml` `[project].version`.
- The mirrors checked by tests and by the release workflow are:
  `src/rpe_harness/__init__.py` `__version__`,
  `integrations/dsh/package.json` `version`,
  `integrations/hermes/rpe-harness/plugin.yaml` `version`,
  README release literals (`README.md`, `README.zh-CN.md`), and the existing
  `docs/releases/<version>.md` release notes.
- `tests/test_surface_compat.py` enforces all mirrors together with the
  existing `tests/test_v231_hardening.py`, `tests/test_v232_hardening.py`, and
  `tests/test_build_smoke.py` checks.
- A release is created by pushing an annotated/signed tag `v<version>` whose
  target commit has the same version. `.github/workflows/release.yml` runs on
  `push: tags: v*` (GitHub ref filter `refs/tags/v*`), calls the reusable same-commit CI
  (`uses: ./.github/workflows/ci.yml`), verifies that `HEAD` equals the tag
  target, and rejects any tag whose name differs from
  `v{version}`.

## Publishing controls

The saved-inventory integration has retired. The only manual input is
`package_index`. Legacy inventory requests block the build if forwarded.
The normal path requires successful same-commit CI and a skipped legacy
guard. A read-only PR rehearsal checks that an intentionally skipped guard
does not suppress an eligible destination. Each destination still requires
a successful build and checks cancellation.

Tag pushes create a **draft** GitHub release only. An rc tag is marked as a prerelease.
Before publication verify the draft hashes against the same-commit build and run
the exact wheel on all three platforms with 2.4.2 and RC1 ledgers. Check the
migration warning and rollback instructions. Obtain publication approval separately.
Manual runs default to build-only. Index jobs require an explicit manual run
on a matching version tag with package_index set to testpypi or pypi. The
production choice also requires the TestPyPI job to succeed first. Do not
select either destination without separate authorization.

## 2. Official release assets

The official release assets are the ones attached to the GitHub Release by the
tag-triggered Actions workflow, never local build output:

| Asset | Producer |
| :--- | :--- |
| `rpe_harness-<version>-py3-none-any.whl` | `release.yml` `build` job (`python -m build` after same-commit CI) |
| `rpe_harness-<version>.tar.gz` | same `build` job |
| `SHA256SUMS` | same `build` job: `(cd dist && sha256sum *.whl *.tar.gz > SHA256SUMS)` |

The workflow verifies before attaching or publishing:

- `twine check --strict dist/*.whl dist/*.tar.gz`
- `python scripts/build_smoke.py --dist dist` in clean venvs
- `sha256sum --check --strict SHA256SUMS` in the `release` job and again in the
  TestPyPI and PyPI publish jobs before upload

`SHA256SUMS` uses the standard `sha256sum --check` format: one line per file,
`<64 lowercase hex sha256><two spaces><filename>` (for example
`<sha256>  rpe_harness-2.4.1-py3-none-any.whl`), with filenames relative to
the directory holding `SHA256SUMS`.

PyPI/TestPyPI publication uses OIDC Trusted Publishing with attested uploads
(`attestations: true`) and no long-lived tokens; the publish jobs fail closed
until the repository environments and trusted publishers are configured. A
release is not published to PyPI/TestPyPI without explicit user confirmation
(Q2).

## 3. `dist/` and build output policy

- `dist/` is a local build directory listed in `.gitignore`; it is never tracked
  (never tracked means absent from the version-controlled tree) and never the
  source of truth for a release.
- Verified 2026-12-16 on the 2.6 baseline: `git ls-files dist` is empty and a
  clean checkout has no `dist/` directory. Tests assert that `.gitignore`
  contains `dist/` and that no file under `dist/` is tracked.
- Stale local `dist/` directories may be deleted and regenerated at any time;
  nobody should install or certify an artifact from a working tree `dist/`
  without verifying the release `SHA256SUMS`.
- Historical wheel files from old reports were tracked under
  `reports/v1.*/artifacts/` and `reports/v1.*/release/` (15 `.whl` files).
  They were moved on 2026-12-16 to the local orphan archive branch
  `archive/reports-2026-12` (D6b-05, Q6; see `reports/ARCHIVE_INDEX.md`).
  No wheel is tracked under `reports/` in the main tree anymore, and
  `.gitignore` blocks `reports/**/*.whl` from returning. Cleanup target: no
  tracked wheel outside release assets or an accepted evidence archive.

## 4. Historical release record

Releases are append-only: existing tags, assets, and checksums are never
overwritten or moved. Corrections ship as a new version.

- **v2.4.1** (2026-12-12): commit
  [`db60cffb6fbe48f69d8e85e884440083eb441914`](https://github.com/Audrey-cn/rpe-harness/commit/db60cffb6fbe48f69d8e85e884440083eb441914),
  release run
  [48960897713](https://github.com/Audrey-cn/rpe-harness/actions/runs/48960897713),
  wheel, sdist, and `SHA256SUMS` attached to the GitHub Release
  `v2.4.1`. The record is in [releases/2.4.1.md](releases/2.4.1.md).
- **v2.4.0**: the Linux release check failed (two execution-selection tests);
  the tag is kept for traceability with no GitHub Release assets, see
  [releases/2.4.0.md](releases/2.4.0.md).

## 5. Verifying a downloaded release

```sh
gh release download v2.4.1 -p 'SHA256SUMS' -p '*.whl' -p '*.tar.gz'
sha256sum --check --strict SHA256SUMS
python -m pip install rpe_harness-2.4.1-py3-none-any.whl
rpe-harness --version   # prints 2.4.1
```

On macOS use `shasum -a 256 --check --strict SHA256SUMS` with the same file
format. The installed version must equal the tag and the wheel filename.

## 6. Release checklist

1. All version mirrors from section 1 are equal and
   `docs/releases/<version>.md` exists with the commit, release run, and
   `SHA256SUMS` link.
2. Release notes state the compatibility level(s) from
   [compatibility.md](compatibility.md); any `incompatible-database` or
   `incompatible-approval-digest` change includes the snapshot/rollback drill
   record per [state-upgrade.md](state-upgrade.md).
3. Full CI is green on the tagged commit (the workflow calls the same-commit
   reusable CI; tests cover CLI help snapshot, version consistency, compatibility
   policy, and the D7a import-direction gate).
4. The build job produces wheel, sdist, and `SHA256SUMS`; `twine check`,
   build smoke, and `sha256sum --check --strict SHA256SUMS` pass before the
   Release job and before either PyPI publish job.
5. Do not use historical inventory receipts as current release approval,
   see [release-inventory-check.md](release-inventory-check.md).

`tests/test_surface_compat.py` checks that this document, the release workflow
(`.github/workflows/release.yml`), `.gitignore`, and the `dist/` tracking state
stay consistent with each other.
