"""Offline tests of the controlled ten-step benchmark. No provider calls."""
import csv
import hashlib
import importlib.util
import io
import json
from pathlib import Path

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'long_horizon_benchmark.py'
spec = importlib.util.spec_from_file_location('long_horizon_benchmark', SCRIPT)
bench = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench)


def run_offline(monkeypatch, tmp_path, *, keys='customer_id', column='region', value='APAC',
                bad_plan=False, empty_native=False):
    seed = bench._seed_workspace(tmp_path)
    orders = 'order_code,amount\n' + ''.join(
        f'{i:05d},{100 + i * 7 % 500}\n' for i in range(3, 301, 3) if i % 4)
    raw = seed['csv_in'].read_text(encoding='utf8').splitlines()
    customers = '\n'.join(line for line in raw if 'duplicate_drop' not in line) + '\n'
    apac = '\n'.join([raw[0], *(row for row in customers.splitlines() if ',APAC,' in row)]) + '\n'
    patched = json.loads(seed['json_in'].read_text(encoding='utf8'))
    patched['flags'].update(strict=True, canary=False)
    patched['version'] = '2.3.2-prod'
    del patched['deprecated_hook'], patched['legacy_token']
    env = seed['env_in'].read_text(encoding='utf8').replace('POOL_SIZE=16', 'POOL_SIZE=32')
    env = env.replace('TIMEOUT=15', 'TIMEOUT=30').replace('LEGACY_DEBUG=true # remove in v2.3\n', '')
    replies = [
        {'query': "SELECT order_code, amount FROM orders WHERE region='APAC' AND status='active' ORDER BY order_code"},
        orders, {'key_columns': [keys]}, customers,
        {'column': column, 'operator': 'equals', 'value': value}, apac,
        {'operations': [
            {'op': 'delete', 'key': 'deprecated_hook'},
            {'op': 'delete', 'key': 'legacy_token'},
            {'op': 'set', 'key': 'version', 'value': '2.3.2-prod'},
            {'op': 'set', 'key': 'flags.strict', 'value': True},
            {'op': 'set', 'key': 'flags.canary', 'value': False},
        ]}, patched, json.dumps(patched, separators=(',', ':')),
        {'operations': [
            {'op': 'set', 'key': 'DB_POOL_SIZE', 'value': '32'},
            {'op': 'set', 'key': 'REQUEST_TIMEOUT', 'value': '30'},
            {'op': 'delete', 'key': 'LEGACY_DEBUG'},
        ]}, env, 'conflict',
    ]
    if bad_plan:
        replies[0]['query'] = 'SELECT order_code, amount FROM orders'
        replies[2] = ''
        replies[6] = {}
        replies[9]['operations'][1]['value'] = '42'
    if empty_native:
        for index in (1, 3, 5, 7, 8, 10):
            replies[index] = ''
    calls = []

    def fake(base, key, model, system, user, **kwargs):
        result = replies[len(calls)]
        calls.append(user)
        return {'content': result if isinstance(result, str) else json.dumps(result),
                'total_tokens': 1, 'elapsed_s': 0.01}

    monkeypatch.setattr(bench, '_call_chat', fake)
    report = bench._run_benchmark('offline', '', 'fixture')
    assert len(calls) == 12
    assert calls[5].split(':\n', 1)[-1] == customers
    assert json.loads(calls[8].split(':\n', 1)[-1]) == patched
    return report


@pytest.mark.parametrize('keys,column,value,failed', [
    ('customer_id', 'region', 'APAC', []),
    ('zip_code', 'region', 'APAC', [2]),  # same output, wrong key
    ('region', 'region', 'APAC', [2]),  # loses 157 customers
    ('customer_id', 'tier', 'gold', [3]),  # same rows as APAC, wrong predicate
    ('customer_id', 'region', 'AMER', [3]),
])
def test_plans_and_deliveries_scored_against_seed(monkeypatch, tmp_path, keys, column, value, failed):
    result = run_offline(monkeypatch, tmp_path, keys=keys, column=column, value=value)
    assert result['scoring_version'] == 'independent-seed/v2'
    assert [s['step'] for s in result['steps'] if not s['rpe_pass']] == failed
    assert result['summary']['native_pass_paired'] == 7
    assert result['summary']['rpe_total_tokens'] == 5
    assert result['summary']['native_total_tokens'] == 7


def test_failed_plans_do_not_change_other_arm_or_downstream_inputs(monkeypatch, tmp_path):
    result = run_offline(monkeypatch, tmp_path, bad_plan=True)
    assert [s['step'] for s in result['steps'] if not s['rpe_pass']] == [1, 2, 4, 6]
    assert result['summary']['native_pass_paired'] == 7


def test_no_empty_or_default_success(monkeypatch, tmp_path):
    result = run_offline(monkeypatch, tmp_path, bad_plan=True, empty_native=True)
    assert all(s['native_pass'] is False for s in result['steps'][:6])


def test_reference_preserves_exact_types_row_order_and_lexical_numbers(tmp_path):
    _, expected = bench._references(bench._seed_workspace(tmp_path))
    assert [len(list(csv.reader(io.StringIO(expected[i])))) for i in (1, 2, 3)] == [76, 161, 54]
    for i, answer in expected.items():
        assert bench._matches(i, answer, answer)
        assert not bench._matches(i, '', answer)
        assert not bench._matches(i, '', '')
    assert bench._matches(2, '\ufeff' + expected[2].replace('\n', '\r\n'), expected[2])
    assert not bench._matches(2, expected[2].replace('000001', '1'), expected[2])
    rows = expected[3].splitlines()
    assert not bench._matches(3, '\n'.join([rows[0], *reversed(rows[1:])]), expected[3])
    assert not bench._matches(4, expected[4].replace('true', '1'), expected[4])
    assert not bench._matches(4, '{"flags":null,' + expected[4][1:], expected[4])
    assert not bench._matches(5, expected[5].replace('1.0', '1'), expected[5])
    assert not bench._matches(6, expected[6].replace(' # seconds', ''), expected[6])
    assert not bench._matches(6, bench._strip_code_fence(expected[6] + '\n'), expected[6])


def test_rpe_requires_independent_answer_and_persistent_verified_artifact(tmp_path):
    files = bench._seed_workspace(tmp_path)
    _, expected = bench._references(files)
    source = files['env_in']
    output = tmp_path / '.env.out'
    output.write_bytes(expected[6].encode())
    artifact = {'published': True, 'path': str(output),
                'input_sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
                'sha256': hashlib.sha256(output.read_bytes()).hexdigest()}
    result = {'status': 'succeeded', 'verification': {'passed': True}, 'artifact': artifact,
              'event': {'execution': {'input_path': str(source)}}}
    assert bench._rpe_pass(result, output, 6, expected)
    assert not bench._rpe_pass({**result, 'verification': {}}, output, 6, expected)
    source.write_bytes(b'changed')
    assert not bench._rpe_pass(result, output, 6, expected)
    artifact['input_sha256'] = hashlib.sha256(source.read_bytes()).hexdigest()
    output.write_bytes(b'')
    artifact['sha256'] = hashlib.sha256(b'').hexdigest()
    assert not bench._rpe_pass(result, output, 6, expected)
    output.unlink()
    assert not bench._rpe_pass(result, output, 6, expected)
