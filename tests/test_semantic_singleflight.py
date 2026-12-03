"""Cross-process cache misses share a planner call without sharing authority."""
from __future__ import annotations

import builtins
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time

import pytest

from rpe_harness import semantic_skills
from rpe_harness.semantic_skills import resolve_skills
from rpe_harness.skill_catalog import SkillCatalog

if os.name == 'posix':
    import fcntl

POSIX = pytest.mark.skipif(os.name != 'posix', reason='POSIX flock qualification')
QUERY = 'List every sheet in the attached schedule.xlsx.'


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    source = tmp_path / 'source'
    shutil.copytree(Path(__file__).parent / 'fixtures/skills/productivity/xlsx', source / '.archive/xlsx')
    catalog = SkillCatalog(tmp_path / 'catalog.sqlite', tmp_path / 'owned')
    catalog.sync(source)
    cache = tmp_path / 'cache'
    cache.mkdir(mode=0o700)
    monkeypatch.setenv('ANTHROPIC_BASE_URL', 'https://fixture.invalid')
    monkeypatch.setenv('ANTHROPIC_AUTH_TOKEN', 'fixture-token')
    monkeypatch.delenv('ANTHROPIC_API_KEY', raising=False)
    fake = tmp_path / 'fake-claude'
    calls = tmp_path / 'calls.jsonl'
    state = {'root': tmp_path, 'source': source, 'catalog': catalog, 'cache': cache,
             'fake': fake, 'calls': calls}
    planner(state)
    return state


def planner(state, *, delay=.5, fail_first=False, barrier=0):
    path = state['calls']
    state['fake'].write_text(f'''#!{sys.executable}
import fcntl,json,os,time
from pathlib import Path
path=Path({str(path)!r})
with path.open('a+') as stream:
 fcntl.flock(stream,fcntl.LOCK_EX);stream.seek(0);index=len(stream.readlines())+1
 stream.write(json.dumps({{'pid':os.getpid(),'index':index}})+'\\n');stream.flush()
 fcntl.flock(stream,fcntl.LOCK_UN)
deadline=time.monotonic()+3
while {barrier} and len(path.read_text().splitlines())<{barrier}:
 if time.monotonic()>deadline:raise SystemExit(7)
 time.sleep(.01)
time.sleep({delay})
answer='bad intent' if {fail_first!r} and index==1 else json.dumps({{'source':'xlsx','status':'supported','mode':'sheets'}})
print(json.dumps({{'type':'result','subtype':'success','is_error':False,'num_turns':1,
 'result':answer,'session_id':f'fake-{{os.getpid()}}','modelUsage':{{'fixture':{{}}}},
 'usage':{{'input_tokens':17,'output_tokens':8,'cache_read_input_tokens':0,'cache_creation_input_tokens':0}}}}))
''')
    state['fake'].chmod(0o700)


def rows(state):
    return [json.loads(line) for line in state['calls'].read_text().splitlines()] if state['calls'].exists() else []


def start(state, index, *, query=QUERY, wait=185, planner_timeout=None):
    args = ['skills', 'resolve', '--db', str(state['catalog'].db_path), '--owned-root',
            str(state['catalog'].owned_root), '--query', query, '--claude', str(state['fake']),
            '--model', 'fixture', '--intent-cache', str(state['cache'])]
    program = f'''import time
from pathlib import Path
from rpe_harness import semantic_skills, local_claude
from rpe_harness.cli import main
semantic_skills._INTENT_LOCK_WAIT_SECONDS={wait}
if {planner_timeout!r} is not None:local_claude._TURN_TIMEOUT_SECONDS={planner_timeout!r}
Path({str(state['root'] / f'ready-{index}')!r}).touch()
while not Path({str(state['root'] / 'go')!r}).exists():time.sleep(.005)
raise SystemExit(main({args!r}))
'''
    return subprocess.Popen([sys.executable, '-c', program], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)


def ready(state, count):
    deadline = time.monotonic() + 5
    while len(list(state['root'].glob('ready-*'))) < count:
        assert time.monotonic() < deadline, 'worker startup exceeded bound'
        time.sleep(.01)
    (state['root'] / 'go').touch()


def finish(process):
    try:
        stdout, stderr = process.communicate(timeout=8)
        assert stdout, stderr
        return process.returncode, json.loads(stdout)
    finally:
        if process.poll() is None:
            process.send_signal(signal.SIGINT)
            try:
                process.communicate(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()


def key(state):
    checked = state['catalog'].query('sheets', input_format='xlsx', capability='xlsx.inspect',
                                     output_mode='sheets', include_cold=True, limit=5)
    return semantic_skills._cache_key(checked, QUERY, state['fake'], 'fixture',
                                      semantic_skills.claude_provider_route(), True, 5)


@POSIX
def test_four_processes_share_one_cold_planner_and_waiters_have_no_old_usage(fixture):
    processes = [start(fixture, i) for i in range(4)]
    ready(fixture, 4)
    replies = [finish(process) for process in processes]
    assert len(rows(fixture)) == 1
    assert all(code == 0 for code, _ in replies)
    invoked = [reply for _, reply in replies if reply['planner_usage']['status'] != 'not_invoked']
    followers = [reply for _, reply in replies if reply['planner_usage']['status'] == 'not_invoked']
    assert len(invoked) == 1 and len(followers) == 3
    assert any(reply['intent_cache']['waited'] for reply in followers)
    for reply in followers:
        assert reply['planner_usage']['usage'] is None and reply['planner_usage']['session_id'] is None
        assert reply['intent_cache']['status'] == 'hit'
    assert all(reply['kind'] == 'suggestion_only' and not reply['candidates'][0]['executable']
               for _, reply in replies)


@POSIX
def test_different_keys_can_plan_together(fixture):
    planner(fixture, delay=.05, barrier=2)
    processes = [start(fixture, 0), start(fixture, 1, query=QUERY + ' Include stored dimensions.')]
    ready(fixture, 2)
    replies = [finish(process) for process in processes]
    assert all(code == 0 for code, _ in replies)
    assert len(rows(fixture)) == 2
    assert replies[0][1]['intent_cache']['key'] != replies[1][1]['intent_cache']['key']


@POSIX
def test_failed_leader_does_not_cache_and_waiter_can_make_its_own_attempt(fixture):
    planner(fixture, fail_first=True)
    processes = [start(fixture, i) for i in range(3)]
    ready(fixture, 3)
    replies = [finish(process) for process in processes]
    assert len(rows(fixture)) == 2
    assert sorted(code for code, _ in replies) == [0, 0, 2]
    error = next(reply for code, reply in replies if code)
    assert error['planner_usage']['usage']['input_tokens'] == 17
    invoked = next(reply for code, reply in replies if not code and reply['planner_usage']['status'] == 'turn_completed')
    assert invoked['planner_usage']['session_id'] != error['planner_usage']['session_id']
    follower = next(reply for code, reply in replies if not code and reply['planner_usage']['status'] == 'not_invoked')
    assert follower['planner_usage']['usage'] is None


@POSIX
def test_wait_deadline_refuses_without_calling_or_removing_a_held_lock(fixture):
    lock = fixture['cache'] / (key(fixture) + '.lock')
    fd = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        process = start(fixture, 0, wait=.1)
        ready(fixture, 1)
        code, reply = finish(process)
        assert code == 2 and 'lock' in reply['error'].lower()
        assert rows(fixture) == []
        assert lock.exists()
        assert (lock.stat().st_dev, lock.stat().st_ino) == (os.fstat(fd).st_dev, os.fstat(fd).st_ino)
        assert reply['planner_usage']['status'] == 'not_invoked'
    finally:
        os.close(fd)


@POSIX
@pytest.mark.parametrize('defect', ['fifo', 'symlink', 'shared', 'hardlink'])
def test_unsafe_lock_refuses_without_planning(fixture, defect):
    lock = fixture['cache'] / (key(fixture) + '.lock')
    target = fixture['root'] / 'other-file'
    target.write_text('preserve')
    target.chmod(0o600)
    if defect == 'fifo':
        os.mkfifo(lock, 0o600)
    elif defect == 'symlink':
        lock.symlink_to(target)
    elif defect == 'hardlink':
        os.link(target, lock)
    else:
        lock.write_text('')
        lock.chmod(0o644)
    process = start(fixture, 0, wait=.1)
    ready(fixture, 1)
    code, reply = finish(process)
    assert code == 2 and 'lock' in reply['error'].lower()
    assert rows(fixture) == [] and target.read_text() == 'preserve'


@POSIX
def test_source_change_while_waiting_rebinds_key_and_rechecks_catalog(fixture):
    original = key(fixture)
    lock = fixture['cache'] / (original + '.lock')
    fd = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        process = start(fixture, 0)
        ready(fixture, 1)
        time.sleep(.2)
        skill = fixture['source'] / '.archive/xlsx/SKILL.md'
        skill.write_text(skill.read_text() + '\nChanged source.\n')
        fcntl.flock(fd, fcntl.LOCK_UN)
        code, reply = finish(process)
    finally:
        os.close(fd)
    assert code == 0 and reply['candidates'] == [] and reply['reason'] == 'no_adapter'
    assert reply['intent_cache']['key'] != original
    assert not (fixture['cache'] / (original + '.json')).exists()
    assert len(rows(fixture)) == 1


def test_default_without_cache_does_not_import_fcntl(fixture, monkeypatch):
    original = builtins.__import__
    def guarded(name, *args, **kwargs):
        if name == 'fcntl':
            raise ImportError('not available on this platform')
        return original(name, *args, **kwargs)
    monkeypatch.setattr(builtins, '__import__', guarded)
    monkeypatch.setattr(semantic_skills, 'claude_reply', lambda *args, **kwargs:
                        '{"source":"xlsx","status":"supported","mode":"sheets"}')
    result = resolve_skills(fixture['catalog'], QUERY, claude=fixture['fake'], model='fixture')
    assert result['intent']['mode'] == 'sheets' and 'intent_cache' not in result


@POSIX
def test_missing_flock_is_an_explicit_cache_miss_error_without_a_call(fixture, monkeypatch):
    original = builtins.__import__
    def guarded(name, *args, **kwargs):
        if name == 'fcntl':
            raise ImportError('not available')
        return original(name, *args, **kwargs)
    monkeypatch.setattr(builtins, '__import__', guarded)
    with pytest.raises(ValueError, match='flock'):
        resolve_skills(fixture['catalog'], QUERY, claude=fixture['fake'], model='fixture',
                       intent_cache=fixture['cache'])
    assert rows(fixture) == []


@POSIX
def test_cancelled_leader_releases_the_lock_and_leaves_no_intent(fixture):
    planner(fixture, delay=10)
    leader = start(fixture, 0)
    ready(fixture, 1)
    deadline = time.monotonic() + 3
    while not rows(fixture):
        assert time.monotonic() < deadline
        time.sleep(.01)
    leader.send_signal(signal.SIGINT)
    leader.communicate(timeout=3)
    assert leader.returncode != 0
    assert list(fixture['cache'].glob('*.json')) == []
    with pytest.raises(ProcessLookupError):
        os.kill(rows(fixture)[0]['pid'], 0)
    planner(fixture, delay=.05)
    successor = start(fixture, 1)
    ready(fixture, 2)
    code, reply = finish(successor)
    assert code == 0 and reply['planner_usage']['status'] == 'turn_completed'
    assert len(rows(fixture)) == 2


@POSIX
def test_model_timeout_releases_the_lock_without_storing_partial_intent(fixture):
    planner(fixture, delay=.5)
    leader = start(fixture, 0, planner_timeout=.1)
    ready(fixture, 1)
    code, reply = finish(leader)
    assert code == 2 and reply['planner_usage']['status'] == 'timeout'
    assert reply['planner_usage']['pid'] > 1
    assert list(fixture['cache'].glob('*.json')) == []
    before = len(rows(fixture))
    successor = start(fixture, 1)
    ready(fixture, 2)
    code, reply = finish(successor)
    assert code == 0 and reply['planner_usage']['status'] == 'turn_completed'
    assert len(rows(fixture)) == before + 1


@POSIX
@pytest.mark.parametrize('error_type', [OSError, TimeoutError])
def test_lock_cleanup_failure_preserves_the_current_planner_receipt(fixture, monkeypatch, error_type):
    from contextlib import contextmanager
    @contextmanager
    def broken_cleanup(*args, **kwargs):
        yield False
        raise error_type('injected lock cleanup failure')
    monkeypatch.setattr(semantic_skills, '_intent_lock', broken_cleanup)
    with pytest.raises(semantic_skills.SemanticResolutionError) as caught:
        resolve_skills(fixture['catalog'], QUERY, claude=fixture['fake'], model='fixture',
                       intent_cache=fixture['cache'])
    assert caught.value.planner_usage['status'] == 'turn_completed'
    assert caught.value.planner_usage['usage']['input_tokens'] == 17
    assert caught.value.planner_usage['session_id'] == f"fake-{rows(fixture)[0]['pid']}"


@POSIX
def test_readonly_cold_cache_without_a_lock_refuses_before_planning(fixture):
    fixture['cache'].chmod(0o500)
    try:
        with pytest.raises(ValueError, match='lock'):
            resolve_skills(fixture['catalog'], QUERY, claude=fixture['fake'], model='fixture',
                           intent_cache=fixture['cache'])
    finally:
        fixture['cache'].chmod(0o700)
    assert rows(fixture) == []


@POSIX
def test_slow_revalidation_does_not_start_planning_after_the_wait_deadline(fixture, monkeypatch):
    query = fixture['catalog'].query
    calls = 0
    def delayed(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            time.sleep(.15)
        return query(*args, **kwargs)
    monkeypatch.setattr(fixture['catalog'], 'query', delayed)
    monkeypatch.setattr(semantic_skills, '_INTENT_LOCK_WAIT_SECONDS', .1)
    with pytest.raises(semantic_skills.SemanticResolutionError) as caught:
        resolve_skills(fixture['catalog'], QUERY, claude=fixture['fake'], model='fixture',
                       intent_cache=fixture['cache'])
    assert caught.value.planner_usage['status'] == 'not_invoked'
    assert rows(fixture) == []


@POSIX
def test_transport_timeout_and_lock_cleanup_failure_keep_observed_usage(fixture, monkeypatch):
    from contextlib import contextmanager
    def timed_out(claude, model, prompt, directory, session, **kwargs):
        (directory / 'intent-usage.json').write_text(json.dumps({
            'status': 'timeout', 'session_id': 'current-timeout',
            'usage': {'input_tokens': 17, 'output_tokens': 8},
        }))
        raise subprocess.TimeoutExpired([str(claude)], 180)
    @contextmanager
    def broken_cleanup(*args, **kwargs):
        try:
            yield False
        finally:
            raise OSError('injected second failure')
    monkeypatch.setattr(semantic_skills, 'claude_reply', timed_out)
    monkeypatch.setattr(semantic_skills, '_intent_lock', broken_cleanup)
    with pytest.raises(semantic_skills.SemanticResolutionError) as caught:
        resolve_skills(fixture['catalog'], QUERY, claude=fixture['fake'], model='fixture',
                       intent_cache=fixture['cache'])
    assert caught.value.planner_usage['status'] == 'timeout'
    assert caught.value.planner_usage['session_id'] == 'current-timeout'
    assert caught.value.planner_usage['usage'] == {'input_tokens': 17, 'output_tokens': 8}
    assert list(fixture['cache'].glob('*.json')) == []


@POSIX
@pytest.mark.parametrize('cancellation_type', [KeyboardInterrupt, SystemExit, GeneratorExit])
@pytest.mark.parametrize('cleanup_fails', [False, True])
def test_cancelled_transport_keeps_usage_if_lock_cleanup_also_fails(
        fixture, monkeypatch, cancellation_type, cleanup_fails):
    from contextlib import contextmanager
    cancelled = cancellation_type()
    receipt = {'status': 'cancelled', 'session_id': 'cancelled-current',
               'usage': {'input_tokens': 17, 'output_tokens': 8}}
    def cancel(claude, model, prompt, directory, session, **kwargs):
        (directory / 'intent-usage.json').write_text(json.dumps(receipt))
        raise cancelled
    @contextmanager
    def bad_cleanup(*args, **kwargs):
        try:
            yield False
        finally:
            raise OSError('controlled cleanup failure after cancellation')
    monkeypatch.setattr(semantic_skills, 'claude_reply', cancel)
    if cleanup_fails:
        monkeypatch.setattr(semantic_skills, '_intent_lock', bad_cleanup)
    expected = semantic_skills.SemanticResolutionError if cleanup_fails else cancellation_type
    with pytest.raises(expected) as caught:
        resolve_skills(fixture['catalog'], QUERY, claude=fixture['fake'], model='fixture',
                       intent_cache=fixture['cache'])
    if cleanup_fails:
        assert caught.value.planner_usage == receipt
    else:
        assert caught.value is cancelled
    assert list(fixture['cache'].glob('*.json')) == []


@POSIX
def test_receipt_read_failure_does_not_replace_normal_cancellation(fixture, monkeypatch):
    cancelled = KeyboardInterrupt()
    def cancel(*args, **kwargs):
        raise cancelled
    def unreadable(*args, **kwargs):
        raise OSError('receipt unavailable')
    monkeypatch.setattr(semantic_skills, 'claude_reply', cancel)
    monkeypatch.setattr(semantic_skills, '_usage_receipt', unreadable)
    with pytest.raises(KeyboardInterrupt) as caught:
        resolve_skills(fixture['catalog'], QUERY, claude=fixture['fake'], model='fixture',
                       intent_cache=fixture['cache'])
    assert caught.value is cancelled
