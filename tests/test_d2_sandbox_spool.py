"""D2-02 (C-11): Hermes sandbox cannot write the authority ledger; only a bounded
observation spool crosses the boundary and the parent ingests it strictly."""
from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from rpe_harness.integrations.hermes import HostEventStore, ingest_host_spool
from rpe_harness.integrations.hermes_session import sandbox_profile


def _spool_line(event_id, kind, metadata, *, extra=None, v=1):
    line = {'v': v, 'id': event_id, 'kind': kind, 'source_event_id': None,
            'received_at': 1000.0, 'metadata': metadata}
    if extra:
        line.update(extra)
    return json.dumps(line, ensure_ascii=False)


def test_sandbox_profile_removes_database_from_writable_roots(tmp_path):
    state = tmp_path / 'state'
    state.mkdir()
    db = state / 'runs.sqlite'
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    session = tmp_path / 'session'
    session.mkdir()
    sqlite3.connect(db).close()
    profile = sandbox_profile([session, workspace], Path('/Users/example/.hermes'), database=db)
    # Writable allow list must not include the database or its sibling files.
    allow_line = next(line for line in profile.splitlines() if line.startswith('(deny file-write* (require-not'))
    assert str(db.resolve()) not in allow_line
    assert str(db.resolve()) + '-wal' not in allow_line
    assert str((state / '.runs.sqlite.leases').resolve()) not in allow_line
    # Explicit write denies cover the database and its SQLite siblings.
    for suffix in ['', '-wal', '-shm', '-journal']:
        assert f'(literal "{db.resolve()}{suffix}")' in profile
    assert f'(subpath "{(state / ".runs.sqlite.leases").resolve()}")' in profile
    assert f'(subpath "{(state / ".runs.sqlite.operations").resolve()}")' in profile


@pytest.mark.skipif(sys.platform != 'darwin' or not Path('/usr/bin/sandbox-exec').exists(),
                    reason='requires real macOS sandbox-exec')
def test_sandbox_child_cannot_write_authority_database_or_siblings(tmp_path):
    from rpe_harness.host_api import HostAPI
    state = tmp_path / 'state'
    state.mkdir()
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    session = tmp_path / 'session'
    session.mkdir()
    spool_dir = session / 'spool'
    spool_dir.mkdir(mode=0o700)
    (workspace / 'input.json').write_text('{"a": 1}')
    db = state / 'runs.sqlite'
    api = HostAPI(db)
    leases = state / '.runs.sqlite.leases'
    leases.mkdir(mode=0o700)
    (leases / 'existing').write_bytes(b'lease')
    op = api.start_task({
        'raw': 'Normalize input.json to out.json, minify and preserve all values.',
        'draft': {
            'capability': 'json.normalize', 'constraints': [],
            'execution': {'input_path': 'input.json', 'output_path': 'out.json', 'style': 'minify'},
            'requirements': [
                {'text': 'Normalize', 'quote': 'Normalize', 'fields': ['/capability']},
                {'text': 'Input', 'quote': 'input.json', 'fields': ['/execution/input_path']},
                {'text': 'Output', 'quote': 'out.json', 'fields': ['/execution/output_path']},
                {'text': 'Minify', 'quote': 'minify', 'fields': ['/execution/style']},
                {'text': 'No extra', 'quote': None, 'fields': ['/constraints']},
            ],
            'unresolved': [],
        },
    }, {'owner': 'alice', 'session_id': 's', 'workspace': str(workspace)})
    assert op['status'] == 'awaiting_confirmation'
    profile = session / 'test.sb'
    profile.write_text(sandbox_profile([session, workspace], Path.home() / '.hermes', database=db))
    program = r'''
import json, os, sqlite3, sys
from pathlib import Path
db = Path(sys.argv[1])
spool = Path(sys.argv[2])
workspace = Path(sys.argv[3])
results = {}
for name, path in [('db', db), ('wal', Path(str(db)+'-wal')), ('shm', Path(str(db)+'-shm')),
                   ('journal', Path(str(db)+'-journal')),
                   ('leases', db.parent/('.runs.sqlite.leases')/'probe'),
                   ('lease_existing', db.parent/('.runs.sqlite.leases')/'existing')]:
    try:
        with open(path, 'ab') as handle:
            handle.write(b'x')
        results[name] = 'writable'
    except (PermissionError, FileNotFoundError):
        results[name] = 'denied'
try:
    connection = sqlite3.connect(db)
    connection.execute("INSERT INTO rpe_confirmations VALUES ('x','y','z')")
    connection.commit()
    results['sqlite'] = 'writable'
except (PermissionError, sqlite3.OperationalError):
    results['sqlite'] = 'denied'
try:
    (workspace/'allowed.txt').write_text('ok')
    results['workspace'] = 'writable'
except PermissionError:
    results['workspace'] = 'denied'
try:
    with open(spool/'events.jsonl', 'a') as handle:
        handle.write('{}\n')
    results['spool'] = 'writable'
except PermissionError:
    results['spool'] = 'denied'
print(json.dumps(results))
'''
    child = subprocess.run(
        ['/usr/bin/sandbox-exec', '-f', str(profile), sys.executable, '-B', '-c', program,
         str(db), str(spool_dir), str(workspace)],
        capture_output=True, text=True, timeout=20)
    assert child.returncode == 0, child.stderr
    results = json.loads(child.stdout)
    for key in ('db', 'wal', 'shm', 'journal', 'leases', 'lease_existing', 'sqlite'):
        assert results[key] == 'denied', (key, results)
    assert results['workspace'] == 'writable'
    assert results['spool'] == 'writable'


def _seed_authority_db(db):
    from rpe_harness.host_api import HostAPI
    workspace = db.parent / 'workspace'
    workspace.mkdir(exist_ok=True)
    (workspace / 'input.json').write_text('{"a":1}')
    api = HostAPI(db)
    op = api.start_task({
        'raw': 'Normalize input.json to out.json, minify and preserve all values.',
        'draft': {
            'capability': 'json.normalize', 'constraints': [],
            'execution': {'input_path': 'input.json', 'output_path': 'out.json', 'style': 'minify'},
            'requirements': [
                {'text': 'Normalize', 'quote': 'Normalize', 'fields': ['/capability']},
                {'text': 'Input', 'quote': 'input.json', 'fields': ['/execution/input_path']},
                {'text': 'Output', 'quote': 'out.json', 'fields': ['/execution/output_path']},
                {'text': 'Minify', 'quote': 'minify', 'fields': ['/execution/style']},
                {'text': 'No extra', 'quote': None, 'fields': ['/constraints']},
            ],
            'unresolved': [],
        },
    }, {'owner': 'alice', 'session_id': 's', 'workspace': str(workspace)})
    assert op['status'] == 'awaiting_confirmation'
    return api, op


def test_legitimate_observation_event_crosses_spool_and_is_ingested(tmp_path, monkeypatch):
    db = tmp_path / 'runs.sqlite'
    spool = tmp_path / 'spool' / 'events.jsonl'
    spool.parent.mkdir(mode=0o700)
    monkeypatch.setenv('RPE_HERMES_EVENT_SPOOL', str(spool))
    writer = HostEventStore(db)
    event = writer.record('post_api_request', {
        'session_id': 'sess-1', 'api_request_id': 'req-1', 'status': 'ok',
        'usage': {'total_tokens': 7, 'present_fields': ['total_tokens']},
    })
    assert spool.exists()
    assert event['ingest_event_id']
    result = ingest_host_spool(spool, db)
    assert result['accepted'] == 1 and result['rejected'] == 0
    rows = HostEventStore(db).list('sess-1')
    assert [row['kind'] for row in rows] == ['post_api_request']
    assert rows[0]['ingest_event_id'] == event['ingest_event_id']
    assert rows[0]['usage'] == {'total_tokens': 7, 'present_fields': ['total_tokens']}


def test_spool_injection_unknown_kind_and_authority_events_are_rejected(tmp_path):
    db = tmp_path / 'runs.sqlite'
    api, op = _seed_authority_db(db)
    spool = tmp_path / 'events.jsonl'
    event_id = uuid.uuid4().hex
    spool.write_text('\n'.join([
        _spool_line(event_id, 'rpe_confirmation', {'session_id': 's', 'operation_id': op['operation_id']}),
        _spool_line(uuid.uuid4().hex, 'rpe_approval', {'session_id': 's'}),
        _spool_line(uuid.uuid4().hex, 'rpe_state_transition', {'session_id': 's'}),
        _spool_line(uuid.uuid4().hex, 'not_a_real_kind', {'session_id': 's'}),
        'not json at all',
        '[1,2,3]',
    ]) + '\n')
    result = ingest_host_spool(spool, db)
    assert result['accepted'] == 0
    assert result['rejected'] == 6
    assert HostEventStore(db).list('s') == []
    with sqlite3.connect(db) as connection:
        assert connection.execute('SELECT count(*) FROM rpe_confirmations').fetchone()[0] == 0
    assert api.show_task(op['operation_id'], 'alice')['status'] == 'awaiting_confirmation'


@pytest.mark.parametrize('line', [
    # type confusion: kind/metadata/id/wrong primitive types and extra top-level fields
    json.dumps({'v': 1, 'id': uuid.uuid4().hex, 'kind': 7, 'source_event_id': None,
                'received_at': 1.0, 'metadata': {'session_id': 's'}}),
    json.dumps({'v': True, 'id': uuid.uuid4().hex, 'kind': 'post_api_request',
                'source_event_id': None, 'received_at': 1.0, 'metadata': {'session_id': 's'}}),
    json.dumps({'v': 1, 'id': 'not-hex', 'kind': 'post_api_request',
                'source_event_id': None, 'received_at': 1.0, 'metadata': {'session_id': 's'}}),
    json.dumps({'v': 1, 'id': uuid.uuid4().hex, 'kind': 'post_api_request',
                'source_event_id': 12, 'received_at': 1.0, 'metadata': {'session_id': 's'}}),
    json.dumps({'v': 1, 'id': uuid.uuid4().hex, 'kind': 'post_api_request',
                'source_event_id': None, 'received_at': True, 'metadata': {'session_id': 's'}}),
    json.dumps({'v': 1, 'id': uuid.uuid4().hex, 'kind': 'post_api_request',
                'source_event_id': None, 'received_at': 1.0, 'metadata': 'not-an-object'}),
    json.dumps({'v': 1, 'id': uuid.uuid4().hex, 'kind': 'post_api_request',
                'source_event_id': None, 'received_at': 1.0, 'metadata': {'session_id': 5}}),
    json.dumps({'v': 1, 'id': uuid.uuid4().hex, 'kind': 'post_api_request',
                'source_event_id': None, 'received_at': 1.0,
                'metadata': {'session_id': 's', 'duration_ms': '10'}}),
    json.dumps({'v': 1, 'id': uuid.uuid4().hex, 'kind': 'post_api_request',
                'source_event_id': None, 'received_at': 1.0,
                'metadata': {'session_id': 's', 'unknown_field': 'x'}}),
    json.dumps({'v': 1, 'id': uuid.uuid4().hex, 'kind': 'post_api_request',
                'source_event_id': None, 'received_at': 1.0,
                'metadata': {'session_id': 's'}, 'extra': 'injected'}),
    json.dumps({'id': uuid.uuid4().hex, 'kind': 'post_api_request'}),
    # oversize line
    _spool_line(uuid.uuid4().hex, 'post_api_request', {'session_id': 's' * 70000}),
])
def test_spool_type_confusion_and_malformed_lines_are_rejected(tmp_path, line):
    db = tmp_path / 'runs.sqlite'
    spool = tmp_path / 'events.jsonl'
    spool.write_text(line + '\n')
    result = ingest_host_spool(spool, db)
    assert result['accepted'] == 0
    assert result['rejected'] == 1
    assert HostEventStore(db).list() == []


def test_spool_replay_is_idempotent_or_rejected_and_never_duplicated(tmp_path):
    db = tmp_path / 'runs.sqlite'
    spool = tmp_path / 'events.jsonl'
    event_id = uuid.uuid4().hex
    line = _spool_line(event_id, 'pre_api_request', {'session_id': 's', 'api_request_id': 'r1'})
    spool.write_text(line + '\n')
    first = ingest_host_spool(spool, db)
    assert first['accepted'] == 1
    # Re-ingesting the exact same spool file must not duplicate the event.
    second = ingest_host_spool(spool, db)
    assert second['accepted'] == 0 and second['duplicates'] == 1
    assert len(HostEventStore(db).list('s')) == 1
    # Replaying the same id with changed content is rejected.
    tampered = _spool_line(event_id, 'pre_api_request', {'session_id': 's', 'api_request_id': 'r2'})
    spool.write_text(tampered + '\n')
    third = ingest_host_spool(spool, db)
    assert third['accepted'] == 0 and third['rejected'] == 1
    assert [e['api_request_id'] for e in HostEventStore(db).list('s')] == ['r1']
    # Duplicate ids inside one file with conflicting content: only the first is kept.
    spool.write_text('\n'.join([
        _spool_line(uuid.uuid4().hex, 'pre_api_request', {'session_id': 's', 'api_request_id': 'a'}),
        _spool_line(uuid.uuid4().hex, 'pre_api_request', {'session_id': 's', 'api_request_id': 'b'}),
    ]) + '\n')
    fourth = ingest_host_spool(spool, db)
    assert fourth['accepted'] == 2 and fourth['rejected'] == 0


def test_spool_bounds_reject_oversize_file_and_excess_lines(tmp_path):
    db = tmp_path / 'runs.sqlite'
    spool = tmp_path / 'events.jsonl'
    with spool.open('w') as handle:
        for _ in range(64):
            handle.write(_spool_line(uuid.uuid4().hex, 'post_api_request', {'session_id': 's'}) + '\n')
    result = ingest_host_spool(spool, db, max_lines=8)
    assert result['accepted'] == 8 and result['rejected'] >= 56
    assert len(HostEventStore(db).list('s')) == 8
    # Oversize file is refused without ingesting anything.
    spool.write_bytes(b'x' * (1024 * 1024 + 1))
    refused = ingest_host_spool(spool, db, max_bytes=1024)
    assert refused['accepted'] == 0 and refused['rejected'] == 1


def test_spool_writer_enforces_bounds_and_allowlist(tmp_path, monkeypatch):
    db = tmp_path / 'runs.sqlite'
    spool = tmp_path / 'events.jsonl'
    monkeypatch.setenv('RPE_HERMES_EVENT_SPOOL', str(spool))
    writer = HostEventStore(db)
    # The child writer cannot submit authority/state-transition kinds.
    for forbidden in ('rpe_confirmation', 'rpe_approval', 'rpe_state_transition', 'runs'):
        with pytest.raises(ValueError):
            writer.record(forbidden, {'session_id': 's'})
    # Oversized spool capacity fails closed.
    monkeypatch.setattr('rpe_harness.integrations.hermes.MAX_SPOOL_BYTES', 32)
    with pytest.raises(ValueError):
        writer.record('post_api_request', {'session_id': 's'})
    # DB was never touched by the child-side writer.
    assert not db.exists()


def test_workflow_store_file_mode_roundtrip_and_controller_claim_cas(tmp_path):
    from rpe_harness.integrations.hermes_clean import CleanWorkflowStore
    from rpe_harness.integrations.hermes_skills import WorkflowStore
    from rpe_harness.integrations.skill_gate import _state
    db = tmp_path / 'not-created.sqlite'
    workflow_dir = tmp_path / 'workflows'
    native = {'entry_key': 'entry', 'session_id': 'session', 'task_id': 'task', 'turn_id': 'turn'}
    store = WorkflowStore(db, workflow_dir=workflow_dir)
    state = store.get(native)
    state['phase'] = 'view'
    store.put(state)
    assert WorkflowStore(db, workflow_dir=workflow_dir).get(native, create=False)['phase'] == 'view'
    assert _state(db, 'session', workflow_dir=workflow_dir)['phase'] == 'view'
    assert not db.exists()
    clean = CleanWorkflowStore(db, workflow_dir=workflow_dir)
    clean_native = {**native, 'entry_key': 'clean-entry', 'session_id': 'clean-session'}
    clean_state = clean.get(clean_native)
    clean.claim_controller(clean_state)
    assert clean.get(clean_native, create=False)['controller_claimed'] is True
    with pytest.raises(PermissionError):
        CleanWorkflowStore(db, workflow_dir=workflow_dir).claim_controller(dict(clean_state))


def test_spool_round_trips_only_projected_tool_metadata(tmp_path):
    db, spool = tmp_path / 'ledger.sqlite', tmp_path / 'events.jsonl'
    writer = HostEventStore(db, spool=spool)
    writer.record('pre_api_request', {'request': {'body': {'tools': [
        {'function': {'name': 'terminal', 'description': 'private-description'}},
        {'function': {'name': 'read_file'}},
    ]}}})
    writer.record('post_api_request', {'response': {'assistant_message': {'tool_calls': [
        {'id': 'one', 'function': {'name': 'terminal', 'arguments': 'private-arguments'}},
        {'id': 'two', 'name': 'read_file'},
    ]}}})
    writer.record('post_api_request', {'response': {'assistant_message': {'tool_calls': []}}})
    assert 'private-' not in spool.read_text(encoding='utf-8')
    assert not db.exists()
    imported = ingest_host_spool(spool, db)
    assert imported['accepted'] == 3 and imported['rejected'] == 0
    before, after, empty = HostEventStore(db).list()
    assert before['request_tool_names'] == ['read_file', 'terminal']
    assert after['model_tool_calls'] == [
        {'tool_call_id': 'one', 'tool_name': 'terminal'},
        {'tool_call_id': 'two', 'tool_name': 'read_file'},
    ]
    assert empty['model_tool_calls'] == []
    assert ingest_host_spool(spool, db)['duplicates'] == 3


@pytest.mark.parametrize('kind,metadata', [
    ('pre_api_request', {'request_tool_names': [False]}),
    ('pre_api_request', {'request_tool_names': 'terminal'}),
    ('post_api_request', {'model_tool_calls': [{'tool_name': 'terminal'}]}),
    ('post_api_request', {'model_tool_calls': [{'tool_call_id': 1, 'tool_name': 'terminal'}]}),
    ('post_api_request', {'model_tool_calls': [{'tool_call_id': 'one', 'tool_name': 'terminal',
                                               'arguments': 'private-arguments'}]}),
    ('post_api_request', {'model_tool_calls': [None]}),
    ('pre_tool_call', {'model_tool_calls': []}),
    ('post_api_request', {'request_tool_names': ['terminal']}),
])
def test_spool_rejects_malformed_or_misplaced_tool_summaries(tmp_path, kind, metadata):
    db, spool = tmp_path / 'ledger.sqlite', tmp_path / 'events.jsonl'
    spool.write_text(_spool_line(uuid.uuid4().hex, kind, metadata), encoding='utf-8')
    imported = ingest_host_spool(spool, db)
    assert imported['rejected'] == 1 and imported['accepted'] == 0
    assert HostEventStore(db).list() == []
