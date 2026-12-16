"""D2-05 (C-15): legacy serve write endpoints are disabled by default and need
explicit --enable-write + bearer token + workspace restriction."""
from __future__ import annotations

import http.client
import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from rpe_harness import server as server_module
from rpe_harness.runtime import HarnessRuntime
from rpe_harness.server import HarnessHandler, create_server

TOKEN = 'w' * 40


def _http(address, method, path, payload=None, *, headers=None):
    connection = http.client.HTTPConnection(*address, timeout=3)
    body = json.dumps(payload) if payload is not None else None
    fields = {'Content-Type': 'application/json'} if payload is not None else {}
    fields.update(headers or {})
    connection.request(method, path, body, fields)
    response = connection.getresponse()
    data = json.loads(response.read())
    connection.close()
    return response.status, data


@pytest.fixture
def default_server(tmp_path):
    runtime = HarnessRuntime(db_path=tmp_path / 'runs.sqlite')
    server = create_server(runtime, port=0, request_timeout=1)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address, runtime
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_serve_write_endpoints_are_disabled_by_default(default_server):
    address, runtime = default_server
    record, _ = runtime.store.claim_event('http', 'pending', {'event_id': 'pending'})
    cases = [
        ('/run', {'event_id': 'x'}),
        ('/events', {'event_id': 'x'}),
        ('/reload', {}),
        ('/skills/state', {'skill_id': 'builtin/csv-deduplicate', 'enabled': False}),
        ('/usage', {'skill_id': 'builtin/csv-deduplicate', 'success': True}),
        ('/intent/prepare', {'workspace': str(Path(runtime.store.path).parent)}),
        (f"/runs/{record['run_id']}/cancel", {}),
    ]
    for path, payload in cases:
        status, result = _http(address, 'POST', path, payload)
        assert status == 403, (path, status, result)
        assert 'disabled' in result['error'].lower()
    assert runtime.store.get(record['run_id'])['status'] == 'received'
    assert runtime.router.skills['builtin/csv-deduplicate'].enabled is True
    assert runtime.store.usage() == {}


def test_enabled_write_requires_bearer_token_and_works_with_one(tmp_path):
    runtime = HarnessRuntime(db_path=tmp_path / 'runs.sqlite')
    record, _ = runtime.store.claim_event('http', 'pending', {'event_id': 'pending'})
    server = create_server(runtime, port=0, request_timeout=1, enable_write=True,
                           write_token=TOKEN, workspace=str(tmp_path))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    address = server.server_address
    try:
        for headers in ({}, {'Authorization': 'Bearer ' + 'x' * 40}):
            status, result = _http(address, 'POST', '/usage',
                                   {'skill_id': 'builtin/csv-deduplicate', 'success': True},
                                   headers=headers)
            assert status == 401, (headers, status, result)
            status, _ = _http(address, 'POST', '/reload', {}, headers=headers)
            assert status == 401
        auth = {'Authorization': 'Bearer ' + TOKEN}
        status, _ = _http(address, 'POST', '/usage',
                          {'skill_id': 'builtin/csv-deduplicate', 'success': True}, headers=auth)
        assert status == 200
        assert _http(address, 'POST', '/reload', {}, headers=auth)[0] == 200
        assert _http(address, 'POST', '/skills/state',
                     {'skill_id': 'builtin/csv-deduplicate', 'enabled': False}, headers=auth)[0] == 200
        status, result = _http(address, 'POST', f"/runs/{record['run_id']}/cancel", {}, headers=auth)
        assert status == 200 and result['status'] == 'cancelled'
        assert _http(address, 'POST', '/run', {'event_id': 'x'}, headers=auth)[0] in (400, 403, 422)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_enabled_write_restricts_writes_to_configured_workspace(tmp_path):
    runtime = HarnessRuntime(db_path=tmp_path / 'runs.sqlite')
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    outside = tmp_path / 'outside'
    outside.mkdir()
    server = create_server(runtime, port=0, request_timeout=1, enable_write=True,
                           write_token=TOKEN, workspace=str(workspace))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    address = server.server_address
    auth = {'Authorization': 'Bearer ' + TOKEN}
    try:
        # /intent/prepare writing state for a different workspace is denied.
        status, result = _http(address, 'POST', '/intent/prepare', {
            'workspace': str(outside), 'session_id': 's', 'source_ref': 'r',
            'extracted': {'goal': 'normalize', 'capability': 'json.normalize',
                          'constraints': [], 'execution': {}},
        }, headers=auth)
        assert status == 403, result
        # /run and /events with execution paths outside the workspace are denied.
        for path in ('/run', '/events'):
            status, result = _http(address, 'POST', path, {
                'event_id': 'outside-' + path,
                'execution': {'input_path': str(outside / 'in.csv'),
                              'output_path': str(outside / 'out.csv')},
            }, headers=auth)
            assert status == 403, (path, result)
        assert runtime.store.list() == []
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_enable_write_requires_token_and_workspace():
    runtime = HarnessRuntime(db_path=Path('/tmp') / 'never-created-d2.sqlite')
    with pytest.raises(ValueError):
        create_server(runtime, port=0, enable_write=True)
    with pytest.raises(ValueError):
        create_server(runtime, port=0, enable_write=True, write_token=TOKEN)
    with pytest.raises(ValueError):
        create_server(runtime, port=0, enable_write=True, write_token=TOKEN,
                      workspace='/definitely/not/a/workspace/d2')
    with pytest.raises(ValueError):
        create_server(runtime, port=0, enable_write=True, write_token=TOKEN,
                      workspace='/tmp')
    # Do not leave the never-opened DB behind; HarnessRuntime may have created it.
    Path('/tmp/never-created-d2.sqlite').unlink(missing_ok=True)


def test_write_token_file_must_be_private_regular_and_not_symlink(tmp_path):
    token_file = tmp_path / 'write-token'
    token_file.write_text(TOKEN)
    os.chmod(token_file, 0o600)
    assert server_module.read_write_token_file(token_file) == TOKEN
    os.chmod(token_file, 0o644)
    with pytest.raises(ValueError):
        server_module.read_write_token_file(token_file)
    os.chmod(token_file, 0o600)
    link = tmp_path / 'link'
    link.symlink_to(token_file)
    with pytest.raises(ValueError):
        server_module.read_write_token_file(link)


def test_server_cli_requires_explicit_enable_write_token_and_workspace(tmp_path, monkeypatch):
    # Missing --workspace/token with --enable-write must fail before serving.
    with pytest.raises(SystemExit):
        server_module.main(['--db', str(tmp_path / 'cli.sqlite'), '--enable-write'])
    token_file = tmp_path / 'token'
    token_file.write_text(TOKEN)
    os.chmod(token_file, 0o600)
    with pytest.raises(SystemExit):
        server_module.main(['--db', str(tmp_path / 'cli.sqlite'), '--enable-write',
                            '--write-token-file', str(token_file)])
    with pytest.raises(SystemExit):
        server_module.main(['--db', str(tmp_path / 'cli.sqlite'), '--enable-write',
                            '--workspace', str(tmp_path)])
