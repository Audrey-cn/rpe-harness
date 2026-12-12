"""Contradictions in explicit source instructions precede human review."""
import copy
import sqlite3

import pytest

from rpe_harness.mcp_server import StdioMCPServer
from rpe_harness.proposal import ProposalStore, create_proposal
from rpe_harness.review_values import explicit_keys


def request(tmp_path, raw, field, value, *, default=False):
    is_json = field == 'style'
    source = 'input.json' if is_json else 'input.csv'
    (tmp_path / source).write_text('{"k":1}' if is_json else
        'customer_id,region_id,地区,编号,金额\n001,A,华东,123,10\n', encoding='utf8')
    execution = {'input_path': source, 'output_path': 'out.' + source.split('.')[1]}
    if value is not None:
        execution[field] = value
    return {'task': raw, 'draft': {
        'capability': 'json.normalize' if is_json else 'tabular.deduplicate',
        'constraints': [], 'execution': execution, 'unresolved': [],
        'requirements': [{'text': 'Candidate', 'quote': None if default else raw,
            'fields': ['/capability', '/constraints', *['/execution/' + k for k in execution]]}]}}


def propose(tmp_path, req):
    return create_proposal(req['task'], req['draft'], db_path=tmp_path / 'db',
                           workspace=tmp_path, session_id='s', source_ref='user')


@pytest.mark.parametrize('raw,expected,proposed', [
    ('Normalize input.json to out.json, minify and preserve all values.', 'minify', 'pretty'),
    ('Please PRETTY-print input.json to out.json.', 'pretty', 'minify'),
    ('Use style=PRETTY for input.json.', 'pretty', 'minify'),
    ('Minify input.json.', 'minify', None),
    ('按 customer_id 去重，保留第一行。', ['customer_id'], ['region_id']),
    ('请按 `customer_id` 去重。', ['customer_id'], ['customer_id', 'region_id']),
    ('请把 input.csv 按 customer_id 去重。', ['customer_id'], ['region_id']),
    ('DEDUPLICATE input.csv BY customer_id into out.csv.', ['customer_id'], ['region_id']),
    ('Dedupe by customer_id.', ['customer_id'], None),
    ('地区和编号合起来才算同一笔。', ['地区', '编号'], ['地区']),
    ('请按地区和编号去重。', ['地区', '编号'], ['编号', '金额']),
    ('按「地区」「编号」去重，保留首条，另存为 out.csv', ['地区', '编号'], ['金额']),
])
@pytest.mark.parametrize('default', [False, True])
def test_conflict_blocks_confirmation_even_if_model_labels_value_as_default(
        tmp_path, raw, expected, proposed, default):
    field = 'style' if isinstance(expected, str) else 'key_columns'
    req = request(tmp_path, raw, field, proposed, default=default)
    original = copy.deepcopy(req)
    result = propose(tmp_path, req)
    assert result['status'] == 'needs_context'
    conflict = result['parameter_conflict']
    assert conflict['expected'] == expected and conflict['proposed'] == proposed
    assert conflict['field'] == '/execution/' + field
    assert conflict['quote'] == raw[slice(*conflict['span'])]
    assert conflict['field'] in result['missing'] and 'parameter_value_conflict' in result['summary']
    assert req == original and result['draft'] == original['draft']
    assert result['minimal_state_id'] is None and not result['machine_contract']
    store = ProposalStore(tmp_path / 'db')
    with pytest.raises(ValueError, match='unresolved'):
        store.confirm(result['proposal_id'], session_id='s',
                      expected_proposal_sha256=result['proposal_id'], actor='host')
    with sqlite3.connect(store.db_path) as db:
        assert db.execute('SELECT count(*) FROM rpe_confirmations').fetchone()[0] == 0
    assert not (tmp_path / req['draft']['execution']['output_path']).exists()


@pytest.mark.parametrize('raw,proposed', [
    ('Normalize input.json to out.json, minify.', 'minify'),
    ('Pretty print input.json.', 'pretty'),
    ('Do not minify input.json.', 'pretty'),
    ('不要使用 pretty 格式。', 'minify'),
    ('Please preserve the pretty good content of input.json.', 'minify'),
    ('Normalize pretty.json to minify.json.', 'minify'),
    ('Minify or pretty print, either is fine.', 'pretty'),
    ('Minify input.json? Use the default.', 'pretty'),
    ('Minify input.json, or leave unchanged.', 'pretty'),
    ('Normalize input.json. Preserve the "pretty" key.', 'minify'),
    ('地区和编号合起来才算同一笔。', ['编号', '地区']),
    ('按 customer_id 去重。', ['customer_id']),
    ('不要按 customer_id 去重。', ['region_id']),
    ('Do not deduplicate by customer_id.', ['region_id']),
    ('Deduplicate by customer_id or region_id.', ['region_id']),
    ('Deduplicate by customer_id, region_id.', ['customer_id', 'region_id']),
    ('按 customer_id 去重，或者按 region_id 去重。', ['region_id']),
    ('按附件中的业务键去重。', ['customer_id']),
    ('Check the customer_id column and remove duplicate entries.', ['region_id']),
])
def test_matched_or_unproven_instructions_still_reach_normal_human_review(tmp_path, raw, proposed):
    field = 'style' if isinstance(proposed, str) else 'key_columns'
    result = propose(tmp_path, request(tmp_path, raw, field, proposed, default=True))
    assert result['status'] == 'awaiting_confirmation', result
    assert 'parameter_conflict' not in result


@pytest.mark.parametrize('raw,expected', [
    ('按「客户编号」「地区」去重，保留首条，另存为 result.csv', ['客户编号', '地区']),
    ('按「客户编号」 「地区」去重', ['客户编号', '地区']),
    ('按 customer_id 去重，保留首条', ['customer_id']),
    ('按 CUSTOMER_ID和region_id 去重。', ['CUSTOMER_ID', 'region_id']),
    ('DEDUP input.csv BY `Customer_ID` and region_id.', ['Customer_ID', 'region_id']),
    ('按「客户编号」「客户编号」去重', None),
    ('按「客户编号」「」去重', None),
    ('按 customer_id 去重，按 region_id 去重', None),
    ('按客户的业务规则去重', None),
    ('不要按 customer_id 去重', None),
    ('按客户和地区的组合去重', None),
    ('按「客户编号」去重？', None),
])
def test_explicit_keys_preserve_source_names_and_abstain_on_unclear_instructions(raw, expected):
    assert explicit_keys(raw) == expected


def test_legacy_approval_cannot_execute_a_contradictory_plan_after_upgrade(tmp_path, monkeypatch):
    req = request(tmp_path, 'Minify input.json.', 'style', 'pretty', default=True)
    with monkeypatch.context() as legacy:
        legacy.setattr('rpe_harness.proposal.explicit_parameter_conflict', lambda raw, draft: None)
        result = propose(tmp_path, req)
        store = ProposalStore(tmp_path / 'db')
        rec = store.confirm(result['proposal_id'], session_id='s',
                            expected_proposal_sha256=result['proposal_id'], actor='host')
    with pytest.raises(ValueError, match='contradicts'):
        store.execute(rec['confirmation_id'], session_id='s', workspace=tmp_path)
    assert not (tmp_path / 'out.json').exists()


def test_mcp_represents_a_semantic_conflict_as_a_reviewable_unapproved_task(tmp_path):
    req = request(tmp_path, 'Minify input.json.', 'style', 'pretty')
    server = StdioMCPServer(db_path=tmp_path / 'db', workspace=tmp_path)
    result = server._call_tool('rpe_start_task', req)
    assert not result['isError']
    op = result['structuredContent']
    assert op['status'] == 'needs_context' and not op['confirmation_id']
    assert op['proposal']['parameter_conflict']['expected'] == 'minify'
    assert not (tmp_path / 'out.json').exists()
