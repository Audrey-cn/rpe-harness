"""Installable example ContractPlugin package in an isolated venv (D5-02).

The test stays offline: a stdlib wheel is built from the example pyproject and
unpacked into a fresh no-pip venv's site-packages, while the core ``rpe_harness``
source is exposed through a ``.pth`` file (equivalent to installing the core
wheel; the real ``pip install ./examples/contract-plugin-package`` path was
verified separately). A second broken distribution exercises
``plugin_load_errors`` in the same isolated interpreter.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tomllib
import venv
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / 'examples' / 'contract-plugin-package'


def _normalize_dist(name: str) -> str:
    return re.sub(r'[-_.]+', '_', name)


def _wheel_record_line(name: str, data: bytes) -> str:
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b'=').decode()
    return f'{name},sha256={digest},{len(data)}'


def build_example_wheel(out_dir: Path) -> Path:
    """Build a pure-python wheel from the example pyproject using only stdlib.

    Mirrors ``pip install``'s wheel layout (package files + dist-info entry
    points) so the discovery test stays offline and fast in CI. The build
    backend and source tree are asserted from the example's own pyproject.toml.
    """
    config = tomllib.loads((EXAMPLE / 'pyproject.toml').read_text(encoding='utf-8'))
    assert config['build-system']['build-backend'] == 'hatchling.build'
    project = config['project']
    entry_groups = project['entry-points']
    assert list(entry_groups) == ['rpe_harness.contracts']
    packages = config['tool']['hatch']['build']['targets']['wheel']['packages']
    assert packages == ['src/rpe_contract_example']
    dist_name = _normalize_dist(project['name'])
    version = project['version']
    dist_info = f'{dist_name}-{version}.dist-info'
    files: dict[str, bytes] = {}
    for package in packages:
        package_dir = EXAMPLE / package
        parts = Path(package).parts
        wheel_base = Path(*parts[1:]) if parts and parts[0] == 'src' else Path(package)
        for path in sorted(package_dir.rglob('*')):
            if path.is_file() and '__pycache__' not in path.parts:
                files[(wheel_base / path.relative_to(package_dir)).as_posix()] = path.read_bytes()
    assert 'rpe_contract_example/plugin.py' in files
    lines = ['[rpe_harness.contracts]']
    for name, target in entry_groups['rpe_harness.contracts'].items():
        lines.append(f'{name} = {target}')
    files[f'{dist_info}/METADATA'] = (
        f'Metadata-Version: 2.1\nName: {project["name"]}\nVersion: {version}\n'
        f'Requires-Python: {project["requires-python"]}\n'
    ).encode('utf-8')
    files[f'{dist_info}/WHEEL'] = (
        'Wheel-Version: 1.0\nGenerator: contract-plugin-package-test\n'
        'Root-Is-Purelib: true\nTag: py3-none-any\n'
    ).encode('utf-8')
    files[f'{dist_info}/entry_points.txt'] = ('\n'.join(lines) + '\n').encode('utf-8')
    record = [_wheel_record_line(name, data) for name, data in files.items()]
    record.append(f'{dist_info}/RECORD,,')
    files[f'{dist_info}/RECORD'] = ('\n'.join(record) + '\n').encode('utf-8')
    out_dir.mkdir(parents=True, exist_ok=True)
    wheel_path = out_dir / f'{dist_name}-{version}-py3-none-any.whl'
    with zipfile.ZipFile(wheel_path, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return wheel_path


def install_broken_plugin(purelib: Path) -> None:
    package = purelib / 'rpe_contract_broken'
    package.mkdir(parents=True, exist_ok=True)
    (package / '__init__.py').write_text(
        "raise RuntimeError('example broken plugin import')\n", encoding='utf-8')
    dist_info = purelib / 'rpe_contract_broken-0.1.0.dist-info'
    dist_info.mkdir(parents=True, exist_ok=True)
    (dist_info / 'METADATA').write_text(
        'Metadata-Version: 2.1\nName: rpe-contract-broken\nVersion: 0.1.0\n', encoding='utf-8')
    (dist_info / 'entry_points.txt').write_text(
        '[rpe_harness.contracts]\nbroken-example = rpe_contract_broken:PLUGIN\n',
        encoding='utf-8')


def clean_environment() -> dict[str, str]:
    env = {key: value for key, value in os.environ.items()
           if key not in {'PYTHONPATH', 'PYTHONHOME', 'PYTHONSTARTUP', 'VIRTUAL_ENV',
                          'PYTEST_CURRENT_TEST'}}
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    env['PYTHONNOUSERSITE'] = '1'
    return env


def isolated_venv(root: Path) -> tuple[Path, Path]:
    venv_root = root / 'venv'
    venv.EnvBuilder(with_pip=False, symlinks=os.name != 'nt', clear=True).create(venv_root)
    if os.name == 'nt':
        python = venv_root / 'Scripts' / 'python.exe'
        purelib = venv_root / 'Lib' / 'site-packages'
    else:
        python = venv_root / 'bin' / 'python'
        purelib = (venv_root / 'lib'
                   / f'python{sys.version_info.major}.{sys.version_info.minor}' / 'site-packages')
    (purelib / 'rpe_harness_source.pth').write_text(str(ROOT / 'src') + '\n', encoding='utf-8')
    return python, purelib


ISOLATED_SCRIPT = r'''
import json, sys
from pathlib import Path
import rpe_harness
from rpe_harness.host_api import HostAPI
from rpe_harness.mcp_server import StdioMCPServer
from rpe_harness.runtime import HarnessRuntime

root = Path(sys.argv[1]).resolve()
assert rpe_harness.__file__.endswith('src/rpe_harness/__init__.py'), rpe_harness.__file__
caps = HostAPI.capabilities()
assert 'example.uppercase' in caps['contracts'], caps['contracts']
assert caps['contract_readiness']['example.uppercase'] == {'status': 'ready'}, caps['contract_readiness']
meta = caps['contract_metadata']['example.uppercase']
assert meta['input_formats'] == ['txt']
assert meta['constraints'] == ['preserve_order', 'preserve_original']
assert meta['contract_version'] == 1
assert meta['option_keys'] == ['case'] and meta['schema_status'] == 'available'
assert meta['required_execution'] == ['input_path', 'output_path', 'case']
assert meta['execution_fields'] == ['input_path', 'output_path', 'case']
schema = caps['contract_schemas']['example.uppercase']
assert schema['required'] == ['input_path', 'output_path', 'case']
assert schema['additionalProperties'] is False
assert schema['properties']['case']['enum'] == ['upper', 'lower']
errors = caps['plugin_load_errors']
assert {'entry_point': 'broken-example',
        'error': 'RuntimeError: example broken plugin import'} in errors, errors
assert len(errors) == 1, errors

server = StdioMCPServer(db_path=root / 'mcp.sqlite', owner='alice', workspace=root)
listed = server.handle_message({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
draft = next(t for t in listed['result']['tools']
             if t['name'] == 'rpe_start_task')['inputSchema']['properties']['draft']
branches = {b['properties']['capability']['const']: b for b in draft['oneOf']}
assert 'example.uppercase' in branches
assert branches['example.uppercase']['properties']['execution'] == schema
called = server.handle_message({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
                                'params': {'name': 'rpe_capabilities', 'arguments': {}}})
payload = called['result']['structuredContent']
assert payload['contract_metadata']['example.uppercase'] == meta
assert payload['plugin_load_errors'] == errors

workspace = root / 'workspace'
workspace.mkdir()
(workspace / 'notes.txt').write_text('Hello RPE\n', encoding='utf-8')
result = HarnessRuntime(db_path=root / 'runs.sqlite').run({
    'schema_version': 2, 'event_id': 'isolated-example-1',
    'capability': 'example.uppercase',
    'goal': 'Uppercase the example input',
    'constraints': ['preserve_original'],
    'execution': {'input_path': str(workspace / 'notes.txt'),
                  'output_path': str(workspace / 'notes.upper.txt'),
                  'case': 'upper'},
})
assert result['status'] == 'succeeded', result
assert result['verification']['passed'] is True
assert (workspace / 'notes.upper.txt').read_text(encoding='utf-8') == 'HELLO RPE\n'
assert (workspace / 'notes.txt').read_text(encoding='utf-8') == 'Hello RPE\n'
print(json.dumps({'plugin': 'example.uppercase', 'status': result['status'],
                  'load_errors': errors}))
'''


def test_example_wheel_installs_and_is_discovered_with_load_errors(tmp_path: Path):
    wheel = build_example_wheel(tmp_path / 'dist')
    python, purelib = isolated_venv(tmp_path)
    with zipfile.ZipFile(wheel) as archive:
        archive.extractall(purelib)
    install_broken_plugin(purelib)
    workdir = tmp_path / 'work'
    workdir.mkdir()
    result = subprocess.run(
        [str(python), '-B', '-c', ISOLATED_SCRIPT, str(tmp_path)],
        cwd=workdir, env=clean_environment(), capture_output=True, text=True, timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    summary = json.loads(result.stdout.strip().splitlines()[-1])
    assert summary == {
        'plugin': 'example.uppercase',
        'status': 'succeeded',
        'load_errors': [{'entry_point': 'broken-example',
                         'error': 'RuntimeError: example broken plugin import'}],
    }


def test_example_package_own_tests_pass():
    env = {**clean_environment(),
           'PYTHONPATH': os.pathsep.join([str(EXAMPLE / 'src'), str(ROOT / 'src')])}
    result = subprocess.run(
        [sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider',
         str(EXAMPLE / 'tests' / 'test_plugin.py')],
        cwd=EXAMPLE, env=env, capture_output=True, text=True, timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert '3 passed' in result.stdout, result.stdout
