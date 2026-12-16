"""D7a-01 AST import-direction gate for core -> integrations/evolution imports."""
from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts' / 'check_import_direction.py'


def _load_checker():
    spec = importlib.util.spec_from_file_location('check_import_direction', SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


checker = _load_checker()


def _write(root: Path, relative: str, text: str = '') -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    return path


def _tree(tmp_path: Path) -> Path:
    _write(tmp_path, 'src/rpe_harness/__init__.py')
    _write(tmp_path, 'src/rpe_harness/integrations/__init__.py')
    _write(tmp_path, 'src/rpe_harness/integrations/helper.py', 'def _secret(): pass\ndef public(): pass\n')
    _write(tmp_path, 'src/rpe_harness/evolution/__init__.py', 'class EvolutionStore: pass\n')
    _write(tmp_path, 'src/rpe_harness/evolution/sandbox.py', 'def sandbox_backend(): pass\n')
    _write(tmp_path, 'src/rpe_harness/experiments/__init__.py')
    _write(tmp_path, 'src/rpe_harness/assets/__init__.py')
    return tmp_path


def test_repository_tree_matches_baseline_exactly():
    observed = checker.scan(ROOT)
    added, stale = checker.check(observed)
    assert not added, f'new core -> integrations/evolution violations: {added}'
    assert not stale, f'stale baseline entries must be removed (allowlist only shrinks): {stale}'
    assert observed == set(checker.BASELINE)


def test_every_baseline_entry_has_a_reason_and_3_0_clearance():
    assert checker.BASELINE_ENTRIES and len(set(checker.BASELINE_ENTRIES)) == len(checker.BASELINE_ENTRIES)
    for entry, reason in checker.BASELINE.items():
        assert len(entry) == 3 and entry[0] in checker.BASELINE_REASONS
        assert reason.strip() and '3.0' in reason and 'G3-05' in reason, (entry, reason)


def test_baseline_ratchet_blocks_additions_and_requires_pruning():
    observed = checker.scan(ROOT)
    removed = sorted(checker.BASELINE)[0]
    added, stale = checker.check(observed - {removed})
    assert not added and stale == [removed]
    extra = ('src/rpe_harness/operations.py', 'rpe_harness.integrations.hermes_session', '_process_table')
    added, stale = checker.check(observed | {extra})
    assert added == [extra] and not stale


def test_private_symbol_from_internal_submodule_is_reported(tmp_path):
    _tree(tmp_path)
    _write(tmp_path, 'src/rpe_harness/core.py',
           'def execute():\n    from .integrations.helper import _secret\n')
    observed = checker.scan(tmp_path)
    assert observed == {
        ('src/rpe_harness/core.py', 'rpe_harness.integrations.helper', '_secret'),
    }
    added, stale = checker.check(observed, baseline={})
    assert added == sorted(observed) and not stale


def test_public_symbol_from_internal_submodule_is_still_reported(tmp_path):
    _tree(tmp_path)
    _write(tmp_path, 'src/rpe_harness/core.py',
           'from .evolution.sandbox import sandbox_backend\n')
    assert checker.scan(tmp_path) == {
        ('src/rpe_harness/core.py', 'rpe_harness.evolution.sandbox', 'sandbox_backend'),
    }


def test_private_symbol_from_package_root_is_reported_public_root_is_allowed(tmp_path):
    _tree(tmp_path)
    _write(tmp_path, 'src/rpe_harness/evolution/__init__.py',
           'class EvolutionStore: pass\ndef _hidden(): pass\n')
    _write(tmp_path, 'src/rpe_harness/core.py',
           'from .evolution import EvolutionStore\nfrom .evolution import _hidden\n')
    assert checker.scan(tmp_path) == {
        ('src/rpe_harness/core.py', 'rpe_harness.evolution', '_hidden'),
    }


def test_submodule_bindings_from_root_and_star_imports_are_reported(tmp_path):
    _tree(tmp_path)
    _write(tmp_path, 'src/rpe_harness/core.py',
           'from .evolution import sandbox\nfrom . import evolution\nfrom .evolution import *\n')
    assert checker.scan(tmp_path) == {
        ('src/rpe_harness/core.py', 'rpe_harness.evolution', '*'),
        ('src/rpe_harness/core.py', 'rpe_harness.evolution', '<module>'),
        ('src/rpe_harness/core.py', 'rpe_harness.evolution.sandbox', '<module>'),
    }


def test_absolute_and_plain_import_forms_are_reported(tmp_path):
    _tree(tmp_path)
    _write(tmp_path, 'src/rpe_harness/core.py',
           'import rpe_harness.evolution\nimport rpe_harness.integrations.helper\n'
           'from rpe_harness.evolution.sandbox import sandbox_backend\n')
    assert checker.scan(tmp_path) == {
        ('src/rpe_harness/core.py', 'rpe_harness.evolution.sandbox', 'sandbox_backend'),
        ('src/rpe_harness/core.py', 'rpe_harness.integrations.helper', '<module>'),
    }


def test_assets_are_in_scope_while_adapters_and_experiments_are_exempt(tmp_path):
    _tree(tmp_path)
    _write(tmp_path, 'src/rpe_harness/assets/catalog.py',
           'from ..evolution.sandbox import sandbox_backend\n')
    _write(tmp_path, 'src/rpe_harness/experiments/run.py',
           'from ..integrations.helper import _secret\nfrom ..evolution.sandbox import sandbox_backend\n')
    _write(tmp_path, 'src/rpe_harness/integrations/bridge.py',
           'from ..evolution.sandbox import sandbox_backend\n')
    _write(tmp_path, 'src/rpe_harness/evolution/worker.py',
           'from ..integrations.helper import _secret\n')
    assert checker.scan(tmp_path) == {
        ('src/rpe_harness/assets/catalog.py', 'rpe_harness.evolution.sandbox', 'sandbox_backend'),
    }


def test_cli_returns_zero_for_clean_tree_and_one_for_new_violation(tmp_path, capsys, monkeypatch):
    _tree(tmp_path)
    monkeypatch.setattr(checker, 'BASELINE', {})
    assert checker.main(['--root', str(tmp_path)]) == 0
    _write(tmp_path, 'src/rpe_harness/core.py',
           'from .integrations.helper import _secret\n')
    assert checker.main(['--root', str(tmp_path)]) == 1
    output = capsys.readouterr().out
    assert 'new violation' in output and 'rpe_harness.integrations.helper::_secret' in output


def test_cli_returns_zero_for_repository_tree():
    assert checker.main(['--root', str(ROOT)]) == 0
