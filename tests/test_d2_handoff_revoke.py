"""D2-04 (C-14): cross-host handoff revokes source confirmation in the same
transaction; executing the pre-handoff confirmation fails with no artifact."""
from __future__ import annotations

import json
import sqlite3

from rpe_harness.host_api import HostAPI, TrustedHostAction
from rpe_harness.proposal import ProposalStore


def _start(api, workspace, owner='hermes-alice', session_id='s-hermes'):
    (workspace / 'input.json').write_text('{ "name" : [1, 2] }', encoding='utf-8')
    return api.start_task({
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
    }, {'owner': owner, 'session_id': session_id, 'workspace': str(workspace), 'host_id': 'hermes'})


def test_handoff_revokes_source_confirmation_atomically_and_old_confirmation_produces_no_output(tmp_path):
    ws_a, ws_b = tmp_path / 'a', tmp_path / 'b'
    ws_a.mkdir()
    ws_b.mkdir()
    (ws_b / 'migrated.json').write_text('{ "name" : [1, 2] }', encoding='utf-8')
    api = HostAPI(tmp_path / 'state.sqlite')
    op_a = _start(api, ws_a)
    confirmed = api.confirm_task(op_a['operation_id'], op_a['digest'], TrustedHostAction(
        owner='hermes-alice', operation_id=op_a['operation_id'], generation=op_a['generation'],
        digest=op_a['digest'], actor='alice'))
    assert confirmed['status'] == 'confirmed'
    old_cid = confirmed['confirmation_id']

    handed = api.handoff_task(
        op_a['operation_id'], 'hermes-alice',
        {'owner': 'dsh-bob', 'session_id': 's-dsh', 'workspace': str(ws_b), 'host_id': 'dsh'},
        path_mapping={'input.json': 'migrated.json'})
    assert handed['status'] == 'awaiting_confirmation'
    assert handed['confirmation_id'] is None and handed['handoff_lineage']['prior_confirmation_invalidated'] is True

    # Source operation is tombstoned and can no longer be confirmed or executed.
    source = api.show_task(op_a['operation_id'], 'hermes-alice')
    assert source['status'] in {'revoked', 'cancelled'}
    retried = api.confirm_task(op_a['operation_id'], op_a['digest'], TrustedHostAction(
        owner='hermes-alice', operation_id=op_a['operation_id'], generation=source['generation'],
        digest=op_a['digest'], actor='alice'))
    assert retried['status'] in {'stale', 'cancelled', 'revoked'}
    assert retried.get('confirmation_id') is None

    # Old confirmation id fails through both host execute and direct ProposalStore.execute.
    executed = api.execute_task(op_a['operation_id'], 'hermes-alice', confirmation_id=old_cid)
    assert executed['status'] in {'revoked', 'stale'}
    assert executed.get('error_code') == 'confirmation_revoked' or executed['status'] == 'revoked'
    direct = ProposalStore(api.db_path).execute(old_cid, session_id='s-hermes', workspace=ws_a)
    assert direct['status'] == 'revoked'
    assert not (ws_a / 'out.json').exists()
    assert not (ws_b / 'out.json').exists()
    # The revoked confirmation is recorded as a tombstone execution receipt.
    with sqlite3.connect(api.db_path) as db:
        row = db.execute('SELECT result FROM rpe_proposal_executions WHERE confirmation_id=?',
                         (old_cid,)).fetchone()
        assert row is not None
        tombstone = json.loads(row[0].encode() if isinstance(row[0], str) else bytes(row[0]))
        assert tombstone['status'] == 'revoked'

    # The target host can confirm and execute its own fresh proposal normally.
    target_confirmed = api.confirm_task(handed['operation_id'], handed['digest'], TrustedHostAction(
        owner='dsh-bob', operation_id=handed['operation_id'], generation=handed['generation'],
        digest=handed['digest'], actor='bob'))
    assert target_confirmed['status'] == 'confirmed'
    result = api.execute_task(handed['operation_id'], 'dsh-bob',
                              confirmation_id=target_confirmed['confirmation_id'])
    assert result['status'] == 'succeeded'
    assert (ws_b / 'out.json').read_text(encoding='utf-8').strip() == '{"name":[1,2]}'
    assert not (ws_a / 'out.json').exists()


def test_handoff_tombstones_unconfirmed_source_operation(tmp_path):
    ws = tmp_path / 'w'
    ws.mkdir()
    api = HostAPI(tmp_path / 'state.sqlite')
    op_a = _start(api, ws)
    handed = api.handoff_task(op_a['operation_id'], 'hermes-alice',
        {'owner': 'dsh-bob', 'session_id': 's-dsh', 'workspace': str(ws), 'host_id': 'dsh'})
    assert handed['operation_id'] != op_a['operation_id']
    source = api.show_task(op_a['operation_id'], 'hermes-alice')
    assert source['status'] in {'revoked', 'cancelled'}
    assert api.confirm_task(op_a['operation_id'], op_a['digest'], TrustedHostAction(
        owner='hermes-alice', operation_id=op_a['operation_id'], generation=1,
        digest=op_a['digest'], actor='alice'))['status'] in {'stale', 'cancelled', 'revoked'}
    assert api.execute_task(op_a['operation_id'], 'hermes-alice',
                            confirmation_id='0' * 64)['status'] in {'forbidden', 'revoked', 'stale', 'cancelled'}
    assert not (ws / 'out.json').exists()
