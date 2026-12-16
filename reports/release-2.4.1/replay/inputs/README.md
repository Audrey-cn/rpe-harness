# Replay minimal inputs (2.4.1 engineering load)

These files are the minimal frozen inputs required by `../replay.py`
(`--help`, protocol hash checks, and the offline replay):

- `stress.py`, `faults/check.py`, `compare_delivery_stage.py` — original
  driver code, byte-identical to the files recorded in `../results.json`
  (`protocol.stress.py`, `protocol.faults/check.py`, `draft_helper_sha256`).
- `PLAN.md` — frozen protocol plan (`protocol.PLAN.md`).
- `matrix.json`, `faults/attempt-2.json`, `candidate.json` — the frozen
  matrix, fault-injection record and candidate descriptor read at import /
  replay start.

They were previously kept only in the ignored local working directory
`reports/engineering-stress-2026-12-12/` and could not be recovered from Git
history, so they are now version-controlled here. `replay.py` uses this
directory as its input root; the original local path remains a fallback for
the historical workspace.

The files are byte-frozen evidence: do not edit them. `PLAN.md` is a verbatim
copy of the original protocol, so relative links inside it refer to its
original location (`reports/engineering-stress-2026-12-12/`), not to this
directory.
