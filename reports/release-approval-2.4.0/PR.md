## RPE-Harness 2.4.0 release review

This draft proposes host-selected file delivery for explicit CSV deduplication and JSON formatting requests. The host pins the original attachment, presents a preview, and checks the final artifact against the original request. Confirmation and execution remain separate. The change also handles concurrent SQLite initialization before dispatch and hardens review bindings and Hermes shutdown.

[Release notes and rollback procedure](https://github.com/Audrey-cn/rpe-harness/blob/93043305d16912a94bc21dc5a338700cbce7c697/docs/releases/2.4.0.md)

### Evidence from the candidate tree

- macOS full suite with installed Hermes checks enabled passed 3,483 tests. The Linux-only bubblewrap test was skipped. The local release selection passed 727 tests with the same skip.
- Installed wheel smoke tests passed on Python 3.11, 3.12 and 3.14. Node DSH and strict distribution checks passed.
- The baseline and proposed CLI each delivered 72/72 tasks across six repository-derived inputs and four load profiles. All three fault injections were contained and the 15 unaffected tasks succeeded. Approvals were simulated. Median batch duration was 2.4% to 15.3% higher than a baseline supplied with correct drafts.
- The release review tree reproduces the tested wheel and sdist byte for byte. A final build should be verified against the intended source and its own published checksums.

### Compatibility and release scope

The Host schema stays at `rpe.host/v1`. Runtime dependencies are unchanged. Both tested 2.3.2 revisions can be upgraded. The public v2.3.2 wheel cannot verify newer approval summaries when reading back the three new proposals tested. Preserve the upgraded database and artifacts. Roll back to the public release using a separate pre-upgrade snapshot only. That snapshot does not contain tasks created after the upgrade.

Please review cross-platform checks and this rollback constraint before release. No release tag or publication is requested by this draft.
