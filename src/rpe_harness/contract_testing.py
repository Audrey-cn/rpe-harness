"""Public fake-host fixtures for ContractPlugin authors (rpe.contract/v1).

Reuses the real admission, staging, oracle verification and publication helpers
from ``contract_sdk``/``execution`` without a SQLite ledger, approval callback or
worker process. External plugin packages can import this module in their own
tests instead of copying private helpers from the RPE-Harness test suite; the
full approval-to-artifact path is still covered by ``HostAPI``/``HarnessRuntime``.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from .contract_sdk import ContractPlugin, ContractRegistry, PluginExecutionPlan
from .execution import cleanup_staging, publish_output


@dataclass(frozen=True)
class FakeHostResult:
    """Result of one fake-host run; ``published`` mirrors oracle-gated release."""

    plan: PluginExecutionPlan
    passed: bool
    published: bool
    output_path: Path
    staged_bytes: bytes
    metrics: dict[str, Any]
    verification: dict[str, Any]


class FakeContractHost:
    """Isolated registry plus one directory for input and output files.

    ``run`` follows the real host order: option validation, hash-anchored plan,
    executor call into a staging file, independent oracle verification, and
    atomic no-overwrite publication only when the oracle returned ``passed is
    True``. Admission errors raise ``ValueError`` (like the real host's rejected
    status); an oracle rejection returns ``passed=False, published=False`` and
    leaves no output file. Staging files are always cleaned up.
    """

    def __init__(self, root: str | Path, *plugins: ContractPlugin):
        self.root = Path(root).resolve()
        self.registry = ContractRegistry()
        for plugin in plugins:
            self.registry.register(plugin)

    def register(self, plugin: ContractPlugin, *, replace: bool = False) -> None:
        self.registry.register(plugin, replace=replace)

    def run(
        self,
        capability: str,
        raw: bytes,
        *,
        options: Mapping[str, Any] | None = None,
        constraints: tuple[str, ...] | list[str] = (),
        input_name: str | None = None,
        output_name: str | None = None,
    ) -> FakeHostResult:
        plugin = self.registry.get(capability)
        if plugin is None:
            raise ValueError(f'unregistered contract capability: {capability}')
        if not isinstance(raw, bytes):
            raise TypeError('raw input must be bytes')
        input_format = plugin.input_formats[0]
        input_path = self.root / (input_name or f'input.{input_format}')
        input_path.write_bytes(raw)
        output_format = (plugin.output_formats or plugin.input_formats)[0]
        output_path = self.root / (output_name or f'output.{output_format}')
        request = {
            'schema_version': 2,
            'event_id': f'fake-host-{capability}',
            'capability': capability,
            'contract_version': plugin.contract_version,
            'goal': f'Fake host run of {capability}',
            'constraints': list(constraints),
            'execution': {
                'input_path': str(input_path),
                'output_path': str(output_path),
                **dict(options or {}),
            },
        }
        plan = self.registry.plan_from_request(request)
        prepared = self.registry.prepare(plan)
        try:
            staged_bytes = Path(prepared['staging_path']).read_bytes()
            verification = self.registry.verify(prepared, plan)
            passed = verification['passed'] is True
            if passed:
                publish_output(prepared, plan=plan)
            return FakeHostResult(
                plan=plan,
                passed=passed,
                published=passed,
                output_path=output_path,
                staged_bytes=staged_bytes,
                metrics=dict(prepared.get('metrics') or {}),
                verification=verification,
            )
        finally:
            cleanup_staging(prepared)
