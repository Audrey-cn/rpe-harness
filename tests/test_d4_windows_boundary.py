"""D4-05: Windows is a fail-closed 2.5 branch for evolution/assets — the verbs
declare `unsupported`, run nothing and create nothing, while the built-in
contracts and honest sandbox capabilities stay available."""
from __future__ import annotations

import json
from types import SimpleNamespace

from rpe_harness import platform_support
from rpe_harness.assets.cli import handle_assets
from rpe_harness.cli import main
from rpe_harness.host_api import HostAPI


def test_posix_host_reports_supported():
    assert platform_support.is_windows() is False
    assert platform_support.unsupported_evolution_assets() is None
    assert HostAPI.capabilities()['evolution_assets'] == {'status': 'supported'}


def test_windows_evolution_verbs_declare_unsupported_and_run_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(platform_support, 'is_windows', lambda: True)
    declaration = platform_support.unsupported_evolution_assets()
    assert declaration == {'status': 'unsupported', 'error_code': 'unsupported_platform',
                           'reason': 'evolution and assets are POSIX-only in 2.5; '
                                     'built-in contracts remain available on Windows'}
    db = tmp_path / 'state.sqlite'
    assert main(['evolution', 'list', '--db', str(db)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload['status'] == 'unsupported'
    assert payload['error_code'] == 'unsupported_platform'
    assert not db.exists(), 'an unsupported evolution verb must not create a database'
    assert not list(tmp_path.iterdir())


def test_windows_assets_verbs_declare_unsupported(monkeypatch):
    monkeypatch.setattr(platform_support, 'is_windows', lambda: True)
    assert handle_assets(SimpleNamespace(assets_command='import'))['status'] == 'unsupported'
    assert handle_assets(SimpleNamespace(assets_command='registry-build'))['status'] == 'unsupported'


def test_windows_capabilities_declare_the_boundary(monkeypatch):
    monkeypatch.setattr(platform_support, 'is_windows', lambda: True)
    capabilities = HostAPI.capabilities()
    assert capabilities['evolution_assets'] == {
        'status': 'unsupported', 'error_code': 'unsupported_platform',
        'reason': 'evolution and assets are POSIX-only in 2.5; '
                  'built-in contracts remain available on Windows'}
    # The sandbox declaration stays honest and untouched by the platform gate.
    from rpe_harness.evolution.sandbox import sandbox_capabilities
    assert capabilities['sandbox_capabilities'] == sandbox_capabilities()
    assert capabilities['contracts']
