"""D7a-02 fixed canonical JSON / SHA-256 byte vectors across modules (C-71).

Implementation inventory (2026-12-16, baseline d0cf15cd2). No implementation is
merged or changed here; vectors lock current bytes so the 3.0 single-helper
consolidation (G3-04) cannot drift silently.

Standard canonical rule (sort_keys=True, ensure_ascii=False, separators=(',', ':'),
allow_nan=False, UTF-8, SHA-256):
- ``storage.canonical_json`` -> str; delegated by ``evolution.store.digest``,
  ``review_selection.request_digest``, ``operations._host_source_ref``,
  ``contract_sdk`` options_json and evolution/assets call sites.
- ``capability_catalog._canonical`` -> bytes; delegated by ``intent._sha``,
  ``requirements._sha``, ``proposal._sha`` and review_values.
- ``skill_catalog._canonical`` -> bytes and ``_sha``; used by
  ``skill_inspection.SkillInspectionPlan.sha256`` and the xlsx skill plan.
- ``context._json`` -> str and ``context._digest``; used by review_context.
- ``semantic_skills._digest`` -> hex digest.
- ``review_quotes._anchor`` -> ``q:<digest>`` over the canonical body.
- ``contracts.ExecutionPlan.sha256``, ``json_contract.JsonNormalizePlan.sha256``,
  ``contract_sdk.PluginExecutionPlan.sha256``,
  ``skill_inspection.SkillInspectionPlan.sha256``.
- ``csv_preview.preview_csv_order`` -> ``rows_sha256`` over inline canonical rows.
- ``assets.identity.canonical_json`` -> bytes; standalone bounded copy adapted
  from progenitor-protocol (pre-validates dict-only/bounds; same bytes for valid
  input).
- ``integrations.hermes_gate.digest_json`` -> hex digest.
- ``integrations.hermes._digest_json`` -> hex digest; sandbox-isolated observer
  copy (native controls can import only that module inside the sandbox scope).
- ``integrations.hermes_native_process._digest`` -> hex digest.
- ``integrations.hermes_session._file_write_observations`` -> arguments_sha256.
- ``integrations.hermes_address._minimal_messages`` / ``_json_bytes`` and
  ``integrations.hermes._canonical_metadata``.
- ``integrations.hermes_skills`` / ``hermes_clean`` / ``hermes_review_finish``
  state and terminal text use the same standard parameters.
- ``experiments.agent_audit._json`` -> canonical bytes.
- ``integrations.hermes_request_budget.install_request_budget_adapter`` -> profile
  digest; the call omits ensure_ascii=False, but validation only admits ASCII
  strings so reachable bytes equal the standard rule.

Deliberately divergent / legacy implementations (locked separately, not changed):
- ``integrations.review_diagnostics.persist_diagnostics`` uses ensure_ascii=True
  (non-ASCII escaped as \\uXXXX) for the persisted envelope bytes and digest.
- ``mcsi.CausalState.from_event`` and ``bridge.EventToStateConverter._fallback_ref``
  use default separators (with spaces), ensure_ascii=False, sort_keys=True,
  default=str and truncated SHA-1 for legacy source_ref fallbacks.
- ``integrations.hermes_broker`` receipt signatures and
  ``integrations.hermes_native_finish`` final_response use other serialization
  parameters but are not canonical JSON digests; ``proposal.terminal_text`` is
  display formatting.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from rpe_harness import (bridge, capability_catalog, context, contract_sdk, contracts,
                         csv_preview, intent, json_contract, mcsi, operations, proposal, requirements,
                         review_quotes, review_selection, semantic_skills, skill_catalog,
                         skill_inspection, storage)
from rpe_harness.assets import identity as assets_identity
from rpe_harness.evolution import store as evolution_store
from rpe_harness.experiments import agent_audit
from rpe_harness.integrations import (hermes, hermes_address, hermes_gate, hermes_native_process,
                                      hermes_request_budget, hermes_session, review_diagnostics)

# Single nested sample covering key order, Unicode (BMP + astral + escaped),
# nesting, numbers/booleans/null, empty containers and JSON escapes.
SAMPLE = {
    'z': '最后',
    'a': [1, True, None, {'β': -2.5, 'α': 'café'}],
    'é': {'b': False, 'A': 0},
    'emoji': '😀',
    'escapes': 'line\n\ttab "quote" \\ /',
    'numbers': [0, -0.0, 1.0, 1e-7, 1e20],
    'empty': {},
    'none': None,
}
EXPECTED_SAMPLE_TEXT = '{"a":[1,true,null,{"α":"café","β":-2.5}],"emoji":"😀","empty":{},"escapes":"line\\n\\ttab \\"quote\\" \\\\ /","none":null,"numbers":[0,-0.0,1.0,1e-07,1e+20],"z":"最后","é":{"A":0,"b":false}}'
EXPECTED_SAMPLE_BYTES = EXPECTED_SAMPLE_TEXT.encode('utf-8')
EXPECTED_SAMPLE_SHA256 = 'a71b81f95bbc697f9f7841c425e564465be33e3266bc08730cd7c650102a076e'


def _frozen(instance_type, **values):
    # Bypass __post_init__ path/revision validation so the vector input is fixed
    # and platform-independent; only the semantic hash path is under test.
    instance = object.__new__(instance_type)
    for name, value in values.items():
        object.__setattr__(instance, name, value)
    return instance


def test_sample_vector_is_locked():
    assert len(EXPECTED_SAMPLE_BYTES) == 192
    assert hashlib.sha256(EXPECTED_SAMPLE_BYTES).hexdigest() == EXPECTED_SAMPLE_SHA256


def test_canonical_bytes_match_shared_vector():
    assert storage.canonical_json(SAMPLE) == EXPECTED_SAMPLE_TEXT
    assert capability_catalog._canonical(SAMPLE) == EXPECTED_SAMPLE_BYTES
    assert skill_catalog._canonical(SAMPLE) == EXPECTED_SAMPLE_BYTES
    assert context._json(SAMPLE, 64 * 1024) == EXPECTED_SAMPLE_TEXT
    assert assets_identity.canonical_json(SAMPLE) == EXPECTED_SAMPLE_BYTES
    assert agent_audit._json(SAMPLE) == EXPECTED_SAMPLE_BYTES
    assert hermes_address._minimal_messages({'phase': 'task', 'handoff': SAMPLE})[1]['content'] == EXPECTED_SAMPLE_TEXT
    assert hermes_address._json_bytes(SAMPLE) == len(EXPECTED_SAMPLE_BYTES)
    assert hermes._canonical_metadata(SAMPLE) == EXPECTED_SAMPLE_TEXT


def test_canonical_digests_match_shared_vector():
    assert semantic_skills._digest(SAMPLE) == EXPECTED_SAMPLE_SHA256
    assert context._digest(EXPECTED_SAMPLE_TEXT) == EXPECTED_SAMPLE_SHA256
    assert skill_catalog._sha(EXPECTED_SAMPLE_BYTES) == EXPECTED_SAMPLE_SHA256
    assert hashlib.sha256(assets_identity.canonical_json(SAMPLE)).hexdigest() == EXPECTED_SAMPLE_SHA256
    assert hermes_gate.digest_json(SAMPLE) == EXPECTED_SAMPLE_SHA256
    assert hermes._digest_json(SAMPLE) == EXPECTED_SAMPLE_SHA256
    assert hermes_native_process._digest(SAMPLE) == EXPECTED_SAMPLE_SHA256
    assert intent._sha(SAMPLE) == EXPECTED_SAMPLE_SHA256
    assert requirements._sha(SAMPLE) == EXPECTED_SAMPLE_SHA256
    assert proposal._sha(SAMPLE) == EXPECTED_SAMPLE_SHA256
    assert evolution_store.digest(SAMPLE) == EXPECTED_SAMPLE_SHA256
    assert evolution_store.digest(b'abc') == (
        'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad')
    assert review_selection.request_digest({**SAMPLE, 'event_id': 'ignored'}) == EXPECTED_SAMPLE_SHA256
    assert operations._host_source_ref({'source_ref': 'host-request'}, 'op-1') == (
        'host:e92a623eb83e9d5515256617ca6db6efbfb7c423ff0ca8b574c371d76a0748d6')


def test_review_quote_anchor_digest_vector():
    source = {'kind': 'current_request', 'sha256': '0' * 64}
    anchor = review_quotes._anchor('café 😀', 0, 6, source)
    assert anchor == {
        'quote_ref': 'q:cb99cb80adf51b2afbd6c01e432250021c494f25cadbaef0b86bf13c4f65e330',
        'quote': 'café 😀', 'span': [0, 6],
    }


def test_execution_plan_sha256_vector():
    plan = _frozen(
        contracts.ExecutionPlan,
        capability='tabular.deduplicate', contract_version=1,
        executor_id='builtin/csv-deduplicate',
        executor_revision='a' * 64, verifier_revision='b' * 64,
        input_path='/tmp/数据.csv', output_path='/tmp/输出.csv', input_format='csv',
        input_sha256='c' * 64, key_columns=('键', '值'), constraints=('preserve_order',),
        sheet=None, keep='first', encoding='utf-8', delimiter=',', goal='目标',
        source_ref=None, session_id=None,
    )
    assert plan.sha256 == 'c449a9981e00b26df7787181f8255679a7461462e49159a2b2041ac619f05e81'


def test_json_normalize_plan_sha256_vector():
    plan = _frozen(
        json_contract.JsonNormalizePlan,
        capability='json.normalize', contract_version=1,
        executor_id='builtin/json-normalize',
        executor_revision='d' * 64, verifier_revision='e' * 64,
        input_path='/tmp/源.json', output_path='/tmp/结果.json', input_format='json',
        input_sha256='f' * 64, style='minify', constraints=('preserve_order',),
        goal='目标', source_ref=None, session_id=None,
    )
    assert plan.sha256 == '24d935e04ff13a1457cff211c19132a1bbe8ff61743ce401739fdc18641d46fe'


def test_plugin_execution_plan_sha256_vector():
    plan = _frozen(
        contract_sdk.PluginExecutionPlan,
        capability='demo.能力', contract_version=1, executor_id='plugin/demo',
        executor_revision='1' * 64, verifier_revision='2' * 64,
        input_path='/tmp/输入.dat', output_path='/tmp/输出.dat', input_format='demo',
        input_sha256='3' * 64, options_json='{"β":"值","a":1}',
        constraints=('keep',), goal='目标', source_ref=None, session_id=None,
        output_format='demo-out',
    )
    assert plan.sha256 == '2d9854c8427932ca0121893bce4386b3311554071d8d5665a6ae7d7b3139cb85'


def test_skill_inspection_plan_sha256_vector():
    plan = _frozen(
        skill_inspection.SkillInspectionPlan,
        capability='xlsx.inspect', contract_version=1, executor_id='builtin/xlsx-inspect',
        executor_revision='4' * 64, verifier_revision='5' * 64,
        input_path='/tmp/表.xlsx', output_path='/tmp/清单.json', input_format='xlsx',
        input_sha256='6' * 64, mode='sheets', sheet=None,
        skill_binding=(('skill', 'a' * 64), ('helper', 'b' * 64)),
        constraints=('preserve_original',), goal='目标', source_ref=None, session_id=None,
    )
    assert plan.sha256 == '34c715e9f5d351617f6b5aa46ea16481dbc0b6dabde3321e62b63a8753aa1107'


def test_csv_preview_rows_sha256_vector(tmp_path):
    source = tmp_path / 'cases.csv'
    source.write_text('名称,值\nβ,2\nα,1\nβ,2\n', encoding='utf-8')
    result = csv_preview.preview_csv_order(source, ['名称', '值'], '值', '2')
    expected = {
        'rows': [['β', '2']], 'row_count': 1,
        'rows_sha256': '51bd2fc6d02352c153dd684ce3c7825e49edd61128f1651419572ba7ebff31c8',
    }
    assert result['branches'] == {'dedup_then_filter': expected, 'filter_then_dedup': expected}
    assert result['header'] == ['名称', '值']


def test_hermes_session_file_write_arguments_vector(tmp_path):
    content = '内容\n'
    (tmp_path / '记录 é.txt').write_text(content, encoding='utf-8')
    args = {'path': '记录 é.txt', 'content': content}
    records = [
        {'type': 'tool_use', 'name': 'write_file', 'tool_call_id': 'call-1', 'input': args},
        {'type': 'tool_result', 'name': 'write_file', 'tool_call_id': 'call-1', 'is_error': False,
         'output': json.dumps({'verified': True, 'bytes_written': len(content.encode('utf-8'))})},
    ]
    observed = hermes_session._file_write_observations(records, tmp_path)
    assert observed == [{
        'tool_call_id': 'call-1', 'verified': True, 'bytes_written': 7,
        'content_sha256': '11bcbf7c3f309bbcc27987eeb3fdf5c3f1eb99ebbcd8988dce793b384549d62e',
        'arguments_sha256': 'bad233eef411b5f4167f71b689a2ecff70a4a3e20fd4e6c2eb24a001e1b16f8b',
        'target_path_sha256': observed[0]['target_path_sha256'],
    }]


def test_hermes_request_budget_profile_digest_vector(tmp_path, monkeypatch):
    profile = {
        'schema_version': 'rpe.hermes-request-budget/v1', 'provider': 'xiaomi',
        'model': 'mimo-v2.6-pro', 'max_completion_tokens': 2400, 'thinking_type': 'disabled',
        'request_timeout_seconds': 30, 'stale_timeout_seconds': 45.5,
    }
    path = tmp_path / 'request-budget.json'
    path.write_text(json.dumps(profile), encoding='utf-8')
    monkeypatch.setenv('RPE_HERMES_REQUEST_BUDGET_CONFIG', str(path))

    class Agent:
        def _build_api_kwargs(self, *args, **kwargs):
            return {}

    modules = {'run_agent': SimpleNamespace(AIAgent=Agent), 'hermes_cli.timeouts': SimpleNamespace()}
    original = hermes_request_budget.importlib.import_module
    monkeypatch.setattr(hermes_request_budget.importlib, 'import_module',
                        lambda name: modules[name] if name in modules else original(name))
    hermes_request_budget.install_request_budget_adapter()
    assert Agent._build_api_kwargs._rpe_request_budget_sha256 == (
        'e75b6a5f9f2f7fb8d5344c270ec9e5fa16c2a24525f23f2ea3653d287d81602f')


def test_assets_identity_canonical_json_is_restricted_to_objects():
    with pytest.raises(ValueError, match='invalid_document'):
        assets_identity.canonical_json([1, 2, 3])
    with pytest.raises(ValueError, match='invalid_json_number'):
        assets_identity.canonical_json({'x': float('nan')})


def test_review_diagnostics_ascii_escaped_vector(tmp_path):
    diagnostics = {'é': '值', 'a': {'b': 'c'}}
    result = review_diagnostics.persist_diagnostics(tmp_path / 'state.db', diagnostics)
    expected = b'{"a":{"b":"c"},"\\u00e9":"\\u503c"}'
    assert Path(result['path']).read_bytes() == expected
    assert result['sha256'] == '376396eb37ff651e5b8a2478f5bae2d8bee44f50f0839439bea68ab284e0cf0b'


def test_legacy_sha1_source_ref_vectors_use_spaced_canonicalization():
    event = {
        'task_type': 'data_clean', 'goal': '清洗 é 😀', 'constraints': ['keep_order'],
        'source_ref': None, 'facts': ['a', 'b'],
    }
    assert bridge.EventToStateConverter._fallback_ref(event) == 'sha1:d1473ca750cf'
    without_ref = {key: value for key, value in event.items() if key != 'source_ref'}
    assert mcsi.CausalState.from_event(without_ref).source_ref == 'sha1:4f61e9a4acda'


@pytest.mark.parametrize('name,call', [
    ('storage.canonical_json', storage.canonical_json),
    ('capability_catalog._canonical', capability_catalog._canonical),
    ('skill_catalog._canonical', skill_catalog._canonical),
    ('context._json', lambda value: context._json(value, 1024)),
    ('semantic_skills._digest', semantic_skills._digest),
    ('assets.identity.canonical_json', assets_identity.canonical_json),
    ('hermes_gate.digest_json', hermes_gate.digest_json),
    ('hermes._digest_json', hermes._digest_json),
    ('hermes_native_process._digest', hermes_native_process._digest),
    ('agent_audit._json', agent_audit._json),
])
@pytest.mark.parametrize('bad', [float('nan'), float('inf'), float('-inf')])
def test_canonical_implementations_reject_non_finite_numbers(name, call, bad):
    with pytest.raises(ValueError):
        call({'x': bad})
