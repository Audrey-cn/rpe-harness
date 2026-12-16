"""D2-03 (C-12/C-18): inbox approvals require an owner-matched, paired session;
no pairing/code and even HTTP+CSRF alone can never approve."""
from __future__ import annotations

import json
import os
import stat
import threading
import time
from http.client import HTTPConnection
from pathlib import Path
from types import SimpleNamespace

import pytest

from rpe_harness import inbox
from rpe_harness.host_api import HostAPI
from rpe_harness.inbox import InboxHTTPServer, list_pending
from rpe_harness.mcp_server import StdioMCPServer


def _seed(tmp_path: Path, owner: str = 'alice', out_name: str = 'out.json') -> tuple[Path, dict]:
    db = tmp_path / 'runs.sqlite'
    src = tmp_path / 'input.json'
    src.write_text('{ "hello" : [1, 2] }\n', encoding='utf-8')
    mcp = StdioMCPServer(db_path=db, owner=owner, session_id='s1', workspace=tmp_path)
    res = mcp.handle_message({
        'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
        'params': {'name': 'rpe_start_task', 'arguments': {
            'task': f'Normalize input.json to {out_name}, minify and preserve all values.',
            'draft': {
                'capability': 'json.normalize', 'constraints': [],
                'execution': {'input_path': 'input.json', 'output_path': out_name, 'style': 'minify'},
                'requirements': [
                    {'text': 'Normalize', 'quote': 'Normalize', 'fields': ['/capability']},
                    {'text': 'Input', 'quote': 'input.json', 'fields': ['/execution/input_path']},
                    {'text': 'Output', 'quote': out_name, 'fields': ['/execution/output_path']},
                    {'text': 'Minify', 'quote': 'minify', 'fields': ['/execution/style']},
                    {'text': 'No extra', 'quote': None, 'fields': ['/constraints']},
                ],
                'unresolved': [],
            },
        }},
    })
    return db, res['result']['structuredContent']


class _Server:
    def __init__(self, tmp_path, *, owner='alice', **kwargs):
        self.db, self.op = _seed(tmp_path, owner=owner, out_name=f'{owner}.json')
        self.api = HostAPI(self.db)
        self.server = InboxHTTPServer(('127.0.0.1', 0), self.api, owner=owner, **kwargs)
        self.port = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def pair(self, code=None):
        code = code if code is not None else self.server.auth.issue_pairing_code()
        conn = HTTPConnection('127.0.0.1', self.port, timeout=10)
        conn.request('POST', '/api/pair', body=json.dumps({'code': code}),
                     headers={'Content-Type': 'application/json'})
        response = conn.getresponse()
        body = json.loads(response.read().decode('utf-8'))
        cookie = response.getheader('Set-Cookie') or ''
        conn.close()
        return response.status, body, cookie

    def request(self, method, path, *, body=None, headers=None, cookie=None, csrf=None):
        headers = dict(headers or {})
        if body is not None:
            headers.setdefault('Content-Type', 'application/json')
        if cookie:
            headers['Cookie'] = cookie
        if csrf:
            headers['X-RPE-CSRF'] = csrf
        conn = HTTPConnection('127.0.0.1', self.port, timeout=10)
        conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers)
        response = conn.getresponse()
        raw = response.read().decode('utf-8')
        status = response.status
        set_cookie = response.getheader('Set-Cookie')
        conn.close()
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = raw
        return status, parsed, set_cookie


def _cookie_value(set_cookie: str) -> str:
    return set_cookie.split(';', 1)[0]


def test_owner_filter_rejects_body_owner_mismatch_alice_cannot_approve_bob(tmp_path):
    # Bob's operation exists in the same DB; Alice's inbox is scoped to alice.
    alice = _Server(tmp_path, owner='alice')
    try:
        bob_op = alice.api.start_task({
            'raw': 'Normalize input.json to bob.json, minify and preserve all values.',
            'draft': {
                'capability': 'json.normalize', 'constraints': [],
                'execution': {'input_path': 'input.json', 'output_path': 'bob.json', 'style': 'minify'},
                'requirements': [
                    {'text': 'Normalize', 'quote': 'Normalize', 'fields': ['/capability']},
                    {'text': 'Input', 'quote': 'input.json', 'fields': ['/execution/input_path']},
                    {'text': 'Output', 'quote': 'bob.json', 'fields': ['/execution/output_path']},
                    {'text': 'Minify', 'quote': 'minify', 'fields': ['/execution/style']},
                    {'text': 'No extra', 'quote': None, 'fields': ['/constraints']},
                ],
                'unresolved': [],
            },
        }, {'owner': 'bob', 'session_id': 'bob-s', 'workspace': str(tmp_path)})
        assert bob_op['status'] == 'awaiting_confirmation'
        status, body, set_cookie = alice.pair()
        assert status == 200, body
        cookie, csrf = _cookie_value(set_cookie), body['csrf_token']
        # Alice (or any paired browser) supplies Bob's owner in the body.
        denied, response, _ = alice.request(
            'POST', '/api/approve',
            body={'operation_id': bob_op['operation_id'], 'owner': 'bob',
                  'digest': bob_op['digest'], 'generation': bob_op['generation']},
            cookie=cookie, csrf=csrf)
        assert denied == 403, response
        assert not (tmp_path / 'bob.json').exists()
        assert list_pending(alice.api, owner='bob')[0]['operation_id'] == bob_op['operation_id']
        # Even cancel is scoped by the owner filter.
        denied_cancel, _, _ = alice.request(
            'POST', '/api/cancel',
            body={'operation_id': bob_op['operation_id'], 'owner': 'bob',
                  'generation': bob_op['generation']},
            cookie=cookie, csrf=csrf)
        assert denied_cancel == 403
        assert list_pending(alice.api, owner='bob')[0]['operation_id'] == bob_op['operation_id']
    finally:
        alice.close()


def test_unpaired_get_never_exposes_csrf_or_pending_and_unpaired_posts_are_denied(tmp_path):
    srv = _Server(tmp_path, owner='alice')
    try:
        code = srv.server.auth.issue_pairing_code()
        status, page, _ = srv.request('GET', '/')
        assert status in (200, 401, 403)
        if isinstance(page, str):
            assert code not in page
            assert 'X-RPE-CSRF' not in page
            assert srv.op['operation_id'] not in page
        pending_status, pending, _ = srv.request('GET', '/api/pending')
        assert pending_status in (401, 403)
        assert srv.op['operation_id'] not in json.dumps(pending)
        assert code not in json.dumps(pending)
        # HTTP/CSRF alone (same-UID attacker scraping endpoints) cannot approve.
        payload = {'operation_id': srv.op['operation_id'], 'owner': 'alice',
                   'digest': srv.op['digest'], 'generation': srv.op['generation']}
        for headers in ({}, {'X-RPE-CSRF': 'guessed'}, {'X-RPE-CSRF': code}):
            post_status, _, _ = srv.request('POST', '/api/approve', body=payload, headers=headers)
            assert post_status in (401, 403)
        assert not (tmp_path / 'alice.json').exists()
        assert list_pending(srv.api, owner='alice')
    finally:
        srv.close()


def test_pairing_code_is_one_time_expiring_attempt_limited_and_rate_limited(tmp_path):
    srv = _Server(tmp_path, owner='alice', max_attempts=3, rate_limit=2, rate_window=60.0)
    try:
        code = srv.server.auth.issue_pairing_code()
        # Rate limit: attempts beyond the window budget are rejected with 429.
        for _ in range(2):
            status, _, _ = srv.pair('wrong-code')
            assert status == 403
        rate_limited, _, _ = srv.pair(code)
        assert rate_limited == 429
        # A fresh code after waiting (injected clock) can pair once only.
        now = time.monotonic() + 120
        srv.server.auth.clock = lambda: now
        fresh = srv.server.auth.issue_pairing_code()
        status, body, set_cookie = srv.pair(fresh)
        assert status == 200 and body['status'] == 'paired' and set_cookie
        replay, _, _ = srv.pair(fresh)
        assert replay == 403
        # Attempt cap invalidates the code before its TTL.
        capped = srv.server.auth.issue_pairing_code()
        srv.server.auth.clock = lambda: now + 0
        srv.server.auth.rate_limit = 10
        # Reset rate budget by advancing the clock.
        now += 120
        for _ in range(3):
            status, _, _ = srv.pair('bad')
            assert status == 403
        even_correct, _, _ = srv.pair(capped)
        assert even_correct == 403
        # Expiry: code expires after its short TTL.
        expiring = srv.server.auth.issue_pairing_code()
        now += 600
        expired, _, _ = srv.pair(expiring)
        assert expired == 403
    finally:
        srv.close()


def test_session_cookie_and_csrf_required_for_paired_post(tmp_path):
    srv = _Server(tmp_path, owner='alice')
    try:
        status, body, set_cookie = srv.pair()
        assert status == 200
        cookie, csrf = _cookie_value(set_cookie), body['csrf_token']
        payload = {'operation_id': srv.op['operation_id'], 'owner': 'alice',
                   'digest': srv.op['digest'], 'generation': srv.op['generation']}
        # Cookie without matching CSRF is forbidden.
        no_csrf, _, _ = srv.request('POST', '/api/approve', body=payload, cookie=cookie)
        assert no_csrf == 403
        # CSRF without session cookie is forbidden.
        no_cookie, _, _ = srv.request('POST', '/api/approve', body=payload, csrf=csrf)
        assert no_cookie in (401, 403)
        assert not (tmp_path / 'alice.json').exists()
        # Paired session works for GET / and /api/pending.
        status, page, _ = srv.request('GET', '/', cookie=cookie)
        assert status == 200 and csrf in page and 'Local Approval Inbox' in page
        status, pending, _ = srv.request('GET', '/api/pending', cookie=cookie)
        assert status == 200 and pending['pending'][0]['operation_id'] == srv.op['operation_id']
        # Paired session + CSRF approves and executes.
        ok, result, _ = srv.request('POST', '/api/approve', body=payload, cookie=cookie, csrf=csrf)
        assert ok == 200 and result['status'] == 'succeeded'
        assert (tmp_path / 'alice.json').exists()
    finally:
        srv.close()


def test_headless_without_credential_refuses_to_start_and_rejects_approval(tmp_path, capsys):
    args = SimpleNamespace(db=str(tmp_path / 'runs.sqlite'), owner='alice', json=False,
                           web=True, host='127.0.0.1', port=0, allow_headless=True,
                           pairing_file=None, experimental_token_file=None, pairing_ttl=120.0)
    assert inbox.dispatch_inbox(args) == 2
    out = capsys.readouterr()
    assert 'pair' in (out.out + out.err).lower() or 'headless' in (out.out + out.err).lower()
    # A server with no issued pairing code cannot be paired or approve anything.
    db, op = _seed(tmp_path, owner='alice', out_name='headless.json')
    server = InboxHTTPServer(('127.0.0.1', 0), HostAPI(db), owner='alice')
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        conn = HTTPConnection('127.0.0.1', server.server_port, timeout=10)
        conn.request('POST', '/api/pair', body=json.dumps({'code': 'anything'}),
                     headers={'Content-Type': 'application/json'})
        response = conn.getresponse()
        assert response.status == 403
        response.read()
        conn.request('POST', '/api/approve', body=json.dumps({
            'operation_id': op['operation_id'], 'owner': 'alice',
            'digest': op['digest'], 'generation': op['generation']}),
            headers={'Content-Type': 'application/json'})
        response = conn.getresponse()
        assert response.status in (401, 403)
        response.read()
        conn.close()
        assert not (tmp_path / 'headless.json').exists()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_headless_with_preset_short_ttl_pairing_file_can_pair(tmp_path, monkeypatch, capsys):
    pair_file = tmp_path / 'pairing.code'
    pair_file.write_text('preset-pairing-code-0123456789')
    os.chmod(pair_file, 0o600)
    captured = {}

    class FakeServer:
        server_port = 18401

        def __init__(self, address, api, **kwargs):
            captured.update(kwargs)

        def serve_forever(self):
            raise KeyboardInterrupt

        def server_close(self):
            pass

    monkeypatch.setattr(inbox, 'InboxHTTPServer', FakeServer)
    args = SimpleNamespace(db=str(tmp_path / 'state.sqlite'), owner='alice', json=False,
                           web=True, host='127.0.0.1', port=18401, allow_headless=True,
                           pairing_file=str(pair_file), experimental_token_file=None,
                           pairing_ttl=120.0)
    assert inbox.dispatch_inbox(args) == 0
    out = capsys.readouterr()
    assert 'preset-pairing-code-0123456789' not in out.out + out.err
    assert captured.get('pairing_code') == 'preset-pairing-code-0123456789'
    assert 0 < captured.get('pairing_ttl', 0) <= 600
    # Non-TTY without --allow-headless refuses to start.
    args.allow_headless = False
    assert inbox.dispatch_inbox(args) != 0
    if os.name == 'nt':
        return
    # A world-readable pairing file is refused (fail closed).
    os.chmod(pair_file, 0o644)
    assert inbox.dispatch_inbox(args) == 2


def test_experimental_token_is_not_trusted_human_confirmation(tmp_path):
    srv = _Server(tmp_path, owner='alice', experimental_token='e' * 32)
    try:
        payload = {'operation_id': srv.op['operation_id'], 'owner': 'alice',
                   'digest': srv.op['digest'], 'generation': srv.op['generation']}
        denied, _, _ = srv.request('POST', '/api/approve', body=payload,
                                   headers={'Authorization': 'Bearer ' + 'x' * 32})
        assert denied in (401, 403)
        assert not (tmp_path / 'alice.json').exists()
        status, result, _ = srv.request('POST', '/api/approve', body=payload,
                                        headers={'Authorization': 'Bearer ' + 'e' * 32})
        assert status == 200 and result['status'] == 'succeeded'
        assert result.get('trusted_human_confirmation') is False
        assert result.get('experimental_auth') is True
        confirmation = srv.api.show_task(srv.op['operation_id'], 'alice')['confirmation_id']
        with srv.api._connect() as db:
            row = db.execute('SELECT document FROM rpe_confirmations WHERE confirmation_id=?',
                             (confirmation,)).fetchone()
        assert json.loads(bytes(row[0]))['actor'] == 'local-inbox-experimental-token'
    finally:
        srv.close()


@pytest.mark.skipif(os.name == 'nt', reason='POSIX mode bits and symlinks')
def test_private_secret_file_helper_rejects_bad_permissions_and_symlinks(tmp_path):
    secret = tmp_path / 'token'
    secret.write_text('s' * 32)
    os.chmod(secret, 0o600)
    assert inbox.read_private_secret_file(secret, min_length=16) == 's' * 32
    os.chmod(secret, 0o644)
    with pytest.raises(ValueError):
        inbox.read_private_secret_file(secret, min_length=16)
    os.chmod(secret, 0o600)
    link = tmp_path / 'link'
    link.symlink_to(secret)
    with pytest.raises(ValueError):
        inbox.read_private_secret_file(link, min_length=16)
    assert stat.S_IMODE(os.lstat(secret).st_mode) == 0o600
