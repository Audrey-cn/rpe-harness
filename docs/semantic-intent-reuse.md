# Reuse an exact semantic request

`skills resolve` can reuse a previously validated intent when the caller explicitly supplies a private cache directory:

```sh
rpe-harness skills resolve \
  --db /absolute/work/skills.sqlite \
  --owned-root /absolute/work/owned \
  --query 'List every worksheet in the attached schedule.xlsx.' \
  --claude /absolute/path/to/claude \
  --model explicit-model-id \
  --intent-cache /absolute/work/semantic-intents
```

The cache directory is created with mode `0700` if its parent exists. An existing directory must belong to the current user and have no group/other permissions. Symbolic links in its path are rejected. Individual entries are bounded to 4 KiB and written privately by atomic replacement. The permission behavior is validated on POSIX; Windows ACL behavior is not qualified.

Without `--intent-cache`, interpretation and output are unchanged. A miss still uses the explicitly requested Claude Code route. A hit skips that planning call and reuses only the validated `{source, status, mode}` interpretation. The catalog is queried again; source changes, corrupt adapters, current trust and cold-skill exclusion still apply. The cache never contains an execution approval, candidate, binding or artifact result.

The cache key binds the exact request, requested model and Claude executable string, provider-route digest, interpretation rules and implementation revision, adapter revisions, catalog snapshot/source state, and query options. Entries expire after 24 hours. A change to those conditions causes a miss. With the text-only interface the source identity comes from the adapter. When the Host supplies a local workbook using `--attachment PATH`, the key additionally binds the digest of the validated file bytes. Replacing the workbook with different bytes causes a miss. Restoring the same bytes can reuse that workbook's own interpretation. The provider receives the original request and a source-availability fact. The file content, bound path and digest stay local unless the user already included them in the request. Execution still requires Host validation and approval.

Cache files retain only the three-field intent, creation time, schema, request-condition digest and checksum. They do not retain the request text, provider credentials, raw model reply, old usage or old session ID. This is a trusted local cache: the private-directory owner can modify it, just as they can modify their local catalog. The checksum detects damaged/mismatched records; it is not a signature against the same local owner.

With caching enabled, the response adds `intent_cache`:

- `status: "miss"`: `reason` describes missing/expired/invalid/unreadable entries; `stored` says whether this successful interpretation was written. A cache write or cleanup failure does not discard the real planner receipt.
- `status: "hit"`: `planner_usage.status` is `not_invoked`, with `usage: null` and `session_id: null`. No old usage is recycled as a current observation. This is an explicit skipped call rather than a missing model receipt.

Malformed/oversized, shared, wrong-key, expired or invalid-intent entry files are never reused. The already-explicit planning operation can regenerate them. A shared or linked cache directory is rejected before planning. Invalid planner replies are not cached.

Usage benefits depend on exact requests repeating under the same conditions. Fresh paraphrases require new planning. Actual Token totals and reduction ratios come from model receipts, with all attempts retained. This feature does not establish improved offline generalization or end-to-end business reliability.

## Concurrent misses

On POSIX, simultaneous misses for the same cache key use a private per-key `flock`. The leader rechecks the cache after acquiring the lock, plans only if it is still a miss, and publishes a validated intent before releasing the lock. Followers then report a hit with `planner_usage.status="not_invoked"`, null usage/session ID, and `intent_cache.waited` when they actually waited. Different keys have independent locks. Every result still re-queries current catalog trust and requires separate Host authorization.

Lock files are private regular files; links, FIFOs, shared permissions and multiple hard links are refused. They are not unlinked on release: closing only the caller's descriptor avoids replacing another process's held lock. A crashed process releases its OS lock. The wait/revalidation deadline is 185 seconds; expiration does not start a model call. Source conditions changed while waiting require a newly bound key within the same deadline. Continual source churn is refused after eight checks.

The POSIX backend is imported only for an actual cache miss. Default planning without `--intent-cache` is unchanged, and a platform without `flock` gets an explicit cache-miss error rather than an import failure for the module. Windows ACLs and lock coordination are not qualified.

A failed leader stores no intent. A waiting caller may then make its own single planning attempt; it never inherits the failed leader's usage. If publication fails, later calls may also need to plan. An unsafe/uncreatable lock refuses before planning; a pre-existing valid lock can still coordinate in a read-only cache directory, where post-planning cache-write failure preserves the current receipt. Lock cleanup errors after observed transport failures also retain that receipt.

## Host-verified availability

Pass `--attachment PATH` for a workbook the Host has associated with the current task. Each lookup reads a bounded regular file, admits it using the XLSX inspection checks and verifies the byte digest again after planning or waiting for another caller. A removed or invalidated file produces no suggestion. If it changes into another valid workbook while waiting, resolve again for that workbook. Usage from an already completed model turn remains on the receipt.

When only a filename is known, pass `--attachment-status name-only` to request clarification. Pass `--attachment-status missing` for confirmed absence. Both checks finish locally with empty candidates and `planner_usage.status=not_invoked`. Supply at most one of these source options. Omitting both uses the existing text-only discovery path.

The offline regression tests cover repeated requests, concurrent misses, and file replacement. [Cache and planner regression tests](../tests/test_semantic_reuse.py) · [Concurrent miss tests](../tests/test_semantic_singleflight.py)
