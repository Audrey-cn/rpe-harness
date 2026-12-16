# Registry fixture provenance

`tests/fixtures/registry/` is a byte-exact copy of the six-entry index and five
content-addressed genes from the archived `Audrey-cn/progenitor-registry`
repository (`.akashic_index.json` and `genes/*` as of 2026-10-14). It exists
only so `test_assets.py` can exercise read-only registry import without a local
checkout of that repository; no gene is executable or compatible here.
