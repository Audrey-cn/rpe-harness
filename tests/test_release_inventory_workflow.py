"""Check the release wiring and replay its actual command locally.

The small expression replay covers our declared boolean guards, not GitHub's
workflow scheduler. No runner, remote workflow, Host or publisher is started.
"""
from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

import yaml
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope='module')
def workflow():
    return yaml.safe_load((ROOT / '.github/workflows/release.yml').read_text())


def expression_value(expression, values):
    """Evaluate only literal boolean expressions after substituting known values."""
    text = expression.strip().removeprefix('${{').removesuffix('}}').strip()
    for token, value in sorted(values.items(), key=lambda pair: -len(pair[0])):
        text = text.replace(token, repr(value))
    text = text.replace('&&', ' and ').replace('||', ' or ')
    parsed = ast.parse(text, mode='eval')
    allowed = (ast.Expression, ast.BoolOp, ast.And, ast.Or, ast.Compare,
               ast.Eq, ast.Constant, ast.Load)
    assert all(isinstance(node, allowed) for node in ast.walk(parsed)), text
    return eval(compile(parsed, '<local-workflow-guard>', 'eval'), {'__builtins__': {}})


def test_tag_push_keeps_inventory_opt_in_and_dispatch_defaults_disabled(workflow):
    events = workflow.get('on', workflow.get(True))  # PyYAML's YAML1.1 "on" spelling.
    assert events['push'] == {'tags': ['v*']}
    assert isinstance(events['workflow_dispatch'], dict)
    inputs = events['workflow_dispatch']['inputs']
    assert inputs['inventory_check']['type'] == 'boolean'
    assert inputs['inventory_check']['default'] is False
    for name in ('inventory_run', 'inventory_run_sha256', 'inventory_batch'):
        assert inputs[name]['type'] == 'string'
        assert inputs[name]['default'] == ''


@pytest.mark.parametrize(('event', 'enabled', 'expected'), [
    ('push', False, False), ('push', True, False),
    ('workflow_dispatch', False, False), ('workflow_dispatch', True, True),
])
def test_inventory_job_runs_only_when_explicitly_enabled(workflow, event, enabled, expected):
    assert 'inventory_check' in workflow['jobs']
    job = workflow['jobs']['inventory_check']
    assert expression_value(job['if'], {
        'github.event_name': event, 'inputs.inventory_check': enabled,
    }) is expected


def test_inventory_job_preserves_original_workspace_and_forwards_inputs_via_env(workflow):
    assert 'inventory_check' in workflow['jobs']
    job = workflow['jobs']['inventory_check']
    assert job['runs-on'] == 'self-hosted'
    checkout, preflight, gate = job['steps']
    assert checkout['uses'].startswith('actions/checkout@')
    assert checkout['with']['path'] == '.inventory-gate-tool'
    assert checkout['with']['clean'] is False
    assert preflight['run'].split() == [
        'python', '.inventory-gate-tool/scripts/release_inventory_preflight.py', '--from-env',
    ]
    assert preflight['env'] == gate['env']
    assert 'if' not in preflight and 'continue-on-error' not in preflight
    assert gate['run'].split() == [
        'python', '.inventory-gate-tool/scripts/release_inventory_check.py', '--from-env',
    ]
    assert gate['env'] == {
        'RPE_INVENTORY_ENABLED': 'true',
        'RPE_INVENTORY_PHASE': 'verify',
        'RPE_INVENTORY_RUN': '${{ inputs.inventory_run }}',
        'RPE_INVENTORY_RUN_SHA256': '${{ inputs.inventory_run_sha256 }}',
        'RPE_INVENTORY_BATCH': '${{ inputs.inventory_batch }}',
        'RPE_INVENTORY_EXPECTED_RELEASE_REF': '${{ github.sha }}',
    }
    assert 'if' not in gate  # Empty enabled inputs must reach validation and fail.
    assert 'continue-on-error' not in gate


@pytest.mark.parametrize(('result', 'expected'), [
    ('skipped', True), ('success', True), ('failure', False), ('cancelled', False),
])
def test_build_allows_default_skip_and_verified_gate_but_blocks_failure(workflow, result, expected):
    job = workflow['jobs']['build-and-release']
    assert job['runs-on'] == 'ubuntu-latest'
    assert 'needs' in job
    assert job['needs'] == 'inventory_check'
    assert expression_value(job['if'], {
        'always()': True, 'needs.inventory_check.result': result,
    }) is expected


@pytest.mark.parametrize(('succeeded', 'is_tag', 'expected'), [
    (True, True, True), (True, False, False),
    (False, True, False), (False, False, False),
])
def test_both_publishers_require_success_and_version_tag(workflow, succeeded, is_tag, expected):
    steps = workflow['jobs']['build-and-release']['steps']
    publishers = [step for step in steps if step.get('name') in (
        'Create GitHub Release with dist artifacts',
        'Publish to PyPI (when PYPI_API_TOKEN is configured)',
    )]
    assert len(publishers) == 2
    for publisher in publishers:
        assert expression_value(publisher['if'], {
            'success()': succeeded,
            "startsWith(github.ref, 'refs/tags/v')": is_tag,
        }) is expected


def replay_step(step, directory, overrides):
    environment = {key: value for key, value in os.environ.items()
                   if not key.startswith('RPE_INVENTORY_')}
    environment['PATH'] = str(Path(sys.executable).parent) + os.pathsep + environment['PATH']
    environment['PYTHONDONTWRITEBYTECODE'] = '1'
    inputs = {'inventory_run': '', 'inventory_run_sha256': '', 'inventory_batch': ''}
    substitutions = {f'${{{{ inputs.{key} }}}}': value for key, value in inputs.items()}
    substitutions['${{ github.sha }}'] = 'a' * 40
    environment.update({key: substitutions.get(value, value)
                        for key, value in step.get('env', {}).items()})
    environment.update(overrides)
    shell = shutil.which('sh')
    if shell is None:
        pytest.skip('local shell replay requires sh; no remote GitHub execution')
    return subprocess.run([shell, '-eu', '-c', step['run']], cwd=directory,
                          env=environment, text=True, capture_output=True, timeout=30)


@pytest.mark.parametrize(('ref_type', 'ref_name', 'mismatch', 'expected_error'), [
    ('branch', 'codex/review', None, None),
    ('tag', 'v{version}', None, None),
    ('tag', 'v0.invalid', None, 'Release tag/version mismatch'),
    ('branch', 'codex/review', 'dsh', 'Package version mismatch'),
    ('branch', 'codex/review', 'toml', 'Package version mismatch'),
])
def test_release_version_guard(workflow, tmp_path, ref_type, ref_name, mismatch, expected_error):
    if sys.version_info < (3, 11):
        pytest.skip('release guard requires tomllib on its Python 3.12 runner')
    version = '2.4.3rc2'
    toml_version = '0.invalid' if mismatch == 'toml' else version
    dsh_version = '0.invalid' if mismatch == 'dsh' else '2.4.3-rc.2'
    (tmp_path / 'pyproject.toml').write_text(f'[project]\nversion = "{toml_version}"\n')
    package = tmp_path / 'integrations/dsh/package.json'
    package.parent.mkdir(parents=True)
    package.write_text(json.dumps({'version': dsh_version}))
    guard = next(step for step in workflow['jobs']['build-and-release']['steps']
                 if step.get('name') == 'Verify package versions and release tag')
    result = replay_step(guard, tmp_path, {
        'GITHUB_REF_TYPE': ref_type, 'GITHUB_REF_NAME': ref_name.format(version=version),
        'PYTHONPATH': str(ROOT / 'src'),
    })
    assert result.returncode == (1 if expected_error else 0), result.stderr
    if expected_error:
        assert expected_error in result.stderr


@pytest.fixture
def local_gate_step(workflow, tmp_path):
    # Execute the checked-out adapter at the exact relative path used by the job.
    tool = tmp_path / '.inventory-gate-tool' / 'scripts'
    tool.mkdir(parents=True)
    shutil.copyfile(ROOT / 'scripts/release_inventory_check.py', tool / 'release_inventory_check.py')
    step = workflow['jobs']['inventory_check']['steps'][-1]
    return step, tmp_path


def test_actual_gate_command_rejects_missing_enabled_inputs(local_gate_step):
    step, directory = local_gate_step
    result = replay_step(step, directory, {})
    assert result.returncode == 1, result.stderr
    payload = json.loads(result.stdout)
    assert payload['enabled'] is True
    assert payload['phase'] == 'verify'
    assert payload['gate_passed'] is False
    assert payload['release_approval'] is False
    assert not list(directory.rglob('*.sqlite'))


def test_actual_gate_command_disabled_control_needs_no_uaek_or_state(local_gate_step):
    step, directory = local_gate_step
    result = replay_step(step, directory, {'RPE_INVENTORY_ENABLED': 'false'})
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload['status'] == 'skipped'
    assert payload['gate_passed'] is False
    assert list(directory.iterdir()) == [directory / '.inventory-gate-tool']


def test_actual_gate_command_does_not_interpret_input_as_shell(local_gate_step):
    step, directory = local_gate_step
    injected = '$(touch injected-command); touch injected-command'
    result = replay_step(step, directory, {
        'RPE_INVENTORY_RUN': injected,
        'RPE_INVENTORY_RUN_SHA256': 'b' * 64,
        'RPE_INVENTORY_BATCH': injected,
    })
    assert result.returncode == 1, result.stderr
    assert json.loads(result.stdout)['gate_passed'] is False
    assert not (directory / 'injected-command').exists()


@pytest.mark.parametrize(('tag', 'prerelease'), [('v2.4.3', False), ('v2.4.3rc2', True)])
def test_create_release_marks_only_rc_as_prerelease(workflow, tmp_path, tag, prerelease):
    shell = shutil.which('bash')
    if shell is None or os.name == 'nt':
        pytest.skip('GitHub Release step uses bash on Ubuntu')
    release = next(step for step in workflow['jobs']['build-and-release']['steps']
                   if step.get('name') == 'Create GitHub Release with dist artifacts')
    out = tmp_path / 'args.txt'
    gh = tmp_path / 'gh'
    gh.write_text('#!/bin/bash\n'
                  'if [ "$1 $2" = "release view" ]; then exit 1; fi\n'
                  'if [ "$1 $2" != "release create" ]; then exit 2; fi\n'
                  'printf "%s\\n" "$@" > "$MOCK_ARGS"\n')
    gh.chmod(0o700)
    (tmp_path / 'dist').mkdir()
    (tmp_path / 'dist' / 'fixture.whl').touch()
    # PATH has exactly one gh, and no token or inherited GitHub environment.
    result = subprocess.run([shell, '-e', '-c', release['run']], cwd=tmp_path,
                            env={'PATH': str(tmp_path), 'MOCK_ARGS': str(out),
                                 'GITHUB_REF_NAME': tag},
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    arguments = out.read_text().splitlines()
    assert arguments[:4] == ['release', 'create', tag, 'dist/fixture.whl']
    assert '--generate-notes' in arguments
    assert ('--prerelease' in arguments) is prerelease


def test_scope_regressions_are_required_in_platform_and_release_suites(workflow):
    ci = yaml.safe_load((ROOT / '.github/workflows/ci.yml').read_text())
    for platform in ('linux', 'macos', 'windows'):
        assert any('tests/test_proposal_scope.py' in step.get('run', '').split()
                   for step in ci['jobs'][f'{platform}-core']['steps'])
    release_suite = next(step for step in workflow['jobs']['build-and-release']['steps']
                         if step.get('name') == 'Run core regression tests')
    assert 'tests/test_proposal_scope.py' in release_suite['run'].split()
