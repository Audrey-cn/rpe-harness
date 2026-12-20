import csv
import hashlib
import io
import json
import tempfile

import pytest

from rpe_harness.cli import main
from rpe_harness import csv_preview


def run_cli(path, capsys, *, keys=('warehouse', 'receipt'), column='quantity', value='99'):
    args = ['preview', 'csv-order', '--source', str(path), '--filter-column', column, '--filter-value', value]
    for key in keys:
        args.extend(['--key-column', key])
    status = main(args)
    return status, json.loads(capsys.readouterr().out)


def test_cli_runs_both_orders_with_composite_keys_and_cleans_private_staging(tmp_path, capsys, monkeypatch):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    scratch = tmp_path / 'scratch'
    scratch.mkdir()
    monkeypatch.setattr(tempfile, 'tempdir', str(scratch))
    monkeypatch.setenv('XDG_DATA_HOME', str(tmp_path / 'xdg'))
    source = workspace / 'receipts.csv'
    raw = ('warehouse,receipt,quantity,note\r\n'
           '东库,0007,2,first entry\r\n'
           '东库,0007,99,"stale, superseded"\r\n'
           '西库,0007,99,"two\nlines"\r\n'
           '东库,7,99,last entry\r\n').encode()
    source.write_bytes(raw)
    status, result = run_cli(source, capsys)
    assert status == 0 and result['status'] == 'preview_only' and result['schema'] == 'rpe.csv-order-preview/v1'
    assert set(result) == {'schema', 'status', 'source_sha256', 'key_columns', 'filter_column',
                           'filter_value', 'header', 'branches'}
    assert result['source_sha256'] == hashlib.sha256(raw).hexdigest()
    assert result['key_columns'] == ['warehouse', 'receipt']
    assert (result['filter_column'], result['filter_value']) == ('quantity', '99')
    header, first, obsolete, west, short_id = csv.reader(io.StringIO(raw.decode(), newline=''))
    assert result['header'] == header
    for name, rows in [('dedup_then_filter', [west, short_id]), ('filter_then_dedup', [obsolete, west, short_id])]:
        canonical = json.dumps({'header': header, 'rows': rows}, ensure_ascii=False,
                               separators=(',', ':'), sort_keys=True).encode()
        assert result['branches'][name] == {
            'rows': rows, 'row_count': len(rows), 'rows_sha256': hashlib.sha256(canonical).hexdigest()}
    assert source.read_bytes() == raw
    assert list(workspace.iterdir()) == [source] and list(scratch.iterdir()) == []
    assert not (tmp_path / 'xdg').exists()


@pytest.mark.parametrize('data,rows', [
    ('', []), ('1,closed\n', []), ('1,\n1,closed\n2,\n', [['1', ''], ['2', '']]),
])
def test_empty_results_and_empty_literal_are_preserved(tmp_path, capsys, data, rows):
    source = tmp_path / 'cases.csv'
    source.write_text('id,state\n' + data, encoding='utf-8')
    status, result = run_cli(source, capsys, keys=('id',), column='state', value='')
    assert status == 0 and result['header'] == ['id', 'state']
    left, right = result['branches'].values()
    assert left == right and left['rows'] == rows


@pytest.mark.parametrize('filename,raw,keys,column', [
    ('cases.tsv', b'id,state\n1,a\n', ['id'], 'state'),
    ('cases.csv', b'\xef\xbb\xbfid,state\n1,a\n', ['id'], 'state'),
    ('cases.csv', b'\xff\xfeinvalid', ['id'], 'state'),
    ('cases.csv', b'id,state\n1,a,z\n', ['id'], 'state'),
    ('cases.csv', b'id,state\n1,a\n', ['id', 'id'], 'state'),
    ('cases.csv', b'id,state\n1,a\n', ['id'], 'missing'),
    ('cases.csv', b'id,state\n ,a\n', ['id'], 'state'),
    ('cases.csv', b'id,state\n'+ b'a' * 65_536, ['id'], 'state'),
])
def test_invalid_input_emits_no_branch(tmp_path, capsys, filename, raw, keys, column):
    source = tmp_path / filename
    source.write_bytes(raw)
    status, result = run_cli(source, capsys, keys=keys, column=column, value='a')
    assert status == 2 and result['status'] == 'error' and 'branches' not in result
    assert source.read_bytes() == raw


def test_a_source_change_between_branches_does_not_change_the_snapshot(tmp_path, capsys, monkeypatch):
    source = tmp_path / 'cases.csv'
    original = b'id,state\n001,open\n001,closed\n002,closed\n'
    source.write_bytes(original)
    verify = csv_preview.verify_plan
    observed = []

    def replace_after_first_branch(prepared, plan):
        observed.append((plan.capability, plan.input_sha256))
        verdict = verify(prepared, plan)
        if len(observed) == 2:
            source.write_bytes(b'id,state\n999,closed\n')
        return verdict

    monkeypatch.setattr(csv_preview, 'verify_plan', replace_after_first_branch)
    status, result = run_cli(source, capsys, keys=('id',), column='state', value='closed')
    assert status == 0
    initial_digest = hashlib.sha256(original).hexdigest()
    assert observed[0] == ('tabular.deduplicate', initial_digest)
    assert observed[2] == ('tabular.filter', initial_digest)
    assert result['branches']['filter_then_dedup']['rows'] == [['001', 'closed'], ['002', 'closed']]


def test_failed_verification_never_returns_partial_results(tmp_path, capsys, monkeypatch):
    scratch = tmp_path / 'scratch'
    scratch.mkdir()
    monkeypatch.setattr(tempfile, 'tempdir', str(scratch))
    source = tmp_path / 'cases.csv'
    source.write_bytes(b'id,state\n1,a\n')
    verify = csv_preview.verify_plan

    def reject(prepared, plan):
        if plan.capability == 'tabular.filter':
            return {'passed': False}
        return verify(prepared, plan)

    monkeypatch.setattr(csv_preview, 'verify_plan', reject)
    status, result = run_cli(source, capsys, keys=('id',), column='state', value='a')
    assert status == 2 and 'branches' not in result and list(scratch.iterdir()) == []


def test_commas_in_different_key_fields_do_not_merge_receipts(tmp_path, capsys):
    source = tmp_path / 'receipts.csv'
    raw = (b'warehouse,receipt,quantity\n'
           b'"A,B",C,1\n'
           b'A,"B,C",99\n'
           b'"A,B",C,99\n')
    source.write_bytes(raw)

    status, result = run_cli(source, capsys)

    assert status == 0
    assert result['status'] == 'preview_only'
    branches = result['branches']
    assert branches['dedup_then_filter']['rows'] == [['A', 'B,C', '99']]
    assert branches['filter_then_dedup']['rows'] == [['A', 'B,C', '99'], ['A,B', 'C', '99']]
    assert source.read_bytes() == raw
    assert list(tmp_path.iterdir()) == [source]
