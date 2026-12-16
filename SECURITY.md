# Security Policy

## Reporting a vulnerability

Please report security vulnerabilities **privately** using GitHub's private
vulnerability reporting for this repository:

<https://github.com/Audrey-cn/rpe-harness/security/advisories/new>

Do not open a public issue, discussion, or pull request for a vulnerability.

Include, when possible:

- affected version, tag or commit (and platform/Python version);
- a minimal reproduction or proof of concept;
- expected versus observed behavior and security impact;
- logs or receipts with secrets and personal data removed.

Reports are reviewed on a best-effort basis by the maintainer. This is a
single-maintainer project without a paid response SLA; coordinated disclosure
is appreciated, and credit is given on request.

## Supported versions

- **2.4.x** (current public release `2.4.1`) receives security fixes on the
  main development line and the next release.
- Unreleased branches and development snapshots are not supported in
  production.
- Older tags and historical `reports/` records are preserved for
  traceability; they are not maintained for security fixes. Unreferenced
  historical reports were moved to the local orphan branch
  `archive/reports-2026-12` (index in
  [reports/ARCHIVE_INDEX.md](reports/ARCHIVE_INDEX.md)). That archive contains
  historical workstation paths from old logs and must not be pushed or
  published without review.

## Security model and declared boundaries

RPE-Harness is a **single trusted-host-user** approval and execution kernel.
Read the Honest Limits section in [README.md](README.md) before reporting an
issue. In particular:

- **Same-UID processes are trusted.** RPE does not claim isolation from
  arbitrary processes running as the same OS user. Multi-tenant use requires
  separate OS users/hosts.
- **Approval stays host-side.** `confirm` / `execute` / `cancel` / `handoff`
  are never registered as MCP or model tools. `TrustedHostAction` must be
  constructed only by a trusted host approval callback; model text or user
  prompt text never counts as approval.
- **Loopback is not authentication.** The local approval inbox (`inbox --web`)
  requires the pairing exchange (HttpOnly session cookie + per-session CSRF
  token); loopback alone is not a trusted human confirmation. The
  experimental token file is not counted as trusted human confirmation.
- **Fixed contracts only.** Execution runs fixed built-in contracts or
  explicitly registered ContractPlugins; RPE is not a general shell or
  arbitrary-code sandbox.
- **Platform containment has declared limits.**
  - macOS uses `sandbox-exec` (deny-by-default fork and filesystem/network
    limits).
  - Linux uses `bwrap` with `--unshare-pid` and a read-only input bind; it
    fails closed when `unshare_pid` is unavailable. The diagnostic fallback
    (`fallback_no_pid_namespace`) is never used for untrusted candidates.
  - Windows uses a Win32 Job Object (`windows-job-object`:
    `ActiveProcessLimit=1`, hard memory cap, `KILL_ON_JOB_CLOSE`); filesystem
    and network remain host ACL (`host_acl_only`), not an OS sandbox.
  - Evolution and assets verbs are POSIX-only in 2.5.
- **Fail closed.** Verification failures and unknown states do not publish
  artifacts or report success.

## In scope

- Bypassing the approval boundary, digest/generation binding, or single-use
  confirmation.
- Exposing `confirm` / `execute` / `cancel` / `handoff` to MCP or model tools.
- Sandbox/containment escapes beyond the declared boundaries above (for
  example symlink/FIFO/hard-link path escapes, archive path traversal, PID
  namespace containment where `unshare_pid` is reported).
- Loopback inbox/server authentication, pairing, CSRF, Origin or DNS-rebinding
  weaknesses.
- Artifact verification bypasses, recursive/zip-bomb/JSON nesting resource
  exhaustion outside documented budgets, or ledger/receipt tampering.
- Local path redaction or secret leakage into MCP errors/structured output.

## Out of scope

- Vulnerabilities that require an attacker already running as the same OS
  user, or already controlling the host approval callback / SQLite ledger.
- Missing features explicitly listed as non-goals in README (arbitrary
  script execution, multi-agent orchestration, remote multi-tenant service).
- Third-party provider/CLI vulnerabilities not introduced by this repository.
- Historical evidence or benchmark files in `reports/` (do not send real
  secrets in reports; report accidental secret exposure privately as above).
