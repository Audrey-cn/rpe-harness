"""Check the release wiring and replay its actual command locally.

The small expression replay covers our declared boolean guards, not GitHub's
workflow scheduler. No runner, remote workflow, Host or publisher is started.
"""
from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import re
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
    # A skipped ancestor suppresses downstream jobs unless a status predicate
    # overrides Actions' implicit success() check.
    if values.get('ancestor_skipped') and not re.search(r'\b(always|cancelled|failure|success)\(', expression):
        return False
    values = {'!cancelled()': True, **values}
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
    assert job['permissions'] == {'contents': 'read'}
    checkout, preflight, gate = job['steps']
    assert checkout['uses'].startswith('actions/checkout@')
    assert checkout['with']['path'] == '.inventory-gate-tool'
    assert checkout['with']['clean'] is False
    assert checkout['with']['persist-credentials'] is False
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


def test_release_calls_the_reusable_ci_workflow_before_building(workflow):
    assert workflow['jobs']['ci']['uses'] == './.github/workflows/ci.yml'
    build = workflow['jobs']['build']
    assert build['needs'] == ['inventory_check', 'ci']


@pytest.mark.parametrize(('inventory', 'ci', 'expected'), [
    ('skipped', 'success', True), ('success', 'success', True),
    ('failure', 'success', False), ('cancelled', 'success', False),
    ('skipped', 'failure', False), ('skipped', 'cancelled', False),
    ('skipped', 'skipped', False),
])
def test_build_allows_default_skip_and_verified_gate_but_requires_ci_success(
        workflow, inventory, ci, expected):
    job = workflow['jobs']['build']
    assert job['runs-on'] == 'ubuntu-latest'
    assert expression_value(job['if'], {
        'always()': True,
        'needs.inventory_check.result': inventory,
        'needs.ci.result': ci,
    }) is expected


def test_root_permissions_are_read_only_and_privileged_jobs_are_explicit(workflow):
    assert workflow['permissions'] == {'contents': 'read'}
    jobs = workflow['jobs']
    assert jobs['inventory_check']['permissions'] == {'contents': 'read'}
    assert jobs['ci']['permissions'] == {'contents': 'read'}
    assert jobs['build']['permissions'] == {'contents': 'read'}
    assert jobs['release']['permissions'] == {'contents': 'write'}
    for name in ('publish-testpypi', 'publish-pypi'):
        assert jobs[name]['permissions'] == {'contents': 'read', 'id-token': 'write'}
    assert jobs['publish-testpypi']['environment']['name'] == 'testpypi'
    assert jobs['publish-pypi']['environment']['name'] == 'pypi'
    raw = (ROOT / '.github/workflows/release.yml').read_text()
    assert 'secrets.' not in raw
    assert 'PYPI_API_TOKEN' not in raw and 'TWINE_PASSWORD' not in raw


@pytest.mark.parametrize(('result', 'expected'), [('success', True), ('failure', False),
                                                  ('cancelled', False), ('skipped', False)])
def test_release_and_testpypi_require_success_and_tag(workflow, result, expected):
    for name in ('release', 'publish-testpypi'):
        job = workflow['jobs'][name]
        context = {'github.event_name': 'push' if name == 'release' else 'workflow_dispatch',
                   'inputs.package_index': 'testpypi'}
        assert expression_value(job['if'], {**context,
            'needs.build.result': result,
            "startsWith(github.ref, 'refs/tags/v')": True,
        }) is expected
        assert expression_value(job['if'], {**context,
            'needs.build.result': result,
            "startsWith(github.ref, 'refs/tags/v')": False,
        }) is False
        assert job['needs'] == 'build'


@pytest.mark.parametrize(('build', 'testpypi', 'expected'), [
    ('success', 'success', True),
    ('success', 'failure', False),
    ('success', 'skipped', False),
    ('failure', 'success', False),
    ('skipped', 'success', False),
])
def test_pypi_requires_build_success_testpypi_success_and_tag(workflow, build, testpypi, expected):
    job = workflow['jobs']['publish-pypi']
    assert job['needs'] == ['build', 'publish-testpypi']
    values = {
        'github.event_name': 'workflow_dispatch', 'inputs.package_index': 'pypi',
        'needs.build.result': build,
        'needs.publish-testpypi.result': testpypi,
        "startsWith(github.ref, 'refs/tags/v')": True,
    }
    assert expression_value(job['if'], values) is expected
    values["startsWith(github.ref, 'refs/tags/v')"] = False
    assert expression_value(job['if'], values) is False


def test_build_binds_checkout_to_tag_target_and_names_artifact_with_commit_sha(workflow):
    build = workflow['jobs']['build']
    assert build['outputs']['commit_sha'] == '${{ steps.commit.outputs.commit_sha }}'
    commit = next(step for step in build['steps'] if step.get('id') == 'commit')
    assert 'git rev-parse HEAD' in commit['run']
    assert 'GITHUB_OUTPUT' in commit['run']
    verify = next(step for step in build['steps']
                  if step.get('name') == 'Verify HEAD matches the tag target')
    assert 'refs/tags/${TAG}^{commit}' in verify['run']
    assert 'git rev-parse HEAD' in verify['run']
    assert 'HEAD_SHA' in verify['run'] and 'TAG_SHA' in verify['run']
    upload = next(step for step in build['steps']
                  if step.get('uses', '').startswith('actions/upload-artifact@'))
    assert upload['with']['name'] == 'dist-${{ steps.commit.outputs.commit_sha }}'
    for name in ('release', 'publish-testpypi', 'publish-pypi'):
        download = next(step for step in workflow['jobs'][name]['steps']
                        if step.get('uses', '').startswith('actions/download-artifact@'))
        assert download['with']['name'] == 'dist-${{ needs.build.outputs.commit_sha }}'


def test_build_generates_sha256sums_and_release_attaches_verified_dist(workflow):
    build = workflow['jobs']['build']
    generate = next(step for step in build['steps']
                    if step.get('name') == 'Generate SHA256SUMS')
    assert 'sha256sum' in generate['run'] and 'SHA256SUMS' in generate['run']
    release = workflow['jobs']['release']
    verify = next(step for step in release['steps']
                  if step.get('name') == 'Verify SHA256SUMS before release')
    assert 'sha256sum --check' in verify['run'] and 'SHA256SUMS' in verify['run']
    publish = next(step for step in release['steps']
                   if step.get('name') == 'Create GitHub Release with dist artifacts')
    assert 'gh release create "$TAG" dist/*' in publish['run']
    assert '--repo' in publish['run']
    assert 'flags=(--draft --verify-tag)' in publish['run']
    assert 'docs/releases/2.5.0.md' in publish['run']
    assert '"${flags[@]}"' in publish['run']


def test_publishers_use_pinned_oidc_action_with_attestations(workflow):
    for name, repository in (('publish-testpypi', 'testpypi'), ('publish-pypi', 'pypi')):
        job = workflow['jobs'][name]
        verify = next(step for step in job['steps']
                      if step.get('name') == 'Verify checksums and stage distributions')
        assert 'sha256sum --check' in verify['run'] and 'SHA256SUMS' in verify['run']
        publish = next(step for step in job['steps']
                       if step.get('uses', '').startswith('pypa/gh-action-pypi-publish@'))
        assert re.fullmatch(r'pypa/gh-action-pypi-publish@[0-9a-f]{40}', publish['uses'])
        assert publish['with']['attestations'] is True
        assert publish['with']['packages-dir'] == 'dist/'
        if repository == 'testpypi':
            assert publish['with']['repository-url'] == 'https://test.pypi.org/legacy/'
        else:
            assert 'repository-url' not in publish['with']


def test_all_checkouts_disable_persisted_credentials(workflow):
    for job in workflow['jobs'].values():
        for step in job.get('steps', []):
            if step.get('uses', '').startswith('actions/checkout@'):
                assert step['with']['persist-credentials'] is False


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
    version = json.loads((ROOT / 'integrations/dsh/package.json').read_text())['version']
    toml_version = '0.invalid' if mismatch == 'toml' else version
    dsh_version = '0.invalid' if mismatch == 'dsh' else version
    (tmp_path / 'pyproject.toml').write_text(f'[project]\nversion = "{toml_version}"\n')
    package = tmp_path / 'integrations/dsh/package.json'
    package.parent.mkdir(parents=True)
    package.write_text(json.dumps({'version': dsh_version}))
    guard = next(step for step in workflow['jobs']['build']['steps']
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


@pytest.mark.parametrize('event,index,expected', [
    ('push', 'none', ['release']),
    ('push', 'pypi', ['release']),
    ('workflow_dispatch', 'none', []),
    ('workflow_dispatch', 'testpypi', ['publish-testpypi']),
    ('workflow_dispatch', 'pypi', ['publish-testpypi', 'publish-pypi']),
])
def test_publication_is_explicit_per_destination(workflow, event, index, expected):
    triggers = workflow.get('on', workflow.get(True))
    assert triggers['workflow_dispatch']['inputs']['package_index']['default'] == 'none'
    values = {'github.event_name': event, 'inputs.package_index': index,
              'needs.build.result': 'success', 'needs.publish-testpypi.result': 'success',
              "startsWith(github.ref, 'refs/tags/v')": True}
    assert [name for name in ('release', 'publish-testpypi', 'publish-pypi')
            if expression_value(workflow['jobs'][name]['if'], values)] == expected
    assert '--prerelease' in (ROOT / '.github/workflows/release.yml').read_text()


@pytest.mark.parametrize('cancelled', [False, True])
@pytest.mark.parametrize(('event', 'index', 'expected'), [
    ('push', 'none', ['release']),
    ('workflow_dispatch', 'none', []),
    ('workflow_dispatch', 'testpypi', ['publish-testpypi']),
    ('workflow_dispatch', 'pypi', ['publish-testpypi', 'publish-pypi']),
])
def test_skipped_optional_ancestor_and_cancellation(workflow, event, index, expected, cancelled):
    context = {
        'ancestor_skipped': True, '!cancelled()': not cancelled,
        'github.event_name': event, 'inputs.package_index': index,
        'needs.build.result': 'success', 'needs.publish-testpypi.result': 'success',
        "startsWith(github.ref, 'refs/tags/v')": True,
    }
    destinations = ('release', 'publish-testpypi', 'publish-pypi')
    selected = [name for name in destinations if expression_value(workflow['jobs'][name]['if'], context)]
    assert selected == ([] if cancelled else expected)
