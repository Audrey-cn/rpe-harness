"""Wheel release-boundary assertions for the private experiments subpackage (D5-05)."""
from __future__ import annotations

import ast
import importlib.util
import tomllib
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BUILD_SMOKE = ROOT / 'scripts' / 'build_smoke.py'


def _load_build_smoke():
    spec = importlib.util.spec_from_file_location('build_smoke', BUILD_SMOKE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


smoke = _load_build_smoke()

# Pinned existing references to the private experiments package (D5-05 / C-03).
# New references fail; entries may be removed as 2.7/3.0 removes experiments.
EXPERIMENTS_REFERENCE_BASELINE = {
    'src/rpe_harness/cli.py': {'rpe_harness.experiments.basic_validation'},
    'scripts/v110_review_comparison.py': {'rpe_harness.experiments.review_comparison'},
    'scripts/v17_learning_comparison.py': {'rpe_harness.experiments.learning_comparison'},
    'scripts/v18_address_comparison.py': {'rpe_harness.experiments.address_comparison'},
    'scripts/v19_clean_comparison.py': {'rpe_harness.experiments.address_comparison'},
    'scripts/validate_v14.py': {'rpe_harness.experiments.reuse_sequence'},
    'scripts/validate_v15.py': {'rpe_harness.experiments.unattended_sequence'},
}


def scan_experiments_references(root: Path = ROOT) -> dict[str, set[str]]:
    """AST-scan shipped Python trees for imports of rpe_harness.experiments.

    shortcut: only static Import/ImportFrom nodes (and string import_module
    calls) are inspected, mirroring the D7a import gate; upgrade if external
    code starts loading experiments dynamically.
    """
    observed: dict[str, set[str]] = {}
    trees = [root / 'src' / 'rpe_harness', root / 'scripts', root / 'examples', root / 'integrations']
    for tree in trees:
        if not tree.is_dir():
            continue
        for path in sorted(tree.rglob('*.py')):
            rel = path.relative_to(root).as_posix()
            if rel.startswith('src/rpe_harness/experiments/'):
                continue
            module_path = rel.removeprefix('src/') if rel.startswith('src/') else rel
            source = path.read_text(encoding='utf-8')
            found = smoke._experiments_imports(module_path, source)
            tree_ast = ast.parse(source, filename=rel)
            for node in ast.walk(tree_ast):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr == 'import_module' and node.args
                        and isinstance(node.args[0], ast.Constant)
                        and isinstance(node.args[0].value, str)
                        and (node.args[0].value == 'rpe_harness.experiments'
                             or node.args[0].value.startswith('rpe_harness.experiments.'))):
                    found.add(node.args[0].value)
            if found:
                observed[rel] = found
    return observed


def test_source_tree_has_no_new_external_experiments_references():
    observed = scan_experiments_references()
    added = {
        path: sorted(modules - EXPERIMENTS_REFERENCE_BASELINE.get(path, set()))
        for path, modules in observed.items()
        if modules - EXPERIMENTS_REFERENCE_BASELINE.get(path, set())
    }
    assert not added, f'new references to private experiments: {added}'
    # The shipped core baseline must stay in cli.py only; scripts are historical drivers.
    assert {path for path in observed if path.startswith('src/')} <= {'src/rpe_harness/cli.py'}


def test_scanner_detects_relative_absolute_and_dynamic_references(tmp_path: Path):
    rpe = tmp_path / 'src' / 'rpe_harness'
    rpe.mkdir(parents=True)
    (rpe / '__init__.py').write_text('', encoding='utf-8')
    (rpe / 'module.py').write_text(
        'from .experiments.basic_validation import run_basic_validation\n'
        'def late():\n'
        '    import importlib\n'
        "    return importlib.import_module('rpe_harness.experiments.stress_test')\n",
        encoding='utf-8')
    scripts = tmp_path / 'scripts'
    scripts.mkdir()
    (scripts / 'driver.py').write_text(
        'from rpe_harness.experiments import cost_ledger\n', encoding='utf-8')
    (rpe / 'experiments').mkdir()
    (rpe / 'experiments' / '__init__.py').write_text('', encoding='utf-8')
    (rpe / 'experiments' / 'internal.py').write_text(
        'from .basic_validation import run_basic_validation\n', encoding='utf-8')
    observed = scan_experiments_references(tmp_path)
    assert observed == {
        'src/rpe_harness/module.py': {
            'rpe_harness.experiments.basic_validation',
            'rpe_harness.experiments.stress_test',
        },
        'scripts/driver.py': {'rpe_harness.experiments'},
    }


def test_experiments_subpackage_is_private_and_deprecated_in_source():
    init = (ROOT / 'src' / 'rpe_harness' / 'experiments' / '__init__.py').read_text(encoding='utf-8')
    assert 'private' in init.lower()
    assert 'deprecated' in init.lower()
    assert '2.7' in init and '3.0' in init
    tree = ast.parse(init)
    public = [
        node.name for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Assign))
        or (isinstance(node, ast.ImportFrom) and any(alias.name != '*' for alias in node.names))
    ]
    assert public == [], f'experiments/__init__.py must not define public symbols: {public}'
    root_init = (ROOT / 'src' / 'rpe_harness' / '__init__.py').read_text(encoding='utf-8')
    assert 'experiments' not in root_init
    config = tomllib.loads((ROOT / 'pyproject.toml').read_text(encoding='utf-8'))
    assert config['tool']['hatch']['build']['targets']['wheel']['packages'] == ['src/rpe_harness']
    assert (ROOT / 'src' / 'rpe_harness' / 'experiments' / '__init__.py').is_file()
    assert not (ROOT / 'src' / 'experiments').exists()


def _boundary_wheel(tmp_path: Path, *, extra_files: dict[str, str] | None = None,
                    omit: tuple[str, ...] = (), override: dict[str, str] | None = None) -> Path:
    files = {
        'rpe_harness/__init__.py': '__version__ = "0.0.0"\n',
        'rpe_harness/contract_sdk.py': 'ENTRY_POINT_GROUP = "rpe_harness.contracts"\n',
        'rpe_harness/contract_testing.py': 'class FakeContractHost: pass\n',
        'rpe_harness/cli.py': 'def benchmark():\n    from .experiments.basic_validation import run_basic_validation\n',
        'rpe_harness/experiments/__init__.py': (
            '"""Private experiments; deprecated for external imports; removed in 2.7/3.0."""\n'),
    }
    files.update(extra_files or {})
    files.update(override or {})
    for name in omit:
        files.pop(name, None)
    wheel = tmp_path / 'rpe_harness-0.0.0-py3-none-any.whl'
    with zipfile.ZipFile(wheel, 'w') as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return wheel


def test_wheel_boundary_accepts_valid_wheel_and_reports_baseline(tmp_path: Path):
    result = smoke.check_wheel_boundary(_boundary_wheel(tmp_path))
    assert result == {
        'wheel': 'rpe_harness-0.0.0-py3-none-any.whl',
        'experiments_refs': {'rpe_harness/cli.py': ['rpe_harness.experiments.basic_validation']},
    }


@pytest.mark.parametrize('kwargs,match', [
    ({'extra_files': {'rpe_harness/runtime.py': 'from .experiments import stress_test\n'}},
     'adds external experiments references'),
    ({'extra_files': {'rpe_harness/other.py': 'from rpe_harness.experiments.basic_validation import x\n'}},
     'adds external experiments references'),
    ({'override': {'rpe_harness/__init__.py': 'from . import experiments\n'}}, 'must not expose experiments'),
    ({'omit': ('rpe_harness/experiments/__init__.py',)}, 'must keep the private experiments subpackage'),
    ({'extra_files': {'experiments/__init__.py': 'from rpe_harness import experiments\n'}},
     'must not expose a public experiments API'),
    ({'omit': ('rpe_harness/contract_testing.py',)}, 'is missing rpe_harness/contract_testing.py'),
    ({'override': {'rpe_harness/experiments/__init__.py': '"""Private research code."""\n'}},
     'lacks the deprecation notice'),
    ({'override': {'rpe_harness/experiments/__init__.py':
                   '"""Private experiments; deprecated; removed in 2.7/3.0."""\n'
                   '__all__ = ["stress_test"]\n'}},
     'must not define a public API'),
])
def test_wheel_boundary_rejects_violations(tmp_path: Path, kwargs, match):
    with pytest.raises(SystemExit, match=match):
        smoke.check_wheel_boundary(_boundary_wheel(tmp_path, **kwargs))
