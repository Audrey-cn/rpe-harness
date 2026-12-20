## Summary

<!-- What changed and why? Keep one topic per PR. -->

## Related issue

<!-- Link an issue or write "none". Security reports stay private via SECURITY.md. -->

## Changes

- 

<!-- For data changes, use synthetic rows. Which records should survive, in what order, and what should stay unchanged? -->

## Verification

<!-- List the exact commands you ran and their results. Mark what was not verified (e.g. Linux/Windows hardware, real releases). -->

```sh
pytest -p no:cacheprovider -q tests/test_docs_consistency.py tests/test_readme_examples.py tests/test_evidence_append_only.py
ruff check src tests scripts integrations examples
```

## Checklist

- [ ] Tests were added or updated (fail-before / pass-after when fixing a bug).
- [ ] `ruff check src tests scripts integrations examples` passes.
- [ ] Docs updated in English and, where applicable, Chinese (`.zh-CN.md`); links and anchors resolve.
- [ ] History is append-only: no historical JSON, old manifest or old checksum bytes were altered; corrections are new files with a `correction` note, and controlled evidence manifests are updated when controlled evidence files change.
- [ ] No secrets, credentials, personal paths, or unrelated changes are included.
- [ ] Commit messages follow Conventional Commits (`feat|fix|docs|test|ci|chore(<scope>): ...`).
