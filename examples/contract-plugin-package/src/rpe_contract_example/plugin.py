"""Example ``example.uppercase`` contract: deterministic UTF-8 case transform with an oracle.

The package's entry point (``rpe_harness.contracts``) points at ``PLUGIN``.
Keep callbacks module-level so the plugin can be transported to the RPE worker.
"""
from __future__ import annotations

from typing import Any

from rpe_harness.contract_sdk import (
    ContractPlugin,
    MissingContractOption,
    PluginExecutionPlan,
    UnsupportedContractOption,
)

CAPABILITY = 'example.uppercase'
CASES = ('upper', 'lower')

# JSON Schema for the plugin's options; exported to capabilities/MCP so the
# capability is `ready` instead of `schema_pending`. `option_keys` is derived
# from these property names when not passed explicitly.
OPTION_SCHEMA = {
    'required': ['case'],
    'properties': {
        'case': {
            'type': 'string',
            'enum': list(CASES),
            'description': 'Character case transform applied to the whole input.',
        },
    },
}


def validate_options(options: dict[str, Any], raw: bytes) -> dict[str, Any]:
    """Validate options and input before a plan is frozen; return normalized options."""
    unknown = set(options) - {'case'}
    if unknown:
        raise ValueError(f'unsupported example.uppercase options: {sorted(unknown)}')
    if 'case' not in options:
        raise MissingContractOption('case')
    case = options['case']
    if case not in CASES:
        raise UnsupportedContractOption(f'case must be one of {list(CASES)}')
    try:
        raw.decode('utf-8')
    except UnicodeDecodeError as exc:
        raise ValueError('example.uppercase input must be valid UTF-8') from exc
    return {'case': case}


def execute(plan: PluginExecutionPlan, raw: bytes) -> tuple[bytes, dict[str, Any]]:
    text = raw.decode('utf-8')
    transformed = text.upper() if plan.options['case'] == 'upper' else text.lower()
    output = transformed.encode('utf-8')
    return output, {'transformed_characters': len(text)}


def verify(plan: PluginExecutionPlan, raw: bytes, staged: bytes) -> dict[str, Any]:
    """Independent oracle: recompute the expected bytes from the original input."""
    expected = (raw.decode('utf-8').upper() if plan.options['case'] == 'upper'
                else raw.decode('utf-8').lower()).encode('utf-8')
    matches = staged == expected
    return {
        'passed': matches,
        'checks': {'matches_independent_case_oracle': matches},
    }


PLUGIN = ContractPlugin(
    capability=CAPABILITY,
    executor_id='example/uppercase',
    input_formats=('txt',),
    validate_options=validate_options,
    execute=execute,
    verify=verify,
    option_schema=OPTION_SCHEMA,
    description='Transform UTF-8 text case with an independent oracle over the original bytes',
)
