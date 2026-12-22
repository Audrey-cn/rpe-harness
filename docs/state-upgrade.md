# State database upgrade operations (2.5)

**Host operators on 2.4.x or 2.5.0rc1** should follow the
[offline copy procedure](#offline-host-generation-drill-for-250) below.
For managed Oria installations use the host component manager.

The shared state database carries a schema watermark (`PRAGMA user_version`).
Every writable store refuses a database stamped by a newer release, so an
accidental downgrade cannot write a newer schema with older code. Maintenance
commands inspect and snapshot the database without migrating it.

## Watermark rules

- A new database is stamped with the current watermark (`user_version = 1`)
  when the first store initializes it.
- A legacy database (`user_version = 0`, created by releases before 2.5) opens
  normally: stores run their additive migrations (new columns on
  `rpe_proposal_executions`, backfills) and then stamp the current watermark.
- `doctor` reports legacy databases and never migrates them; `snapshot` copies
  them verbatim with the original watermark.
- A database stamped by a newer release (`user_version > 1`) is refused with a
  structured error before any write:

  ```json
  {"status": "error", "error_code": "state_schema_too_new",
   "user_version": 2, "supported_version": 1}
  ```

- Releases older than 2.5 never read `user_version` at all. Setting the
  watermark cannot retroactively block an old binary. Protection against
  in-place downgrade relies on the pre-upgrade snapshot, the release notes and
  operational constraints, not on the old binary actively rejecting the file.

## `rpe-harness doctor --db <path>`

Read-only. Never creates or modifies any file. Reports:

- `user_version`, `legacy` and `integrity` (`PRAGMA integrity_check`);
- residual lease files under `.<db>.leases`, `.<db>.execution-leases`,
  `.<db>.operations`, `.<db>.recovery` with state `active` / `stale` / `unsafe`;
- residual staging files (`.rpe-*` files, `rpe-review-*` directories);
- SQLite sidecar files (`-wal`, `-shm`, `-journal`);
- pending execution claims (`result IS NULL`, up to 100).

Exit codes: `0` healthy or legacy, `1` corrupt / future schema / unavailable,
`2` database missing.

## `rpe-harness snapshot --db <path> --out <path>`

- Holds the database write lock (`BEGIN IMMEDIATE`) for the whole copy, so a
  concurrent writer either finishes first or waits.
- Runs `PRAGMA integrity_check` under the lock, then copies with the SQLite
  Backup API (via a separate read-only connection).
- Verifies the copy's watermark and integrity, writes it `0600`, and reports
  the SHA-256 and size of the resulting file.
- Refuses to overwrite an existing `--out` file (`output_exists`).
- A legacy database is copied with `user_version = 0`; a future schema is
  refused (`state_schema_too_new`).

## Upgrade procedure for standalone stores only

1. Stop all writers against the database.
2. `rpe-harness snapshot --db <path> --out <path>.pre-upgrade.sqlite`
3. `rpe-harness doctor --db <path>`; fix residuals if any before upgrading.
4. Start the new release once; the additive migrations run on first open.
5. `rpe-harness doctor --db <path>`; confirm `user_version = 1` and
   `integrity = ok`.

## Rollback for standalone stores only

1. Stop the new release.
2. Restore `<path>` from `<path>.pre-upgrade.sqlite` (the old binary's own
   schema, watermark `0`, additive columns not present).
3. Re-run the old release and `doctor`; the migration will run again on the
   next 2.5 open.

## Old-binary compatibility (measured)

- 2.5 reads databases created by 2.4.1 without issue (watermark 0 → additive
  migration on first open).
- 2.4.1 can read a 2.5 database's tables, but its positional
  `INSERT INTO rpe_proposal_executions VALUES (?,?,?)` fails once the table has
  six columns. Do not run an old binary against an upgraded database in place;
  restore the pre-upgrade snapshot instead.

## Execution claims (C-23)

`rpe_proposal_executions` gained `claimant` (host `hostname:pid:uuid`), `lease`
(`active` while a live owner holds the OS lease file under
`.<db>.execution-leases/<confirmation_id>`, `completed` for terminal receipts,
`abandoned` for converged crashed claims) and `admitted_at`. A claim whose
owner exited is converged once to `interrupted` / `abandoned` by `reconcile`,
`cancel` or the next `execute`; it is never replayed into a second
publication. See `docs/review-skill-context.md` for the review flow itself.

<a id="offline-host-generation-drill-for-250rc1"></a>

## Offline Host generation drill for 2.5.0

Use the active database as `host.sqlite`. For RC1 this means the current
2.5 ledger, even if a 2.4.2 database is still available. Check the recorded
operation IDs before switching. Keep a branch of history created after a
rollback separate. Resolve diverging histories explicitly before proceeding.

Stop writers, finish or cancel pending work and check for live workers first. Use
the new interpreter for the following commands. Keep the old interpreter
and its ledger at the original absolute location. Use a private destination.

```sh
rpe-harness doctor --db host.sqlite
rpe-harness snapshot --db host.sqlite --out before.sqlite
rpe-harness snapshot --db before.sqlite --out next.sqlite --upgrade-copy
rpe-harness doctor --db next.sqlite
```

Verify snapshot SHA-256, integrity, foreign keys and receipt counts. Require the
current six-column execution layout, then run a separate synthetic delivery.
Only activate the candidate with its own copy. Pending claims block conversion.
A changed path or catalog invalidates prior approval. Re-submit for review.
For rollback stop writers, retain the new generation and reconcile its outputs,
then select the old interpreter and original database together. Never combine
WAL files from different generations. A database rollback does not undo files.
