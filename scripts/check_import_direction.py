#!/usr/bin/env python3
"""AST import-direction gate for RPE-Harness core modules (D7a, C-01/C-02).

Checked importers ("core"): top-level ``src/rpe_harness/*.py`` modules plus the
maintenance-mode ``src/rpe_harness/assets`` package. ``experiments`` is the
research harness, ``integrations`` is the adapter layer and ``evolution`` is a
dependency target, so those packages may import core/evolution freely.

Forbidden direction in core: importing from ``rpe_harness.integrations`` or
``rpe_harness.evolution``
  * any internal submodule (e.g. ``.integrations.hermes_session``,
    ``.evolution.sandbox``), regardless of whether the imported name is public;
  * any private symbol (leading ``_``) or star import from the package root;
  * ``from . import evolution`` / ``from .evolution import sandbox`` style
    submodule bindings and plain ``import rpe_harness.<pkg>.<submodule>``.
Importing public symbols from the package root (e.g.
``from .evolution import EvolutionStore``) is allowed.

``BASELINE`` snapshots the existing violations: it may only shrink. A new
violation or a stale baseline entry fails the gate; every entry must be cleared
before 3.0 (TODO G3-05).

shortcut: only static Import/ImportFrom nodes are inspected; core currently
uses no dynamic importlib/__import__ for these packages. Upgrade to scanning
constant import strings if core starts using dynamic imports.
"""
from __future__ import annotations

import argparse
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_ROOTS = ('rpe_harness.integrations', 'rpe_harness.evolution')

BASELINE_REASONS = {
    'src/rpe_harness/assets/catalog.py':
        'C-02: assets/evolution SCC — catalog reads evolution candidate revisions, store digest and '
        'private fixture/recipe/replay guards; split SCC by 3.0 (G3-05).',
    'src/rpe_harness/assets/lifecycle.py':
        'C-02: assets/evolution SCC — asset lifecycle calls evolution candidate/cycle/store internals; '
        'split SCC by 3.0 (G3-05).',
    'src/rpe_harness/assets/store.py':
        'C-02: assets/evolution SCC — asset store reuses evolution store and digest; split SCC by 3.0 '
        '(G3-05).',
    'src/rpe_harness/cli.py':
        'C-01/C-02: CLI subcommand dispatch lazily imports adapter workflows and evolution operations; '
        'move behind adapter boundary by 3.0 (G3-05).',
    'src/rpe_harness/host_api.py':
        'C-02: capabilities report sandbox backend from evolution.sandbox; lift sandbox/process_tree '
        'into core by 3.0 (G3-05).',
    'src/rpe_harness/proposal.py':
        'C-01: proposal lifecycle reuses Hermes session process helpers and adapter review selection '
        'validator; invert boundary by 3.0 (G3-05).',
    'src/rpe_harness/proposal_cli.py':
        'C-01: review/proposal CLI glue imports Hermes adapter session, review and diagnostics helpers; '
        'adapter boundary by 3.0 (G3-05).',
    'src/rpe_harness/review_selection.py':
        'C-02: execution selection calls evolution candidate guards/store and private helpers; split '
        'SCC by 3.0 (G3-05).',
    'src/rpe_harness/runtime.py':
        'C-02: runtime recovery calls evolution candidate preparation/quarantine; split SCC by 3.0 '
        '(G3-05).',
    'src/rpe_harness/skill_inspection.py':
        'C-02: xlsx inspection imports evolution.sandbox limits and private profile helpers; lift '
        'sandbox into core by 3.0 (G3-05).',
}

BASELINE_ENTRIES = (
    ('src/rpe_harness/assets/catalog.py', 'rpe_harness.evolution.candidates', '_FIXTURES'),
    ('src/rpe_harness/assets/catalog.py', 'rpe_harness.evolution.candidates', '_recipe_valid'),
    ('src/rpe_harness/assets/catalog.py', 'rpe_harness.evolution.candidates', '_replay_acceptance'),
    ('src/rpe_harness/assets/catalog.py', 'rpe_harness.evolution.candidates', 'current_revisions'),
    ('src/rpe_harness/assets/catalog.py', 'rpe_harness.evolution.store', 'EvolutionStore'),
    ('src/rpe_harness/assets/catalog.py', 'rpe_harness.evolution.store', 'digest'),
    ('src/rpe_harness/assets/lifecycle.py', 'rpe_harness.evolution.candidates', '_certificate'),
    ('src/rpe_harness/assets/lifecycle.py', 'rpe_harness.evolution.candidates', 'propose_candidate'),
    ('src/rpe_harness/assets/lifecycle.py', 'rpe_harness.evolution.cycle', 'record_verified_feedback'),
    ('src/rpe_harness/assets/lifecycle.py', 'rpe_harness.evolution.store', 'EvolutionStore'),
    ('src/rpe_harness/assets/lifecycle.py', 'rpe_harness.evolution.store', 'digest'),
    ('src/rpe_harness/assets/store.py', 'rpe_harness.evolution.store', 'EvolutionStore'),
    ('src/rpe_harness/assets/store.py', 'rpe_harness.evolution.store', 'digest'),
    ('src/rpe_harness/cli.py', 'rpe_harness.evolution.candidates', 'apply_candidate'),
    ('src/rpe_harness/cli.py', 'rpe_harness.evolution.candidates', 'propose_candidate'),
    ('src/rpe_harness/cli.py', 'rpe_harness.evolution.candidates', 'rollback'),
    ('src/rpe_harness/cli.py', 'rpe_harness.evolution.candidates', 'validate_candidate'),
    ('src/rpe_harness/cli.py', 'rpe_harness.evolution.cycle', 'cycle'),
    ('src/rpe_harness/cli.py', 'rpe_harness.evolution.store', 'EvolutionStore'),
    ('src/rpe_harness/cli.py', 'rpe_harness.evolution.worker', 'run_proposal_worker'),
    ('src/rpe_harness/cli.py', 'rpe_harness.integrations.hermes_address', 'evaluate_address_session'),
    ('src/rpe_harness/cli.py', 'rpe_harness.integrations.hermes_clean', 'evaluate_clean_session'),
    ('src/rpe_harness/cli.py', 'rpe_harness.integrations.hermes_gate', 'evaluate_session'),
    ('src/rpe_harness/cli.py', 'rpe_harness.integrations.hermes_session', 'run_hermes_session'),
    ('src/rpe_harness/cli.py', 'rpe_harness.integrations.skill_gate', 'evaluate_skill_session'),
    ('src/rpe_harness/host_api.py', 'rpe_harness.evolution.sandbox', 'sandbox_backend'),
    ('src/rpe_harness/host_api.py', 'rpe_harness.evolution.sandbox', 'sandbox_capabilities'),
    ('src/rpe_harness/proposal.py', 'rpe_harness.integrations.hermes_session', '_capture_descendants'),
    ('src/rpe_harness/proposal.py', 'rpe_harness.integrations.hermes_session', '_process_table'),
    ('src/rpe_harness/proposal.py', 'rpe_harness.integrations.hermes_session', '_remaining_descendants'),
    ('src/rpe_harness/proposal.py', 'rpe_harness.integrations.hermes_session', '_stop_descendants'),
    ('src/rpe_harness/proposal.py', 'rpe_harness.integrations.review_skills', 'validate_selection'),
    ('src/rpe_harness/proposal_cli.py', 'rpe_harness.integrations.hermes_request_budget', '_load_profile'),
    ('src/rpe_harness/proposal_cli.py', 'rpe_harness.integrations.hermes_review', 'run_hermes_review'),
    ('src/rpe_harness/proposal_cli.py', 'rpe_harness.integrations.hermes_session', 'SessionObservationError'),
    ('src/rpe_harness/proposal_cli.py', 'rpe_harness.integrations.hermes_session', '_load_host_settings'),
    ('src/rpe_harness/proposal_cli.py', 'rpe_harness.integrations.review_diagnostics', 'collect_diagnostics'),
    ('src/rpe_harness/proposal_cli.py', 'rpe_harness.integrations.review_diagnostics', 'failure'),
    ('src/rpe_harness/proposal_cli.py', 'rpe_harness.integrations.review_diagnostics', 'persist_diagnostics'),
    ('src/rpe_harness/review_selection.py', 'rpe_harness.evolution.candidates', '_certificate'),
    ('src/rpe_harness/review_selection.py', 'rpe_harness.evolution.candidates', '_preflight'),
    ('src/rpe_harness/review_selection.py', 'rpe_harness.evolution.candidates', '_prepare_code'),
    ('src/rpe_harness/review_selection.py', 'rpe_harness.evolution.candidates', '_recipe_valid'),
    ('src/rpe_harness/review_selection.py', 'rpe_harness.evolution.candidates', 'quarantine_candidate'),
    ('src/rpe_harness/review_selection.py', 'rpe_harness.evolution.store', 'EvolutionStore'),
    ('src/rpe_harness/review_selection.py', 'rpe_harness.evolution.store', 'digest'),
    ('src/rpe_harness/runtime.py', 'rpe_harness.evolution.candidates', 'prepare_candidate'),
    ('src/rpe_harness/runtime.py', 'rpe_harness.evolution.candidates', 'quarantine_candidate'),
    ('src/rpe_harness/skill_inspection.py', 'rpe_harness.evolution.sandbox', 'MAX_RESIDENT_BYTES'),
    ('src/rpe_harness/skill_inspection.py', 'rpe_harness.evolution.sandbox', 'RSS_POLL_SECONDS'),
    ('src/rpe_harness/skill_inspection.py', 'rpe_harness.evolution.sandbox', '_limits'),
    ('src/rpe_harness/skill_inspection.py', 'rpe_harness.evolution.sandbox', '_profile'),
    ('src/rpe_harness/skill_inspection.py', 'rpe_harness.evolution.sandbox', '_resident_bytes'),
)

# (relative file path, resolved imported module, imported symbol or '<module>') -> reason.
BASELINE = {entry: BASELINE_REASONS[entry[0]] for entry in BASELINE_ENTRIES}


def _is_forbidden(module: str) -> bool:
    return any(module == root or module.startswith(root + '.') for root in FORBIDDEN_ROOTS)


def _is_forbidden_root(module: str) -> bool:
    return module in FORBIDDEN_ROOTS


def _module_exists(source_root: Path, parts: list[str]) -> bool:
    target = source_root.joinpath(*parts)
    return target.with_suffix('.py').is_file() or (target / '__init__.py').is_file()


def _core_files(source_root: Path) -> list[Path]:
    package = source_root / 'rpe_harness'
    if not package.is_dir():
        return []
    files = list(package.glob('*.py'))
    assets = package / 'assets'
    if assets.is_dir():
        files.extend(assets.rglob('*.py'))
    return sorted(files)


def scan(root: Path = ROOT) -> set[tuple[str, str, str]]:
    """Return violations in ``root`` as (path, resolved module, symbol)."""
    root = Path(root)
    source_root = root / 'src'
    violations: set[tuple[str, str, str]] = set()
    for path in _core_files(source_root):
        rel = path.relative_to(root).as_posix()
        module_parts = list(path.relative_to(source_root).with_suffix('').parts)
        if module_parts[-1] == '__init__':
            module_parts = module_parts[:-1]
        package = module_parts[:-1]
        tree = ast.parse(path.read_text(encoding='utf-8'), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                if node.level:
                    if node.level - 1 > len(package):
                        continue
                    base = package[:len(package) - (node.level - 1)]
                    parts = base + (node.module.split('.') if node.module else [])
                else:
                    parts = node.module.split('.') if node.module else []
                module = '.'.join(parts)
                if _is_forbidden(module):
                    if not _is_forbidden_root(module):
                        for alias in node.names:
                            violations.add((rel, module, alias.name))
                        continue
                    for alias in node.names:
                        full = module + '.' + alias.name
                        if alias.name == '*':
                            violations.add((rel, module, '*'))
                        elif _module_exists(source_root, parts + [alias.name]):
                            violations.add((rel, full, '<module>'))
                        elif alias.name.startswith('_'):
                            violations.add((rel, module, alias.name))
                elif module == 'rpe_harness' or module.startswith('rpe_harness.'):
                    for alias in node.names:
                        full = f'{module}.{alias.name}'
                        if _is_forbidden(full):
                            violations.add((rel, full, '<module>'))
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    name = alias.name
                    if _is_forbidden(name) and not _is_forbidden_root(name):
                        violations.add((rel, name, '<module>'))
    return violations


def check(observed: set[tuple[str, str, str]],
          baseline: dict[tuple[str, str, str], str] | None = None
          ) -> tuple[list[tuple[str, str, str]], list[tuple[str, str, str]]]:
    """Return (added violations, stale baseline entries), both sorted."""
    baseline = BASELINE if baseline is None else baseline
    expected = set(baseline)
    return sorted(observed - expected), sorted(expected - observed)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--root', type=Path, default=ROOT, help='repository root to scan')
    args = parser.parse_args(argv)
    observed = scan(args.root)
    added, stale = check(observed)
    if not added and not stale:
        print(f'import direction gate: OK ({len(observed)} baselined violations, '
              '0 new, 0 stale)')
        return 0
    if added:
        print(f'import direction gate: FAIL — {len(added)} new violation(s):')
        for rel, module, symbol in added:
            print(f'  + {rel}: {module}::{symbol}')
    if stale:
        print(f'import direction gate: FAIL — {len(stale)} stale baseline entry(ies) '
              '(remove them from BASELINE to keep the allowlist shrinking):')
        for entry in stale:
            rel, module, symbol = entry
            print(f'  - {rel}: {module}::{symbol} ({BASELINE[entry]})')
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
