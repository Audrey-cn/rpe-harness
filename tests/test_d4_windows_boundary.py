"""D4-06 Windows A branch: evolution/assets are supported on every host.

The 2.5 B branch was fail-closed unsupported on Windows (D4-05). The A branch
implements handle-level validation and expands Windows CI; these tests verify
that the capability declaration and verb dispatch no longer short-circuit.
"""
from __future__ import annotations

import hashlib
import json

from rpe_harness import platform_support
from rpe_harness.cli import main
from rpe_harness.host_api import HostAPI


def test_evolution_assets_declared_supported(monkeypatch):
    assert platform_support.unsupported_evolution_assets() is None
    assert platform_support.evolution_assets_status() == {'status': 'supported'}
    assert HostAPI.capabilities()['evolution_assets'] == {'status': 'supported'}
    monkeypatch.setattr(platform_support, 'is_windows', lambda: True)
    assert platform_support.unsupported_evolution_assets() is None
    assert platform_support.evolution_assets_status() == {'status': 'supported'}
    capabilities = HostAPI.capabilities()
    assert capabilities['evolution_assets'] == {'status': 'supported'}
    # The sandbox declaration stays honest and untouched by the platform boundary.
    from rpe_harness.evolution.sandbox import sandbox_capabilities
    assert capabilities['sandbox_capabilities'] == sandbox_capabilities()
    assert capabilities['contracts']


def test_windows_evolution_verb_runs(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(platform_support, 'is_windows', lambda: True)
    db = tmp_path / 'state.sqlite'
    assert main(['evolution', 'list', '--db', str(db)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == {'proposals': []}
    assert db.exists()


def test_windows_assets_verb_runs(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(platform_support, 'is_windows', lambda: True)
    package = tmp_path / 'package'
    package.mkdir()
    content = b'print("inert")\n'
    manifest = {
        'schema_version': 'rpe.capability-package/v1', 'name': 'local/csv',
        'component': 'executor', 'kind': 'csv_executor',
        'contract': {'capability': 'tabular.deduplicate', 'version': 1, 'input_format': 'csv'},
        'entrypoint': 'prepare', 'content_file': 'executor.py',
        'content_sha256': hashlib.sha256(content).hexdigest(), 'parents': [],
        'dependencies': [], 'resources': {'network': False, 'subprocess': False},
        'provenance': {'creator': 'test'},
    }
    (package / 'manifest.json').write_text(json.dumps(manifest))
    (package / 'executor.py').write_bytes(content)
    assert main(['assets', 'inspect', '--package', str(package)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload['compatible'] is True and payload['executable'] is False
