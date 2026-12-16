# Example ContractPlugin package (`rpe.contract/v1`)

A minimal installable package that registers the `example.uppercase` contract
through the `rpe_harness.contracts` entry-point group. See
[docs/contract-plugin-sdk.md](../../docs/contract-plugin-sdk.md) for the
author guide.

## Layout

- `pyproject.toml` — hatchling build, `rpe-contract-example` distribution, entry point.
- `src/rpe_contract_example/plugin.py` — `validate_options`, `execute`, `verify`, `PLUGIN`.
- `tests/test_plugin.py` — passing run and oracle-rejected run using the public
  `rpe_harness.contract_testing.FakeContractHost` fixture.

## Install and use

From a checkout where `rpe-harness` is already installed in the same Python
environment (the core distribution is not on PyPI yet for this line, hence
`--no-deps`):

```bash
pip install --no-deps ./examples/contract-plugin-package
rpe-harness host capabilities --db /tmp/example-runs.sqlite
```

`capabilities` lists `example.uppercase` under `contracts`, `contract_metadata`
and `contract_readiness` (`ready`: it declares an `option_schema`, so its options
are exported as JSON Schema). Plugins that declare `option_keys` without an
`option_schema` are reported as `schema_pending` until an option schema is
declared.

## Run the package tests

```bash
PYTHONPATH="$(pwd)/src:$(pwd)/../../src" pytest tests
```
