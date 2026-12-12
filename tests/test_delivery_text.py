"""Unambiguous requests with a pinned attachment need no model-generated draft."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

import pytest

from rpe_harness.delivery import audit_delivery
from rpe_harness.host_api import HostAPI, TrustedHostAction

DOCUMENT = b' { "price" : 1.00e+2, "label" : "\\u0041", "checks" : [true, -0] } '
TABLE = '编号,城市,编码\n0001,杭,008\n0001,苏,008\n0001,杭,008\n0002,杭,009\n'.encode('utf-8-sig')


def cli_start(root, text, filename, digest):
    result = subprocess.run([
        sys.executable, '-B', '-m', 'rpe_harness', 'host', 'start', '--owner', 'owner',
        '--workspace', str(root), '--session-id', 'local', '--db', str(root/'test.db'),
        '--text', text, '--attachment', filename, '--attachment-sha256', digest,
    ], text=True, capture_output=True, timeout=20)
    assert result.stdout, result.stderr
    return result.returncode, json.loads(result.stdout)


def approve(api, op):
    action = TrustedHostAction('owner', op['operation_id'], op['generation'], op['digest'],
                               actor='fixture-reviewer')
    return api.confirm_task(op['operation_id'], op['digest'], action)


@pytest.mark.parametrize('text,filename,body,expected', [
    ('Minify prices.json into sale.json.', 'prices.json', DOCUMENT,
     b'{"price":1.00e+2,"label":"\\u0041","checks":[true,-0]}\n'),
    ('Pretty-print prices.json into sale.json.', 'prices.json', DOCUMENT,
     b'{\n  "price": 1.00e+2,\n  "label": "\\u0041",\n  "checks": [\n    true,\n    -0\n  ]\n}\n'),
    ('按「编号」「城市」去重，保留首条，另存为 sale.csv', 'seed.csv', TABLE,
     '编号,城市,编码\n0001,杭,008\n0001,苏,008\n0002,杭,009\n'.encode('utf-8-sig')),
])
def test_one_raw_request_delivers_exact_bytes_only_after_approval(tmp_path, text, filename, body, expected):
    source = tmp_path/filename
    source.write_bytes(body)
    code, op = cli_start(tmp_path, text, filename, sha256(body).hexdigest())
    assert code == 0 and op['status'] == 'awaiting_confirmation', op
    assert op['source']['raw'] == text
    if filename.endswith('.json'):
        assert op['delivery_preview']['style'] == ('minify' if text.startswith('Minify') else 'pretty')
        assert op['delivery_preview']['root_type'] == 'object'
    else:
        assert op['delivery_preview']['merged_records'] == [{'kept': 2, 'removed': 4}]
    output = tmp_path/('sale' + source.suffix)
    api = HostAPI(tmp_path/'test.db')
    assert not output.exists() and not op['confirmation_id']
    assert api.execute_task(op['operation_id'], 'owner', confirmation_id='invented')['status'] == 'forbidden'
    receipt = approve(api, op)
    assert receipt['status'] == 'confirmed' and not output.exists()
    done = api.execute_task(op['operation_id'], 'owner', confirmation_id=receipt['confirmation_id'])
    assert done['status'] == 'succeeded' and done['delivery_verdict']['passed']
    assert output.read_bytes().replace(b'\r\n', b'\n') == expected
    assert source.read_bytes() == body
    if filename.endswith('.json'):
        # Even a consistent file hash cannot prove that the requested style/lexemes survived.
        output.write_bytes(b'{"price":100,"label":"A","checks":[true,0]}\n')
        done['artifact']['sha256'] = sha256(output.read_bytes()).hexdigest()
        assert audit_delivery(done)['passed'] is False
        after = api.show_task(op['operation_id'], 'owner')
        assert after['status'] == 'failed' and after['run']['status'] == 'succeeded'


def start(api, root, text, filename, **kwargs):
    context = {'owner': 'owner', 'session_id': 's', 'workspace': str(root), 'host_id': 'embedded'}
    selection = {'path': str(filename), 'sha256': sha256((root/filename).read_bytes()).hexdigest()}
    return api.start_task(text, context, selected_input=selection, **kwargs)


@pytest.mark.parametrize('text,filename,body', [
    ('Minify other.json into new.json.', 'x.json', DOCUMENT),
    ('Minify x.json into new.json. Then share it.', 'x.json', DOCUMENT),
    ('Minify x.json into new.json or pretty-print it.', 'x.json', DOCUMENT),
    ('Pretty-print x.json into ../new.json.', 'x.json', DOCUMENT),
    ('Minify x.json into x.json.', 'x.json', DOCUMENT),
    ('Minify x.json into new.json.', 'x.json', b'{"a":1,"a":2}'),
    ('Minify x.json into new.json.', 'x.json', b'{'),
    ('按「编号」去重，保留首条，另存为 new.csv，然后上传', 'x.csv', TABLE),
    ('按「不存在」去重，保留首条，另存为 new.csv', 'x.csv', TABLE),
    ('按「编号」去重，保留首条，另存为 new.csv', 'x.json', DOCUMENT),
])
def test_ambiguous_mismatched_or_invalid_input_never_produces_authority(tmp_path, text, filename, body):
    (tmp_path/filename).write_bytes(body)
    api = HostAPI(tmp_path/'test.db')
    op = start(api, tmp_path, text, filename)
    assert op['status'] in ('conflict', 'needs_context', 'unsupported') and op['reason']
    assert 'operation_id' not in op and (tmp_path/filename).read_bytes() == body
    assert not list(tmp_path.glob('new.*'))


def test_selection_cannot_replace_a_draft_or_upstream_receipt(tmp_path):
    (tmp_path/'x.json').write_bytes(DOCUMENT)
    api = HostAPI(tmp_path/'test.db')
    text = 'Minify x.json into y.json.'
    with pytest.raises(ValueError):
        start(api, tmp_path, {'task': text, 'draft': {}}, 'x.json')
    with pytest.raises(ValueError):
        start(api, tmp_path, text, 'x.json', from_operation='other')
    code, stopped = cli_start(tmp_path, text, 'x.json', '0'*64)
    assert code != 0 and stopped['status'] == 'conflict' and 'operation_id' not in stopped
    op = start(api, tmp_path, text, Path('x.json'))
    assert op['host_context']['host_id'] == 'embedded'
    (tmp_path/'x.json').write_text('[]')
    assert approve(api, op)['status'] == 'stale' and not (tmp_path/'y.json').exists()


def test_unavailable_hermes_selection_does_not_initialize_host(tmp_path):
    from rpe_harness.delivery import prepare_delivery
    db = tmp_path/'unopened.db'
    op = prepare_delivery(db_path=db, workspace=tmp_path, owner='test', session_id='s',
                          task='按「编号」去重，保留首条，另存为 out.csv', attachment=None,
                          output_path='out.csv', key_columns=['编号'])
    assert op['reason'] == 'missing_attachment' and not db.exists()


@pytest.mark.parametrize('action', ['MİNİFY', 'Mınıfy'])
def test_non_ascii_lookalikes_never_reverse_the_requested_style(tmp_path, action):
    from rpe_harness.review_values import explicit_parameter_conflict
    (tmp_path/'数据.json').write_bytes(DOCUMENT)
    api = HostAPI(tmp_path/'test.db')
    text = action + ' 数据.json into 中文.json.'
    op = start(api, tmp_path, text, '数据.json')
    assert op['status'] == 'needs_context' and 'operation_id' not in op
    check = {'capability': 'json.normalize', 'execution': {'style': 'minify'}}
    assert explicit_parameter_conflict(text, check) is None
    valid = start(api, tmp_path, 'MINIFY 数据.json INTO 中文.json.', '数据.json')
    assert valid['delivery_preview']['style'] == 'minify'
