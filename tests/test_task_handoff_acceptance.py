"""Two-step acceptance on synthetic inputs through the RPE host alone."""

import csv
from hashlib import sha256
import io
import json
from pathlib import Path

from rpe_harness.host_api import HostAPI, TrustedHostAction


def deliver(workspace, extension, original, steps):
    api = HostAPI(workspace / 'state.sqlite')
    source = workspace / f'input.{extension}'
    source.write_bytes(original)
    prior = None
    outputs = []
    for session, (capability, options) in enumerate(steps, 1):
        target = workspace / f'step-{session}.{extension}'
        execution = dict(options, output_path=target.name)
        if not prior:
            execution['input_path'] = source.name
        fields = ['/capability', '/constraints', '/execution/input_path',
                  '/execution/output_path', *['/execution/' + k for k in options]]
        goal = f'Apply {capability} with {options} and preserve the original and order.'
        draft = {'capability': capability, 'constraints': ['preserve_original', 'preserve_order'],
                 'execution': execution, 'unresolved': [],
                 'requirements': [{'text': goal, 'quote': None, 'fields': fields}]}
        op = api.start_task(
            {'raw': goal, 'draft': draft},
            {'owner': 'fixture', 'session_id': f'session-{session}', 'workspace': str(workspace)},
            from_operation=prior['operation_id'] if prior else None,
        )
        assert op['status'] == 'awaiting_confirmation' and op['confirmation_id'] is None
        if prior:
            assert op['proposal']['input_sha256'] == sha256(outputs[0]).hexdigest()
            assert op['host_context']['upstream_artifact']['run_id'] == prior['run_id']
            stale = api.execute_task(op['operation_id'], 'fixture', confirmation_id=prior['confirmation_id'])
            assert stale['status'] == 'forbidden'
        assert not target.exists()
        action = TrustedHostAction(owner='fixture', operation_id=op['operation_id'],
                                   generation=op['generation'], digest=op['digest'], actor='fixture-only')
        approved = api.confirm_task(op['operation_id'], op['digest'], action)
        assert approved['status'] == 'confirmed' and not target.exists()
        result = api.execute_task(op['operation_id'], 'fixture', confirmation_id=approved['confirmation_id'])
        assert result['status'] == 'succeeded'
        assert result['artifact']['sha256'] == sha256(target.read_bytes()).hexdigest()
        if prior:
            for key in ('run_id', 'operation_id', 'confirmation_id'):
                assert prior[key] != result[key]
        prior = result
        outputs.append(target.read_bytes())
    assert source.read_bytes() == original
    return outputs


def csv_rows(raw):
    return list(csv.reader(io.StringIO(raw.decode('utf-8-sig'), newline=''), strict=True))


def test_filter_before_dedup_keeps_first_critical_occurrence(tmp_path):
    header = b'incident_id,severity,service,note\n'
    first = b'0007,critical,mail,first critical\n'
    second = b'7,critical,db,second service\n'
    repeat = b'0007,critical,mail,again\n'
    original = header + b'0007,warning,mail,warning first\n' + first + second + repeat
    mid, final = deliver(tmp_path, 'csv', original, [
        ('tabular.filter', {'column': 'severity', 'operator': 'equals', 'value': 'critical'}),
        ('tabular.deduplicate', {'key_columns': ['incident_id'], 'keep': 'first'}),
    ])
    assert csv_rows(mid) == csv_rows(header + first + second + repeat)
    assert csv_rows(final) == csv_rows(header + first + second)


def test_composite_key_before_filter_keeps_header_only(tmp_path):
    raw = (Path(__file__).parent / 'fixtures/receipt-comma.csv').read_bytes()
    mid, final = deliver(tmp_path, 'csv', raw, [
        ('tabular.deduplicate', {'key_columns': ['库区', '收据号'], 'keep': 'first'}),
        ('tabular.filter', {'column': '数量', 'operator': 'equals', 'value': '99'}),
    ])
    header = ['库区', '收据号', '数量']
    assert csv_rows(mid) == [header, ['东库', '0007', '2'], ['西库', '0007', '5'], ['东库', '7', '8']]
    assert csv_rows(final) == [header]


def test_manifest_preserves_member_and_array_order_in_both_formats(tmp_path):
    doc = {'name': 'a', 'engines': {'node': '>=20'}, 'scripts': {'test': 'node test'}, 'files': ['b', 'a']}
    compact, pretty = deliver(tmp_path, 'json', json.dumps(doc).encode(), [
        ('json.normalize', {'style': 'minify'}), ('json.normalize', {'style': 'pretty'}),
    ])
    assert compact == (json.dumps(doc, separators=(',', ':')) + '\n').encode()
    assert pretty == (json.dumps(doc, indent=2) + '\n').encode()
