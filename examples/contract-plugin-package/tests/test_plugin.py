"""Plugin-author tests for the installable example package using FakeContractHost."""
from __future__ import annotations

from pathlib import Path

import pytest

from rpe_contract_example.plugin import PLUGIN
from rpe_harness.contract_sdk import (
    ContractPlugin,
    MissingContractOption,
    UnsupportedContractOption,
)
from rpe_harness.contract_testing import FakeContractHost


def test_example_plugin_publishes_verified_output(tmp_path: Path):
    host = FakeContractHost(tmp_path, PLUGIN)
    result = host.run('example.uppercase', b'Hello RPE\n', options={'case': 'upper'})
    assert result.passed is True and result.published is True
    assert result.output_path.read_bytes() == b'HELLO RPE\n'
    assert result.verification['checks'] == {'matches_independent_case_oracle': True}


def test_option_errors_map_to_missing_and_unsupported(tmp_path: Path):
    host = FakeContractHost(tmp_path, PLUGIN)
    with pytest.raises(MissingContractOption) as raised:
        host.run('example.uppercase', b'Hello\n')
    assert raised.value.field == 'case'
    with pytest.raises(UnsupportedContractOption):
        host.run('example.uppercase', b'Hello\n', options={'case': 'title'})
    with pytest.raises(ValueError, match='unsupported example.uppercase options'):
        host.run('example.uppercase', b'Hello\n', options={'case': 'upper', 'mode': 'x'})


def test_buggy_plugin_is_rejected_by_independent_oracle(tmp_path: Path):
    def corrupt_execute(plan, raw):
        return b'CORRUPTED', {}

    def oracle_verify(plan, raw, staged):
        expected = raw.decode('utf-8').upper().encode('utf-8')
        return {
            'passed': staged == expected,
            'checks': {'matches_independent_case_oracle': staged == expected},
        }

    buggy = ContractPlugin(
        capability='example.corrupted',
        executor_id='example/corrupted',
        input_formats=('txt',),
        validate_options=lambda options, raw: {},
        execute=corrupt_execute,
        verify=oracle_verify,
    )
    host = FakeContractHost(tmp_path, buggy)
    result = host.run('example.corrupted', b'hello\n')
    assert result.passed is False and result.published is False
    assert result.staged_bytes == b'CORRUPTED'
    assert not result.output_path.exists()
