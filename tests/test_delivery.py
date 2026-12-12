"""The business verdict uses an independent source of truth, including on replay."""
import json
from pathlib import Path
import sqlite3

import pytest

from rpe_harness.delivery import audit_delivery, execute_delivery, parse_delivery_request, prepare_delivery
from rpe_harness.host_api import HostAPI, TrustedHostAction

TASK = '按「客户编号」「地区」去重，保留首条，另存为 result.csv'


def request(root, **changes):
    defaults = dict(db_path=root/'db', workspace=root, owner='local', session_id='s',
                    attachment='data.csv', task=TASK, key_columns=['客户编号', '地区'],
                    output_path='result.csv')
    return prepare_delivery(**{**defaults, **changes})


def action(op, **changes):
    defaults = dict(operation_id=op['operation_id'], digest=op['digest'], owner='local',
                    generation=op['generation'], actor='simulated_fixture_reviewer')
    return TrustedHostAction(**{**defaults, **changes})


@pytest.fixture
def sample(tmp_path):
    (tmp_path/'data.csv').write_bytes(
        '客户编号,地区,邮编,备注\n001,华东,001,"甲,乙"\n001,华南,001,丙\n001,华东,001,丁\n002,华东,002,戊\n'.encode('utf-8-sig'))
    return tmp_path


def test_explicit_csv_request():
    assert parse_delivery_request(TASK) == (['客户编号', '地区'], 'result.csv')
    for raw in [TASK + ' 再发送', TASK + '。再把结果存到 b.csv', TASK + '另存b.csv',
                TASK.replace('首条', '末条'), TASK.replace('result', '../result'),
                TASK.replace('地区', '客户编号'), TASK.replace('客户编号', ''), '按「id」去重']:
        with pytest.raises(ValueError):
            parse_delivery_request(raw)


def test_preview_catches_wrong_keys_even_when_outputs_match(sample):
    wrong = request(sample, key_columns=['地区'])
    assert wrong['status'] == 'conflict' and 'operation_id' not in wrong
    assert wrong['requested']['output_rows'] == 3
    assert wrong['proposed']['output_rows'] == 2
    assert wrong['different_records'] == [5]
    equal = request(sample, key_columns=['邮编', '地区'])
    assert equal['status'] == 'conflict' and equal['different_records'] == []
    assert not (sample/'result.csv').exists()


def test_facts_stop_before_proposal(sample):
    for changes in [dict(attachment=None), dict(attachment='absent.csv'),
                    dict(output_path='other.csv'), dict(expected_sha256='0'*64),
                    dict(task=TASK+'且筛选'), dict(key_columns=[]), dict(attachment='../data.csv'),
                    dict(catalog_root=sample/'absent', skill_snapshot_id='0'*64)]:
        result = request(sample, **changes)
        assert result['status'] in {'conflict', 'unsupported', 'needs_context'} and result['reason']
        assert 'operation_id' not in result
    assert not (sample/'result.csv').exists()


def test_host_delivery_independent_audit_and_replay(sample):
    op = request(sample)
    assert op['status'] == 'awaiting_confirmation'
    assert op['delivery_preview']['merged_records'] == [{'kept': 2, 'removed': 4}]
    api = HostAPI(sample/'db')
    operation = op['operation_id']
    assert not (sample/'result.csv').exists()
    args = dict(db_path=sample/'db', operation_id=operation)
    assert execute_delivery(**args, action=action(op, action='execute'))['status'] == 'forbidden'
    confirmed = api.confirm_task(operation, op['digest'], action(op))
    assert confirmed['status'] == 'confirmed'
    assert not (sample/'result.csv').exists()
    assert execute_delivery(**args, action=action(op, action='execute'))['status'] == 'stale'
    perform = action(confirmed, action='execute')
    result = execute_delivery(**args, action=perform)
    assert result['status'] == 'succeeded' and result['delivery_verdict']['passed']
    assert result['delivery_verdict']['output_rows'] == 3
    artifact = Path(result['artifact']['path'])
    assert artifact.read_text(encoding='utf-8-sig').splitlines() == [
        '客户编号,地区,邮编,备注', '001,华东,001,"甲,乙"', '001,华南,001,丙', '002,华东,002,戊']
    assert execute_delivery(**args, action=perform)['run_id'] == result['run_id']
    result['delivery_preview']['output_rows'] = 999
    assert audit_delivery(result) == {'passed': False, 'reason': 'delivery_preview_mismatch'}
    artifact.write_bytes(b'unrelated')
    audit = api.show_task(operation, 'local')
    assert audit['status'] == 'failed' and audit['run']['status'] == 'succeeded'
    assert audit['delivery_verdict']['passed'] is False


def test_changed_attachment_prevents_approval(sample):
    op = request(sample)
    (sample/'data.csv').write_bytes((sample/'data.csv').read_bytes() + b'003,US,012,Hi\n')
    assert HostAPI(sample/'db').confirm_task(op['operation_id'], op['digest'], action(op))['status'] == 'stale'
    assert not (sample/'result.csv').exists()


@pytest.mark.parametrize('remove', [False, True])
def test_delivery_preview_is_bound_to_approval_and_cannot_be_dropped(sample, remove):
    op = request(sample)
    api = HostAPI(sample/'db')
    operation = op['operation_id']
    other = dict(owner='another', session_id='elsewhere', workspace=str(sample))
    assert api.handoff_task(operation, 'local', other)['missing'] == ['new_host_attachment_selection']
    with pytest.raises(ValueError, match='reserved'):
        api.start_task(TASK, op['host_context'])
    context = op['host_context']
    if remove:
        context.pop('rpe_delivery_v1')
    else:
        context['rpe_delivery_v1']['preview']['output_rows'] = 999
    with sqlite3.connect(sample/'db') as db:
        db.execute('UPDATE rpe_operations SET host_context=? WHERE operation_id=?',
                   (json.dumps(context), operation))
    with pytest.raises(ValueError, match='delivery metadata'):
        api.confirm_task(operation, op['digest'], action(op))
    assert not (sample/'result.csv').exists()
